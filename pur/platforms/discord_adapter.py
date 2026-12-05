"""Discord: личка и каналы на серверах (discord.py 2.x).

В Discord Developer Portal у бота должен быть включён Message Content Intent — без него на серверах
она не видит текст сообщений.
"""
import asyncio
import logging

import discord
import httpx

from ..textutil import split_text
from .base import Incoming, Platform
from .discord_voice import VoiceSession

log = logging.getLogger("dc")
STATUS = {"online": discord.Status.online, "idle": discord.Status.idle, "dnd": discord.Status.dnd}


def dur(sec):
    sec = int(sec or 0)
    return f"{sec // 60}:{sec % 60:02d}"


def attachments(msg):
    """Вложения, которые можно скачать: ref — ссылка на файл в Discord."""
    out = []
    for a in msg.attachments:
        ct = (a.content_type or "").split(";")[0]
        base = {"ref": getattr(a, "url", None), "size": getattr(a, "size", 0) or 0,
                "mime": ct or "application/octet-stream", "name": a.filename}
        if msg.flags.voice or (ct.startswith("audio/ogg") and a.duration):
            out.append(dict(base, kind="voice", label=f"голосовое {dur(a.duration)}", duration=a.duration or 0,
                            mime="audio/ogg"))
        elif ct.startswith("image/"):
            out.append(dict(base, kind="image", label="гифка" if ct == "image/gif" else "картинка"))
        elif ct.startswith("video/"):
            out.append(dict(base, kind="video", label="видео", duration=a.duration or 0, speech=True))
        elif ct.startswith("audio/"):
            out.append(dict(base, kind="audio", label=f"аудио «{a.filename}»", title=a.filename, duration=a.duration or 0))
    return out


def media_labels(msg, atts=None):
    atts = attachments(msg) if atts is None else atts
    out = [a["label"] for a in atts]
    known = {a["name"] for a in atts}
    for a in msg.attachments:
        if a.filename not in known:
            out.append(f"файл {a.filename}")
    for s in msg.stickers:
        out.append(f"стикер «{s.name}»")
    return out


