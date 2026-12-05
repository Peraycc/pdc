"""Telegram Bot API (long polling) без тяжёлых библиотек."""
import asyncio
import logging

import httpx

from ..textutil import split_text
from .base import Incoming, Platform

log = logging.getLogger("tg")

# Эмодзи, которые боты могут ставить реакцией в Telegram
REACTIONS = set("👍 👎 ❤ 🔥 🥰 👏 😁 🤔 🤯 😱 🤬 😢 🎉 🤩 🤮 💩 🙏 👌 🕊 🤡 🥱 🥴 😍 🐳 ❤‍🔥 🌚 🌭 💯 🤣 ⚡ "
                "🍌 🏆 💔 🤨 😐 🍓 🍾 💋 🖕 😈 😴 😭 🤓 👻 👨‍💻 👀 🎃 🙈 😇 😨 🤝 ✍ 🤗 🫡 🎅 🎄 ☃ 💅 🤪 "
                "🗿 🆒 💘 🙉 🦄 😘 💊 🙊 😎 👾 🤷‍♂ 🤷 🤷‍♀ 😡".split())


def dur(sec):
    sec = int(sec or 0)
    return f"{sec // 60}:{sec % 60:02d}"


def attachments(msg):
    """Вложения, которые можно скачать и рассмотреть/послушать (в Telegram — одно на сообщение).

    label — как вложение выглядит в переписке, пока его не рассмотрели: «фото», «голосовое 0:12».
    """
    out = []
    if msg.get("photo"):
        p = msg["photo"][-1]  # самое большое разрешение
        out.append({"kind": "image", "label": "фото", "ref": p.get("file_id"), "size": p.get("file_size", 0),
                    "mime": "image/jpeg"})
    elif msg.get("sticker"):
        st = msg["sticker"]
        animated = st.get("is_animated") or st.get("is_video")
        thumb = (st.get("thumbnail") or st.get("thumb") or {}).get("file_id")
        out.append({"kind": "sticker", "label": f"стикер {st.get('emoji', '')}".strip(), "emoji": st.get("emoji", ""),
                    "ref": thumb if animated else st.get("file_id"), "uid": st.get("file_unique_id"),
                    "mime": "image/jpeg" if animated else "image/webp"})
    elif msg.get("voice"):
        v = msg["voice"]
        out.append({"kind": "voice", "label": f"голосовое {dur(v.get('duration'))}", "ref": v.get("file_id"),
                    "duration": v.get("duration", 0), "size": v.get("file_size", 0),
                    "mime": v.get("mime_type", "audio/ogg"), "name": "voice.ogg"})
    else:
        for key, label in (("video_note", "видеокружок"), ("animation", "гифка"), ("video", "видео")):
            v = msg.get(key)
            if v:
                out.append({"kind": "video", "label": f"{label} {dur(v.get('duration'))}" if key != "animation" else label,
                            "ref": v.get("file_id"), "duration": v.get("duration", 0), "size": v.get("file_size", 0),
                            "thumb": (v.get("thumbnail") or v.get("thumb") or {}).get("file_id"),
                            "mime": v.get("mime_type", "video/mp4"), "name": "video.mp4",
                            "speech": key == "video_note" or (key == "video" and v.get("duration", 0) <= 180)})
                break
        else:
            doc = msg.get("document") or {}
            a = msg.get("audio") or (doc if doc.get("mime_type", "").startswith("audio/") else None)
            if a:
                title = " — ".join(x for x in (a.get("performer"), a.get("title")) if x) or a.get("file_name", "")
                out.append({"kind": "audio", "label": f"аудио «{title}»" if title else "аудио", "title": title,
                            "ref": a.get("file_id"), "duration": a.get("duration", 0), "size": a.get("file_size", 0),
                            "mime": a.get("mime_type", "audio/mpeg"), "name": a.get("file_name") or "audio.mp3"})
            elif doc.get("mime_type", "").startswith("image/"):
                out.append({"kind": "image", "label": "картинка", "ref": doc.get("file_id"), "size": doc.get("file_size", 0),
                            "mime": doc["mime_type"]})
    return out


def media_labels(msg, atts=None):
    """Пометки вложений для переписки (в том же порядке, что и attachments, плюс прочие файлы)."""
    out = [a["label"] for a in (atts if atts is not None else attachments(msg))]
    doc = msg.get("document") or {}
    if doc and not msg.get("animation") and not out:
        out.append(f"файл {doc.get('file_name', '')}".strip())
    return out


