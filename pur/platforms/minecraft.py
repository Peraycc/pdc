"""Платформа Minecraft: локальный WebSocket-мост к Node-клиенту (minecraft/).

Ядро поднимает сервер 127.0.0.1:MC_PORT (/ws), при MC_AUTOSTART=1 само запускает node src/index.js.
Пока бот в LAN-мире (in_world=True), сообщения из игры приходят в единую личку/группу Пур 01,
а ответы и физические команды движения (mc) уходят обратно в игру. Когда мир закрыт, доставка
автоматически переключается на Telegram/Discord.
"""
import asyncio
import json
import logging
import os
import shutil
import uuid

from aiohttp import WSMsgType, web

from .. import config, prompts
from .base import Incoming, Platform

log = logging.getLogger("mc")

ALLOWED_CMDS = {"come", "rush", "follow", "stop", "explore", "goto"}


def _split_chunks(text: str, limit: int = 230) -> list[str]:
    clean = " ".join((text or "").replace("\r", " ").replace("\n", " ").split())
    if not clean:
        return []
    out, cur = [], ""
    for w in clean.split(" "):
        if cur and len(cur) + 1 + len(w) > limit:
            out.append(cur)
            cur = ""
        while len(w) > limit:
            out.append(w[:limit])
            w = w[limit:]
        cur = f"{cur} {w}".strip() if cur else w
    if cur:
        out.append(cur)
    return out


