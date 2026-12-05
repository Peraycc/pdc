"""Публичный HTTPS-адрес пульта для Telegram.

По умолчанию — Cloudflare Quick Tunnel: cloudflared без аккаунта выдаёт случайный адрес
https://….trycloudflare.com, который живёт, пока работает процесс. При каждом новом адресе ядро
обновляет кнопку «Пульт» у админов в Telegram. Если задан PANEL_URL (свой постоянный адрес,
например именованный туннель), cloudflared не запускается.
"""
import asyncio
import logging
import re
import shutil

from .. import config

log = logging.getLogger("tunnel")
URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def find_cloudflared():
    if config.CLOUDFLARED:
        return config.CLOUDFLARED
    local = config.ROOT / "tools" / "cloudflared.exe"
    if local.exists():
        return str(local)
    return shutil.which("cloudflared") or ""


class Tunnel:
    def __init__(self, port, on_url):
        self.port, self.on_url = port, on_url   # on_url — async callback(url)
        self.proc = None
        self.url = ""
        self._stop = False

    async def run(self):
        if config.PANEL_URL:
            self.url = config.PANEL_URL.rstrip("/")
            await self.on_url(self.url)
            return
        exe = find_cloudflared()
        if not exe:
            log.warning("cloudflared не найден — пульт открывается только на этом ПК: http://127.0.0.1:%d "
                        "(setup.bat скачивает cloudflared в tools\\)", self.port)
            return
        delay = 5
        while not self._stop:
            try:
                await self._once(exe)
                delay = 5
            except Exception as e:
                log.warning("туннель: %s", e)
            if self._stop:
                break
            log.info("туннель закрылся, новый через %d с", delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 300)

    async def _once(self, exe):
        # http2 вместо QUIC: UDP часто режут провайдеры и VPN
        self.proc = await asyncio.create_subprocess_exec(
            exe, "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", f"http://127.0.0.1:{self.port}",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        announced = False
        while True:
            line = await self.proc.stderr.readline()
            if not line:
                break
            text = line.decode("utf-8", "replace")
            m = URL_RE.search(text)
            if m and not announced:
                announced = True
                self.url = m.group(0)
                log.info("пульт снаружи: %s", self.url)
                try:
                    await self.on_url(self.url)
                except Exception:
                    log.exception("кнопка пульта не обновилась")
            elif " ERR " in text and "Retrying" not in text:
                log.warning("cloudflared: %s", text.strip()[-200:])
        await self.proc.wait()
        self.url = ""

    async def stop(self):
        self._stop = True
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except asyncio.TimeoutError:
                self.proc.kill()
