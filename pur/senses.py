"""Зрение и слух: фото, стикеры, гифки, видео и кружки → описание; голосовые и аудио → текст.

Модели: роль vision (понимает картинки) и audio (распознавание речи, /audio/transcriptions).
ffmpeg (FFMPEG_PATH или в PATH, setup.bat кладёт его в tools/) нужен, чтобы вынуть кадры из видео
и перегнать звук в WAV; без него у видео видно только превью, а звук уходит как есть.

В переписке вложение сначала выглядит пометкой «[голосовое 0:12]»; когда она его рассмотрела
или послушала, пометка меняется на «[голосовое 0:12: «текст»]». Если не вышло — честно
«[фото — не получилось рассмотреть]», и она так и отвечает.
"""
import asyncio
import base64
import json
import logging
import os
import shutil
import tempfile
from pathlib import Path

from . import config

log = logging.getLogger("senses")
MAX_DOWNLOAD = 20 * 1024 * 1024  # больше Bot API Telegram скачать не даёт
MAX_AUDIO = 5 * 60               # песни длиннее — только название
# Whisper на тишине и музыке любит выдумывать такие фразы
HALLUCINATIONS = ("субтитры", "продолжение следует", "спасибо за просмотр", "dimatorzok",
                  "редактор субтитров", "подписывайтесь на канал", "thank you for watching")

LOOK = """Ты — глаза персонажа в переписке. Опиши присланное изображение для того, кто его не видит: 2–4 предложения, конкретно, без вступлений. Кто или что изображено, важные детали, текст на картинке (дословно, если короткий). Если это скриншот игры или мем — какая игра или мем и что происходит.{hint}"""
LOOK_VIDEO = """Ты — глаза персонажа в переписке. Это {n} кадров из одного видео по порядку{dur}. Опиши, что происходит: 2–4 предложения, конкретно, без вступлений. Если это игра — какая и что в ней происходит."""
LOOK_STICKER = """Это стикер из мессенджера. Одной короткой фразой: что на нём и какую эмоцию он передаёт."""
FAILED = {"image": "не получилось рассмотреть", "sticker": "", "video": "не получилось посмотреть",
          "voice": "не получилось послушать", "audio": ""}


def ffmpeg_path():
    for p in (config.FFMPEG_PATH, str(Path(__file__).resolve().parent.parent / "tools" / "ffmpeg.exe")):
        if p and Path(p).exists():
            return p
    return shutil.which("ffmpeg")


