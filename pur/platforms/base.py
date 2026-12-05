"""Общий формат сообщений и интерфейс платформы. Ядро не знает, Telegram это или Discord."""
from dataclasses import dataclass, field


@dataclass
class Incoming:
    platform: str             # telegram | discord
    chat_id: str              # id чата/канала на платформе
    chat_kind: str            # dm | group
    chat_title: str
    user_id: str              # id автора на платформе
    user_name: str
    text: str                 # текст (у медиа — подпись или пометка вроде [фото])
    msg_id: str
    reply_to_bot: bool = False
    mentions_bot: bool = False
    reply_quote: str = ""     # «(в ответ на …)» — уже готовая пометка
    media: list = field(default_factory=list)  # пометки вложений: «фото», «голосовое 0:12»…
    server: str = ""          # Discord: название сервера
    attachments: list = field(default_factory=list)  # что можно скачать: {kind, label, ref, mime, duration…}

    @property
    def command(self):
        """('/status', 'аргументы') или (None, None). В Discord подходит и «!status»."""
        t = (self.text or "").strip()
        if not t or t[0] not in "/!" or (t[0] == "!" and self.platform not in ("discord", "minecraft")):
            return None, None
        head, _, args = t.partition(" ")
        name = "/" + head[1:].split("@")[0].lower()
        return (name, args.strip()) if len(name) > 1 else (None, None)


class Platform:
    name = "base"
    limit = 4000              # максимум символов в одном сообщении
    fast_typing = False       # без долгой имитации «печатает…» (для игровых чатов)

    def __init__(self):
        self.on_message = None  # async callback(Incoming)

    def can_deliver(self, chat_ext: str = "") -> bool:
        """Готова ли платформа принять сообщение прямо сейчас (например, бот в мире)."""
        return True

    async def start(self):
        """Работает, пока не остановят. Входящие отдаёт в self.on_message."""
        raise NotImplementedError

    async def stop(self):
        pass

    async def send(self, chat_id, text, reply_to=None) -> str | None:
        """Отправляет (длинное — частями). Возвращает id последнего сообщения."""
        raise NotImplementedError

    async def typing(self, chat_id):
        pass

    async def download(self, ref) -> bytes:
        """Скачать вложение (ref — из Incoming.attachments)."""
        raise NotImplementedError

    def can_react(self, emoji) -> bool:
        return False

    async def react(self, chat_id, msg_id, emoji) -> bool:
        return False

    async def set_presence(self, status: str, text: str = ""):
        """status: online | idle | dnd. Где платформа не умеет — ничего не делает."""