class TelegramPlatform(Platform):
    name = "telegram"
    limit = 4000

    def __init__(self, token, proxy=""):
        super().__init__()
        self.token = token
        self.base = f"https://api.telegram.org/bot{token}"
        kw = {"proxy": proxy} if proxy else {}
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(70, connect=20), **kw)
        self.bot_id, self.username = None, ""
        self._stop = False

    async def call(self, method, retries=3, **params):
        """Запрос к Bot API. Сетевые сбои (таймаут подключения и т.п.) повторяет с паузой."""
        for attempt in range(1, retries + 1):
            try:
                r = await self.client.post(f"{self.base}/{method}", json=params)
                break
            except httpx.TransportError as e:
                if attempt == retries:
                    raise RuntimeError(f"{method}: нет связи с Telegram ({type(e).__name__})") from e
                log.warning("%s: %s, повтор %d", method, type(e).__name__, attempt)
                await asyncio.sleep(2 * attempt)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"{method}: {data.get('error_code')} {data.get('description')}")
        return data["result"]

    async def start(self):
        me = await self.call("getMe")
        self.bot_id, self.username = me["id"], me.get("username", "")
        log.info("Telegram: бот @%s на связи", self.username)
        offset, conflicts, wait = 0, 0, 5
        while not self._stop:
            try:
                updates = await self.call("getUpdates", retries=1, offset=offset, timeout=50,
                                          allowed_updates=["message"])
                conflicts, wait = 0, 5
            except Exception as e:
                if "409" in str(e):
                    conflicts += 1
                    if conflicts in (1, 20):
                        log.error("Telegram: этот токен уже слушает другая программа (скорее всего v1 на "
                                  "телефоне). Останови её или дай v2 отдельного бота.")
                else:
                    log.warning("getUpdates: %s", str(e) or type(e).__name__)
                await asyncio.sleep(wait)
                wait = min(wait * 2, 120)
                continue
            for u in updates:
                offset = u["update_id"] + 1
                try:
                    inc = self.parse(u.get("message"))
                except Exception:
                    log.exception("не разобрал сообщение")
                    continue
                if inc and self.on_message:
                    asyncio.ensure_future(self._handle(inc))

    async def _handle(self, inc):
        try:
            await self.on_message(inc)
        except Exception:
            log.exception("ошибка обработки сообщения")

    def parse(self, msg):
        if not msg:
            return None
        chat = msg["chat"]
        if chat["type"] not in ("private", "group", "supergroup"):
            return None
        sender = msg.get("from") or {}
        if sender.get("is_bot"):
            return None
        text = msg.get("text") or msg.get("caption") or ""
        atts = attachments(msg)
        media = media_labels(msg, atts)
        if not text and not media:
            return None
        is_group = chat["type"] != "private"
        name = " ".join(x for x in (sender.get("first_name"), sender.get("last_name")) if x) or sender.get("username", "")
        mentions = bool(self.username) and f"@{self.username.lower()}" in text.lower()
        rt = msg.get("reply_to_message") or {}
        reply_to_bot = (rt.get("from") or {}).get("id") == self.bot_id
        quote = ""
        if rt:
            q = (rt.get("text") or rt.get("caption") or "…").replace("\n", " ")
            q = q[:100] + "…" if len(q) > 100 else q
            if reply_to_bot:
                quote = f"(в ответ на твоё сообщение «{q}»)"
            elif not is_group:
                quote = f"(в ответ на своё сообщение «{q}»)"
            else:
                quote = f"(в ответ на {(rt.get('from') or {}).get('first_name', 'кого-то')}: «{q}»)"
        return Incoming(platform="telegram", chat_id=str(chat["id"]), chat_kind="group" if is_group else "dm",
                        chat_title=chat.get("title") or name, user_id=str(sender.get("id")), user_name=name,
                        text=text, msg_id=str(msg["message_id"]), reply_to_bot=reply_to_bot,
                        mentions_bot=mentions, reply_quote=quote, media=media, attachments=atts)

    async def download(self, ref) -> bytes:
        info = await self.call("getFile", file_id=ref)
        r = await self.client.get(f"https://api.telegram.org/file/bot{self.token}/{info['file_path']}", timeout=120)
        r.raise_for_status()
        return r.content

    async def stop(self):
        self._stop = True
        await self.client.aclose()

    async def send(self, chat_id, text, reply_to=None, markup=None):
        res = None
        chunks = split_text(text, self.limit)
        for i, chunk in enumerate(chunks):
            params = {"chat_id": int(chat_id), "text": chunk}
            if markup and i == len(chunks) - 1:
                params["reply_markup"] = markup
            if reply_to and i == 0:
                params["reply_parameters"] = {"message_id": int(reply_to), "allow_sending_without_reply": True}
            res = await self.call("sendMessage", **params)
        return str(res["message_id"]) if res else None

    async def typing(self, chat_id):
        try:
            await self.call("sendChatAction", retries=1, chat_id=int(chat_id), action="typing")
        except Exception:
            pass

    def can_react(self, emoji):
        return emoji.replace("️", "") in REACTIONS

    async def react(self, chat_id, msg_id, emoji):
        try:
            await self.call("setMessageReaction", chat_id=int(chat_id), message_id=int(msg_id),
                            reaction=[{"type": "emoji", "emoji": emoji}])
            return True
        except Exception as e:
            log.warning("реакция не встала: %s", e)
            return False

    async def set_menu_button(self, chat_id, url, text="Пульт"):
        """Кнопка мини-приложения слева от поля ввода в личке с ботом. Без url — обычная кнопка меню."""
        button = {"type": "web_app", "text": text, "web_app": {"url": url}} if url else {"type": "default"}
        await self.call("setChatMenuButton", chat_id=int(chat_id), menu_button=button)