class DiscordPlatform(Platform):
    name = "discord"
    limit = 1900

    def __init__(self, token):
        super().__init__()
        self.token = token
        intents = discord.Intents.default()
        intents.message_content = True
        intents.voice_states = True  # Нужен для отслеживания голосовых каналов
        self.client = discord.Client(intents=intents)
        self.ready = asyncio.Event()
        self.started = None
        self._presence = None
        self.voice_sessions = {}  # {channel_id: VoiceSession}
        self.mind = None  # Устанавливается в app.py после создания mind
        self.client.event(self.on_ready)

        @self.client.event
        async def on_message(msg):  # discord.py ищет обработчик по имени функции
            try:
                # Проверяем команды голосовых каналов
                if await self._handle_voice_command(msg):
                    return

                inc = self.parse(msg)
            except Exception:
                log.exception("не разобрал сообщение")
                return
            if inc and self.on_message:
                asyncio.ensure_future(self._handle(inc))

    async def on_ready(self):
        log.info("Discord: %s на связи, серверов: %d (%s)", self.client.user, len(self.client.guilds),
                 ", ".join(g.name for g in self.client.guilds)[:300])
        self.ready.set()
        self.started = self.started or asyncio.get_running_loop().time()
        if self._presence:
            await self.set_presence(*self._presence)

    async def start(self):
        try:
            await self.client.start(self.token)
        except discord.PrivilegedIntentsRequired:
            log.error("Discord: включи Message Content Intent в Developer Portal → Bot → Privileged Gateway "
                      "Intents и перезапусти. Пока Discord отключён.")
        except discord.LoginFailure:
            log.error("Discord: токен не подошёл (DISCORD_TOKEN в .env). Пока Discord отключён.")

    async def stop(self):
        await self.client.close()

    async def _handle(self, inc):
        try:
            await self.on_message(inc)
        except Exception:
            log.exception("ошибка обработки сообщения")

    def parse(self, msg):
        me = self.client.user
        if msg.author.bot or (me and msg.author.id == me.id):
            return None
        if msg.type not in (discord.MessageType.default, discord.MessageType.reply):
            return None
        dm = isinstance(msg.channel, discord.DMChannel)
        text = msg.clean_content or ""
        if me:  # «@Пур» в тексте — просто обращение
            text = text.replace(f"@{me.display_name}", "").replace(f"@{me.name}", "").strip() or text
        atts = attachments(msg)
        media = media_labels(msg, atts)
        if not text and not media:
            return None
        name = msg.author.display_name or msg.author.name
        ref = msg.reference.resolved if msg.reference else None
        reply_to_bot = isinstance(ref, discord.Message) and me is not None and ref.author.id == me.id
        quote = ""
        if isinstance(ref, discord.Message):
            q = (ref.clean_content or "…").replace("\n", " ")
            q = q[:100] + "…" if len(q) > 100 else q
            if reply_to_bot:
                quote = f"(в ответ на твоё сообщение «{q}»)"
            elif dm:
                quote = f"(в ответ на своё сообщение «{q}»)"
            else:
                quote = f"(в ответ на {ref.author.display_name}: «{q}»)"
        if dm:
            title, server = name, ""
        else:
            title = f"#{getattr(msg.channel, 'name', 'канал')}"
            server = msg.guild.name if msg.guild else ""
        return Incoming(platform="discord", chat_id=str(msg.channel.id), chat_kind="dm" if dm else "group",
                        chat_title=title, user_id=str(msg.author.id), user_name=name, text=text,
                        msg_id=str(msg.id), reply_to_bot=reply_to_bot,
                        mentions_bot=bool(me and me in msg.mentions), reply_quote=quote, media=media, attachments=atts,
                        server=server)

    async def _channel(self, chat_id):
        ch = self.client.get_channel(int(chat_id))
        if ch is None:
            ch = await self.client.fetch_channel(int(chat_id))
        return ch

    async def send(self, chat_id, text, reply_to=None):
        await self.ready.wait()
        ch = await self._channel(chat_id)
        sent = None
        for i, chunk in enumerate(split_text(text, self.limit)):
            kw = {}
            if reply_to and i == 0:
                kw["reference"] = discord.MessageReference(message_id=int(reply_to), channel_id=int(chat_id),
                                                           fail_if_not_exists=False)
                kw["mention_author"] = False
            sent = await ch.send(chunk, **kw)
        return str(sent.id) if sent else None

    async def download(self, ref) -> bytes:
        async with httpx.AsyncClient(timeout=120, follow_redirects=True) as c:
            r = await c.get(ref)
            r.raise_for_status()
            return r.content

    async def typing(self, chat_id):
        try:
            ch = await self._channel(chat_id)
            await ch.typing()  # одно «печатает…» (~10 с)
        except Exception:
            pass

    def can_react(self, emoji):
        return bool(emoji and emoji.strip())

    async def react(self, chat_id, msg_id, emoji):
        try:
            ch = await self._channel(chat_id)
            await ch.get_partial_message(int(msg_id)).add_reaction(emoji)
            return True
        except Exception as e:
            log.warning("реакция не встала: %s", e)
            return False

    async def set_presence(self, status, text=""):
        self._presence = (status, text)
        if not self.ready.is_set():
            return
        activity = discord.CustomActivity(name=text) if text else None
        await self.client.change_presence(status=STATUS.get(status, discord.Status.online), activity=activity)

    # --- Голосовые каналы ---

    async def _handle_voice_command(self, msg):
        """Обработать команды !войди, !выйди и !скажи для голосовых каналов. Возвращает True если команда обработана."""
        if msg.author.bot:
            return False
        if not self.mind:
            return False
        uid = str(msg.author.id)
        if not (self.mind.is_allowed("discord", uid) or self.mind.is_admin("discord", uid)):
            return False

        text = msg.content.strip()
        text_lower = text.lower()

        # Команда !скажи <текст> — тестовое воспроизведение
        if text_lower.startswith("!скажи ") or text_lower.startswith("!say "):
            # Извлекаем текст после команды
            prefix_len = 7 if text_lower.startswith("!скажи ") else 5
            say_text = text[prefix_len:].strip()

            if not say_text:
                await msg.channel.send("Использование: !скажи <текст>")
                return True

            # Проверяем, подключена ли к голосовому каналу
            active_session = None
            for session in self.voice_sessions.values():
                if session.is_connected():
                    active_session = session
                    break

            if not active_session:
                await msg.channel.send("Я не в голосовом канале. Сначала используй !войди")
                return True

            try:
                await msg.add_reaction("🔊")
                await active_session.say(say_text)
                log.info("тестовое воспроизведение: %s", say_text[:100])
            except Exception as e:
                await msg.channel.send(f"Не получилось сказать: {e}")
                log.error("ошибка воспроизведения: %s", e)

            return True

        if text_lower in ("!войди", "!войди голос", "!join", "!voice"):
            # Проверяем, находится ли автор в голосовом канале
            if not msg.author.voice or not msg.author.voice.channel:
                await msg.channel.send("Сначала зайди в голосовой канал, а потом позови меня!")
                return True

            channel = msg.author.voice.channel
            channel_id = str(channel.id)

            # Проверяем, не подключена ли уже
            if channel_id in self.voice_sessions and self.voice_sessions[channel_id].is_connected():
                await msg.channel.send("Я уже в голосовом канале!")
                return True

            try:
                session = VoiceSession(self.mind, channel)
                await session.join()
                self.voice_sessions[channel_id] = session
                note = ("Слушаю всех, отвечаю при обращении." if session.listening
                        else "Отвечаю голосом (для прослушивания речи установи discord-ext-voice-recv).")
                await msg.channel.send(f"Подключилась к {channel.name}. {note}")
                log.info("подключилась к голосовому каналу %s по команде от %s", channel.name, msg.author.name)
            except Exception as e:
                await msg.channel.send(f"Не получилось подключиться: {e}")
                log.error("ошибка подключения к голосовому каналу: %s", e)

            return True

        elif text_lower in ("!выйди", "!выйди голос", "!leave", "!disconnect"):
            # Отключаемся от голосового канала
            disconnected = False
            for channel_id, session in list(self.voice_sessions.items()):
                if session.is_connected():
                    await session.leave()
                    del self.voice_sessions[channel_id]
                    disconnected = True
                    log.info("отключилась от голосового канала по команде от %s", msg.author.name)

            if disconnected:
                await msg.channel.send("Вышла из голосового канала.")
            else:
                await msg.channel.send("Я не в голосовом канале.")

            return True

        return False

    def _session_for_chat(self, chat_id=None):
        """Найти активную голосовую сессию (сначала по гильдии текстового канала, иначе любую активную)."""
        sessions = [s for s in self.voice_sessions.values() if s.is_connected()]
        if not sessions:
            return None
        if chat_id is not None:
            try:
                ch = self.client.get_channel(int(chat_id))
                gid = getattr(getattr(ch, "guild", None), "id", None)
                if gid is not None:
                    for s in sessions:
                        if getattr(getattr(s.channel, "guild", None), "id", None) == gid:
                            return s
            except (TypeError, ValueError):
                pass
        return sessions[0]

    def has_voice(self, chat_id=None) -> bool:
        return self._session_for_chat(chat_id) is not None

    async def voice_say(self, chat_id, text):
        """Сказать текст голосом в голосовом канале (если подключена)."""
        session = self._session_for_chat(chat_id)
        if session:
            await session.say(text)
            return True
        return False

    def get_voice_context(self, chat_id=None, minutes=5):
        """Получить контекст последних разговоров из голосового канала."""
        session = self._session_for_chat(chat_id)
        return session.get_context(minutes) if session else ""