async def run_ffmpeg(exe, *args):
    proc = await asyncio.create_subprocess_exec(exe, *args, stdout=asyncio.subprocess.DEVNULL,
                                                stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    return proc.returncode == 0, err.decode(errors="ignore")[-200:]


class Senses:
    def __init__(self, mind):
        self.mind = mind
        self.ffmpeg = ffmpeg_path()
        if not self.ffmpeg:
            log.info("ffmpeg не найден — у видео будет видно только превью (setup.bat кладёт его в tools/)")

    @property
    def llm(self):
        return self.mind.llm

    # ---------- главный вход ----------
    async def perceive(self, platform, att):
        """Описание вложения для переписки — уже в квадратных скобках не нужно, только текст."""
        label = att["label"]
        try:
            if att.get("size", 0) > MAX_DOWNLOAD:
                return f"{label} — слишком большой файл, не открывается"
            kind = att["kind"]
            if kind == "sticker":
                return await self.sticker(platform, att)
            if kind == "image":
                desc = await self.look(await platform.download(att["ref"]), att.get("mime", "image/jpeg"))
                return f"{label}: {desc}" if desc else f"{label} — {FAILED['image']}"
            if kind == "voice":
                text = await self.listen(await platform.download(att["ref"]), att)
                if text is None:
                    return f"{label} — {FAILED['voice']}"
                return f"{label}: «{text}»" if text else f"{label}, слов не разобрать"
            if kind == "audio":
                if att.get("duration", 0) > MAX_AUDIO:
                    return label
                text = await self.listen(await platform.download(att["ref"]), att)
                return f"{label}; слова: «{text}»" if text else label
            if kind == "video":
                return await self.video(platform, att)
        except Exception as e:
            log.warning("не получилось воспринять %s: %s", label, str(e)[:200])
        fail = FAILED.get(att["kind"])
        return f"{label} — {fail}" if fail else label

    # ---------- зрение ----------
    async def look(self, data, mime, hint=""):
        return await self.ask(LOOK.format(hint=hint), [(data, mime)])

    async def ask(self, prompt, images, max_tokens=1500):  # думающие модели тратят часть на размышления
        content = [{"type": "text", "text": prompt}]
        for data, mime in images:
            content.append({"type": "image_url", "image_url": {
                "url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}})
        text = await self.llm.chat("vision", [{"role": "user", "content": content}],
                                   max_tokens=max_tokens, temperature=0.3)
        text = (text or "").strip()
        log.info("рассмотрела: %s", text[:120])
        return text[:900]

    async def sticker(self, platform, att):
        key = f"sticker:{att.get('uid')}" if att.get("uid") else None
        cache = json.loads(self.mind.store.setting("stickers", "{}") or "{}") if key else {}
        if key and key in cache:
            return cache[key]
        if not att.get("ref"):
            return att["label"]
        desc = await self.ask(LOOK_STICKER, [(await platform.download(att["ref"]), att.get("mime", "image/webp"))],
                              max_tokens=600)
        out = f"{att['label']}: {desc}" if desc else att["label"]
        if key and desc:
            cache[key] = out
            if len(cache) > 500:
                cache = dict(list(cache.items())[-400:])
            self.mind.store.set_setting("stickers", json.dumps(cache, ensure_ascii=False))
        return out

    async def video(self, platform, att):
        label, frames, speech = att["label"], [], None
        data = None
        if self.ffmpeg and att.get("size", 0) <= MAX_DOWNLOAD:
            data = await platform.download(att["ref"])
            frames = await self.frames(data, att.get("duration") or 0)
        if frames:
            d = f", длительность {att['duration']} сек" if att.get("duration") else ""
            visual = await self.ask(LOOK_VIDEO.format(n=len(frames), dur=d), [(f, "image/jpeg") for f in frames])
        elif att.get("thumb"):
            visual = await self.look(await platform.download(att["thumb"]), "image/jpeg",
                                     " Это превью видео, само видео не видно.")
        else:
            visual = ""
        if att.get("speech"):
            if data is None and att.get("size", 0) <= MAX_DOWNLOAD:
                data = await platform.download(att["ref"])
            if data is not None:
                speech = await self.listen(data, att)
        out = label + (f": {visual}" if visual else "")
        if speech:
            out += ("; говорит" if "кружок" in label else "; звук/речь") + f": «{speech}»"
        if not visual and not speech:
            out += f" — {FAILED['video']}"
        return out

    async def frames(self, video, duration, n=4):
        times = [duration * k for k in (0.1, 0.4, 0.7, 0.95)] if duration > 1 else [0, 0.5, 1]
        out = []
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "in.mp4")
            Path(src).write_bytes(video)
            for i, t in enumerate(times[:n]):
                dst = os.path.join(tmp, f"f{i}.jpg")
                await run_ffmpeg(self.ffmpeg, "-ss", f"{t:.2f}", "-i", src, "-frames:v", "1",
                                 "-vf", "scale=512:-2", "-q:v", "5", "-y", dst)
                if os.path.exists(dst):
                    out.append(Path(dst).read_bytes())
        return out

    # ---------- слух ----------
    async def to_wav(self, data, name):
        ext = os.path.splitext(name or "")[1] or ".bin"
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "in" + ext), os.path.join(tmp, "out.wav")
            Path(src).write_bytes(data)
            ok, err = await run_ffmpeg(self.ffmpeg, "-y", "-i", src, "-vn", "-ac", "1", "-ar", "16000",
                                       "-c:a", "pcm_s16le", "-t", str(MAX_AUDIO), dst)
            if not ok or not os.path.exists(dst):
                log.warning("ffmpeg не перегнал %s в wav: %s", name, err)
                return None
            return Path(dst).read_bytes()

    async def listen(self, data, att):
        """Текст из звука; "" — ничего не разобрать; None — не получилось послушать."""
        name, mime = att.get("name") or "audio.ogg", att.get("mime") or "audio/ogg"
        if self.ffmpeg:
            wav = await self.to_wav(data, name)
            if wav:
                data, name, mime = wav, "audio.wav", "audio/wav"
        try:
            text = (await self.llm.transcribe(data, name, mime, language="ru") or "").strip()
        except Exception as e:
            log.warning("не получилось послушать %s: %s", att["label"], str(e)[:200])
            return None
        if len(text) < 80 and any(h in text.lower() for h in HALLUCINATIONS):
            text = ""
        log.info("послушала %s: %s", att["label"], text[:100] or "(не разобрать)")
        return text[:1500]

    @staticmethod
    def listen_time(att):
        """Сколько секунд она слушает, прежде чем ответить."""
        d = att.get("duration", 0) or 0
        return {"voice": min(d, 110), "audio": min(d, 40)}.get(att["kind"], min(d, 30) if att["kind"] == "video" else 0)
