"""Разбор входящих сообщений адаптерами (без сети).   python tests/test_platforms.py"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import discord  # noqa: E402

from pur.platforms.discord_adapter import DiscordPlatform  # noqa: E402
from pur.platforms.telegram import TelegramPlatform  # noqa: E402


def dmsg(channel, content, author_id=5, mentions=(), ref=None, attachments=(), voice=False):
    m = MagicMock(spec=discord.Message)
    m.author = NS(id=author_id, bot=False, display_name="Алекс", name="alex")
    m.type = discord.MessageType.reply if ref else discord.MessageType.default
    m.channel, m.content, m.clean_content = channel, content, content
    m.mentions, m.attachments, m.stickers = list(mentions), list(attachments), []
    m.flags = NS(voice=voice)
    m.reference = NS(resolved=ref) if ref else None
    m.id = 42
    m.guild = getattr(channel, "guild", None)
    return m


async def main():
    ok = []

    def check(c, w):
        ok.append(bool(c))
        print(("✓ " if c else "✗ ") + w)

    p = DiscordPlatform("fake")
    me = NS(id=1, display_name="Пур", name="pur")
    p.client._connection.user = me  # как после входа
    dm = MagicMock(spec=discord.DMChannel); dm.id = 100
    inc = p.parse(dmsg(dm, "привет"))
    check(inc and inc.chat_kind == "dm" and inc.chat_id == "100" and inc.user_id == "5", "Discord: личка")
    text_ch = MagicMock(spec=discord.TextChannel); text_ch.id = 200; text_ch.name = "общий"
    text_ch.guild = NS(name="Клуб")
    inc = p.parse(dmsg(text_ch, "@Пур го играть", mentions=[me]))
    check(inc.chat_kind == "group" and inc.mentions_bot and inc.text == "го играть" and inc.server == "Клуб"
          and inc.chat_title == "#общий", "Discord: канал, обращение через @, сервер")
    bot_msg = MagicMock(spec=discord.Message); bot_msg.author = NS(id=1, display_name="Пур")
    bot_msg.clean_content = "я тут"
    inc = p.parse(dmsg(text_ch, "ага", ref=bot_msg))
    check(inc.reply_to_bot and "в ответ на твоё сообщение «я тут»" in inc.reply_quote, "Discord: ответ на её сообщение")
    att = NS(content_type="image/png", filename="a.png", duration=None, url="https://cdn/a.png", size=1000)
    inc = p.parse(dmsg(dm, "", attachments=[att]))
    check(inc and inc.media and "картинка" in inc.media[0], "Discord: картинка без текста")
    check(inc.attachments and inc.attachments[0]["kind"] == "image" and inc.attachments[0]["ref"] == "https://cdn/a.png",
          "Discord: картинку можно скачать и рассмотреть")
    voice = NS(content_type="audio/ogg", filename="voice-message.ogg", duration=12.4, url="https://cdn/v.ogg", size=9000)
    inc = p.parse(dmsg(dm, "", attachments=[voice], voice=True))
    check(inc and "голосовое 0:12" in inc.media[0], "Discord: голосовое")
    check(p.parse(dmsg(dm, "сам себе", author_id=1)) is None, "Discord: свои сообщения не читает")
    check(dmsg and p.parse(dmsg(dm, "!status")).command == ("/status", ""), "Discord: команда через !")

    t = TelegramPlatform("fake")
    t.bot_id, t.username = 9, "pur01_bot"
    u = {"message_id": 7, "chat": {"id": -50, "type": "supergroup", "title": "TestGroup"},
         "from": {"id": 5, "first_name": "Алекс"}, "text": "@pur01_bot ты тут?",
         "reply_to_message": {"from": {"id": 9}, "text": "привет"}}
    inc = t.parse(u)
    check(inc.chat_kind == "group" and inc.mentions_bot and inc.reply_to_bot and inc.chat_title == "TestGroup",
          "Telegram: группа, упоминание, ответ ей")
    inc = t.parse({"message_id": 8, "chat": {"id": 5, "type": "private"}, "from": {"id": 5, "first_name": "Алекс"},
                   "voice": {"duration": 75, "file_id": "VOICE1"}})
    check(inc and "голосовое 1:15" in inc.media[0], "Telegram: голосовое")
    check(inc.attachments[0]["kind"] == "voice" and inc.attachments[0]["ref"] == "VOICE1", "Telegram: голосовое можно послушать")
    inc = t.parse({"message_id": 10, "chat": {"id": 5, "type": "private"}, "from": {"id": 5, "first_name": "Алекс"},
                   "caption": "смотри", "photo": [{"file_id": "s", "file_size": 10}, {"file_id": "BIG", "file_size": 900}]})
    check(inc.media == ["фото"] and inc.attachments[0]["ref"] == "BIG" and inc.text == "смотри",
          "Telegram: фото — самое большое, с подписью")
    inc = t.parse({"message_id": 11, "chat": {"id": 5, "type": "private"}, "from": {"id": 5, "first_name": "Алекс"},
                   "video_note": {"file_id": "VN", "duration": 8, "thumbnail": {"file_id": "TH"}}})
    check(inc.attachments[0]["kind"] == "video" and inc.attachments[0]["speech"] and "видеокружок 0:08" in inc.media[0],
          "Telegram: кружок — и картинка, и речь")
    check(t.parse({"message_id": 9, "chat": {"id": 5, "type": "private"}, "from": {"id": 5},
                   "text": "!status"}).command == (None, None), "Telegram: «!» — не команда")
    await t.client.aclose()

    # 16-bit signed PCM VAD и проверка прав в голосовых командах Discord
    import struct
    from pur.platforms.discord_voice import AudioBuffer
    buf = AudioBuffer(1, "Алекс")
    quiet = struct.pack("<100h", *([-1] * 100))
    buf.add_frame(quiet, 1.0)
    check(not buf.is_speaking, "AudioBuffer: 16-bit PCM шум (-1) не триггерит речь")
    loud = struct.pack("<100h", *([8000] * 100))
    buf.add_frame(loud, 2.0)
    check(buf.is_speaking, "AudioBuffer: 16-bit PCM речь активирует буфер")
    p.mind = NS(is_allowed=lambda pl, uid: False, is_admin=lambda pl, uid: False)
    check(await p._handle_voice_command(dmsg(dm, "!войди", author_id=999)) is False,
          "Discord Voice: чужой пользователь не может вызвать !войди")

    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