class MinecraftPlatform(Platform):
    name = "minecraft"
    limit = 240
    fast_typing = True

    def __init__(self, port=None, autostart=None, token=None):
        super().__init__()
        self.port = config.MC_PORT if port is None else int(port)
        self.autostart = config.MC_AUTOSTART if autostart is None else bool(autostart)
        self.token = config.MC_TOKEN if token is None else token
        self.ready = asyncio.Event()
        self.ws = None
        self.in_world = False
        self.world_name = ""
        self.bot_name = config.MC_BOT_NAME
        self.state = {}
        self.reply_mode = {}  # chat_id -> ("dm"|"public", player_name)
        self._proc = None
        self._sup_task = None
        self._stop = asyncio.Event()
        self._runner = None

    def can_deliver(self, chat_ext: str = "") -> bool:
        return bool(self.ws is not None and not self.ws.closed and self.in_world)

    async def start(self):
        app = web.Application()
        app.router.add_get("/ws", self._handle_ws)
        app.router.add_get("/status", self._handle_status)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", self.port)
        await site.start()
        sockets = getattr(site._server, "sockets", None) or []
        if sockets:
            self.port = sockets[0].getsockname()[1]
        self.ready.set()
        log.info("мост Minecraft: ws://127.0.0.1:%d/ws", self.port)

        entry = config.ROOT / "minecraft" / "src" / "index.js"
        if self.autostart and entry.exists():
            self._sup_task = asyncio.create_task(self._supervise_node(entry), name="mc-node")

        await self._stop.wait()

    async def stop(self):
        self._stop.set()
        if self._sup_task:
            self._sup_task.cancel()
            try:
                await self._sup_task
            except asyncio.CancelledError:
                pass
        if self._proc and self._proc.returncode is None:
            try:
                self._proc.terminate()
                await asyncio.wait_for(self._proc.wait(), timeout=3)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
        if self.ws and not self.ws.closed:
            try:
                await self.ws.close()
            except Exception:
                pass
        if self._runner:
            await self._runner.cleanup()
            self._runner = None
        self.in_world = False

    async def _supervise_node(self, entry):
        node = shutil.which("node")
        if not node:
            log.warning("Minecraft: node.exe не найден в PATH — автозапуск клиента пропущен")
            return
        delay = 5
        while not self._stop.is_set():
            env = dict(os.environ)
            env["MC_CORE_URL"] = f"ws://127.0.0.1:{self.port}/ws"
            env["PUR_PARENT_PID"] = str(os.getpid())
            if config.MC_BOT_NAME:
                env["MC_BOT_NAME"] = config.MC_BOT_NAME
            if config.OWNER_MC:
                env["OWNER_MC"] = config.OWNER_MC
            if self.token:
                env["MC_BRIDGE_TOKEN"] = self.token
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    node, str(entry),
                    cwd=str(entry.parent.parent),
                    env=env,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                rc = await self._proc.wait()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("Minecraft-клиент не запустился: %s", e)
                rc = 1
            if self._stop.is_set():
                break
            if rc == 0:
                # 0 обычно значит, что уже запущен внешний run-mc.bat (pur2.pid)
                await asyncio.sleep(15)
                delay = 5
            else:
                log.warning("Minecraft-клиент завершился (код %s), перезапуск через %d с", rc, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)

    async def _handle_status(self, request):
        return web.json_response({
            "in_world": self.in_world,
            "world": self.world_name,
            "bot": self.bot_name,
            "connected": self.ws is not None and not self.ws.closed,
            "state": self.state,
        })

    async def _handle_ws(self, request):
        if self.token:
            auth = request.headers.get("Authorization", "")
            qtok = request.query.get("token", "")
            if auth != f"Bearer {self.token}" and qtok != self.token:
                return web.Response(status=401, text="unauthorized")
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        if self.ws and not self.ws.closed:
            try:
                await self.ws.close()
            except Exception:
                pass
        self.ws = ws
        log.info("Minecraft-клиент подключился к мосту")
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        d = json.loads(msg.data)
                    except Exception:
                        continue
                    await self._on_packet(d)
                elif msg.type == WSMsgType.ERROR:
                    log.warning("WS ошибка: %s", ws.exception())
        finally:
            if self.ws is ws:
                self.ws = None
                self.in_world = False
                self.state = {}
            log.info("Minecraft-клиент отключился от моста")
        return ws

    async def _on_packet(self, d: dict):
        t = d.get("type")
        if t in ("hello", "world_state"):
            if d.get("bot"):
                self.bot_name = str(d["bot"])
            self.in_world = bool(d.get("in_world"))
            if "world" in d:
                self.world_name = str(d.get("world") or "")
            if isinstance(d.get("state"), dict):
                self.state = d["state"]
            elif not self.in_world:
                self.state = {}
            return
        if t != "chat":
            return
        player = str(d.get("player") or "").strip()
        text = str(d.get("text") or "").strip()
        if not player or not text or player.lower() == self.bot_name.lower():
            return
        uid_ext = player.lower()
        dm = bool(d.get("dm"))
        players_count = int(d.get("players_count") or 1)
        if dm or (uid_ext == config.OWNER_MC and players_count <= 2):
            chat_kind = "dm"
            chat_id = f"dm:{uid_ext}"
            chat_title = ""
            self.reply_mode[chat_id] = ("dm" if dm else "public", player)
        else:
            chat_kind = "group"
            chat_id = f"world:{self.world_name or 'lan'}"
            chat_title = f"Minecraft ({self.world_name or 'мир'})"
            self.reply_mode[chat_id] = ("public", player)
        mentions = bool(d.get("mentions")) or (self.bot_name.lower() in text.lower())
        if self.on_message:
            inc = Incoming(
                platform="minecraft",
                chat_id=chat_id,
                chat_kind=chat_kind,
                chat_title=chat_title,
                user_id=uid_ext,
                user_name=player,
                text=text,
                msg_id=str(d.get("msg_id") or uuid.uuid4().hex[:8]),
                mentions_bot=mentions,
            )
            await self.on_message(inc)

    async def send(self, chat_id, text, reply_to=None) -> str | None:
        if not self.can_deliver(chat_id):
            raise RuntimeError("Minecraft: бот сейчас не в мире")
        parts = _split_chunks(text, 230)
        if not parts:
            return None
        default_mode = "dm" if str(chat_id).startswith("dm:") else "public"
        default_nick = str(chat_id).removeprefix("dm:")
        mode, nick = self.reply_mode.get(chat_id, (default_mode, default_nick))
        dm_to = nick if mode == "dm" else ""
        last_id = None
        for part in parts:
            last_id = uuid.uuid4().hex[:8]
            await self.ws.send_json({"type": "say", "text": part, "dm_to": dm_to, "id": last_id})
        return last_id

    async def exec_action(self, action: dict) -> bool:
        if not self.can_deliver():
            return False
        cmd = str(action.get("cmd") or "").strip().lower()
        if cmd not in ALLOWED_CMDS:
            log.warning("Minecraft: неизвестная команда действия %r", cmd)
            return False
        payload = {"type": "command", "cmd": cmd}
        if cmd == "explore" and action.get("radius") is not None:
            try:
                payload["radius"] = max(8, min(80, int(action["radius"])))
            except (TypeError, ValueError):
                pass
        if cmd == "goto":
            try:
                payload["x"] = int(round(float(action["x"])))
                payload["y"] = int(round(float(action["y"])))
                payload["z"] = int(round(float(action["z"])))
            except (KeyError, TypeError, ValueError):
                return False
        try:
            await self.ws.send_json(payload)
            return True
        except Exception as e:
            log.warning("Minecraft: не удалось отправить команду %s: %s", cmd, e)
            return False

    def prompt_block(self) -> str:
        if not self.in_world:
            return ""
        st = self.state or {}
        bits = []
        if st.get("hp") is not None:
            bits.append(f"здоровье {st['hp']}/20")
        if st.get("food") is not None:
            bits.append(f"сытость {st['food']}/20")
        if isinstance(st.get("pos"), list) and len(st["pos"]) == 3:
            bits.append(f"координаты ({st['pos'][0]}, {st['pos'][1]}, {st['pos'][2]})")
        if st.get("time"):
            bits.append(str(st["time"]))
        if st.get("activity"):
            bits.append(f"сейчас {st['activity']}")
        if st.get("nearby"):
            bits.append("рядом: " + ", ".join(str(x) for x in st["nearby"][:6]))
        world = f" («{self.world_name}»)" if self.world_name else ""
        return prompts.MC_RULES.format(world=world, state="; ".join(bits) or "в игре")
