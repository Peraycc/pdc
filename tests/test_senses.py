"""Зрение и слух (M6): фото, стикеры, видео, голосовые — без сети, с поддельными моделями.

    python tests/test_senses.py
"""
import asyncio
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.update(OWNER_TG="111", TG_ALLOWED_IDS="111", TG_ADMIN_IDS="111", FAST_MODE="0", LLM_API_KEY="x")

from pur.app import build  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.senses import ffmpeg_path  # noqa: E402
from pur.store import Store  # noqa: E402
from test_core import FakeLLM, FakePlatform, NoSearch, msg, settle  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")


class SensePlatform(FakePlatform):
    def __init__(self, name):
        super().__init__(name)
        self.files, self.downloads = {}, []

    async def download(self, ref):
        self.downloads.append(ref)
        if ref not in self.files:
            raise RuntimeError("нет файла")
        return self.files[ref]


class SenseLLM(FakeLLM):
    def __init__(self):
        super().__init__()
        self.looks, self.heard, self.vision_fail = [], [], False
        self.see = "рыжий кот спит на подоконнике, за окном снег"
        self.hear = "привет, я сегодня сдал экзамен по физике"

    async def chat(self, role, messages, **kw):
        if role == "vision":
            self.calls.append((role, messages))
            self.looks.append(messages[0]["content"])
            await asyncio.sleep(0)
            if self.vision_fail:
                raise RuntimeError("модель не понимает картинки")
            text = messages[0]["content"][0]["text"]
            return "улыбающийся смайлик, радость" if "стикер" in text else self.see
        return await super().chat(role, messages, **kw)

    async def transcribe(self, data, filename, mime, language=""):
        self.heard.append((filename, mime, len(data)))
        return self.hear


def media_msg(text="", **kw):
    m = msg("telegram", "111", "111", text)
    for k, v in kw.items():
        setattr(m, k, v)
    return m


async def main():
    ok = []

    def check(c, w):
        ok.append(bool(c))
        print(("✓ " if c else "✗ ") + w)

    clock = FakeClock(datetime(2026, 11, 8, 14, 0, tzinfo=TZ))
    store = Store(":memory:")
    tg = SensePlatform("telegram")
    llm = SenseLLM()
    mind, life = build({"telegram": tg}, clock=clock, store=store, llm=llm, search=NoSearch(), rng=random.Random(3))
    mind.sim.availability = lambda iid, now: (now, "", "free")
    real_ffmpeg = mind.senses.ffmpeg
    mind.senses.ffmpeg = None  # без ffmpeg — как на ПК до setup.bat
    await mind.on_incoming(msg("telegram", "111", "111", "привет"))
    await settle(mind, clock)
    cid = store.val("SELECT id FROM convs WHERE kind='dm'")
    last = lambda: store.val("SELECT content FROM messages WHERE conv_id=? AND role='user' ORDER BY id DESC LIMIT 1", cid)  # noqa: E731

    # ---------- фото с подписью ----------
    tg.files["PH"] = b"\xff\xd8jpeg"
    n0 = len(llm.calls)
    await mind.on_incoming(media_msg("смотри кто у меня", media=["фото"],
                                     attachments=[{"kind": "image", "label": "фото", "ref": "PH", "mime": "image/jpeg"}]))
    await settle(mind, clock)
    check("[фото: рыжий кот спит на подоконнике" in last() and last().endswith("смотри кто у меня"),
          f"фото рассмотрено, подпись на месте: {last()[:70]}")
    roles = [r for r, _ in llm.calls[n0:]]
    check(roles[:1] == ["vision"] and "chat" in roles, f"сначала рассмотрела, потом ответила: {roles}")
    img = llm.looks[-1][1]["image_url"]["url"]
    check(img.startswith("data:image/jpeg;base64,"), "картинка ушла модели как data-URL")
    chat_prompt = next(m for r, m in llm.calls[n0:] if r == "chat")
    check(any("рыжий кот" in (x["content"] if isinstance(x["content"], str) else "") for x in chat_prompt),
          "в разговоре она видит, что на фото")
    check("[фото: …] — что на фото" in chat_prompt[0]["content"], "в правилах — как понимать вложения")

    # ---------- голосовое ----------
    tg.files["VO"] = b"OggS-voice"
    clock.advance(300)
    await mind.on_incoming(media_msg(media=["голосовое 0:05"], attachments=[
        {"kind": "voice", "label": "голосовое 0:05", "ref": "VO", "duration": 5, "mime": "audio/ogg", "name": "voice.ogg"}]))
    await settle(mind, clock)
    check(last() == "[голосовое 0:05: «привет, я сегодня сдал экзамен по физике»]", f"голосовое расслышано: {last()}")
    check(llm.heard[-1][0] == "voice.ogg", "без ffmpeg звук ушёл как есть")
    hits = mind.recall.old_messages(cid, "экзамен физика", before_ts=clock.time() + 10) if mind.recall else []
    check(any("экзамен" in h["content"] for h in hits), "расслышанное ищется в памяти")

    # «Продолжение следует…» — выдумка распознавания на тишине
    llm.hear = "Продолжение следует..."
    tg.files["V2"] = b"OggS"
    clock.advance(300)
    await mind.on_incoming(media_msg(media=["голосовое 0:02"], attachments=[
        {"kind": "voice", "label": "голосовое 0:02", "ref": "V2", "duration": 2}]))
    await settle(mind, clock)
    check(last() == "[голосовое 0:02, слов не разобрать]", "выдумки распознавания на тишине отброшены")

    # ---------- не вышло ----------
    llm.vision_fail = True
    tg.files["PH2"] = b"jpeg"
    clock.advance(300)
    await mind.on_incoming(media_msg(media=["фото"], attachments=[{"kind": "image", "label": "фото", "ref": "PH2"}]))
    await settle(mind, clock)
    check(last() == "[фото — не получилось рассмотреть]", "модель без зрения — честно «не получилось»")
    llm.vision_fail = False
    clock.advance(300)
    await mind.on_incoming(media_msg(media=["фото"], attachments=[
        {"kind": "image", "label": "фото", "ref": "BIG", "size": 50 * 1024 * 1024}]))
    await settle(mind, clock)
    check("слишком большой" in last() and "BIG" not in tg.downloads, "огромный файл не качается")

    # ---------- стикер: один раз рассмотрела — запомнила ----------
    tg.files["ST"] = b"webp"
    n_look = len(llm.looks)
    for k in range(2):
        clock.advance(300)
        await mind.on_incoming(media_msg(media=["стикер 😀"], attachments=[
            {"kind": "sticker", "label": "стикер 😀", "ref": "ST", "uid": "U1", "emoji": "😀", "mime": "image/webp"}]))
        await settle(mind, clock)
    check(last() == "[стикер 😀: улыбающийся смайлик, радость]" and len(llm.looks) - n_look == 1,
          "стикер рассмотрен один раз, дальше — из памяти")

    # ---------- видео без ffmpeg — только превью ----------
    llm.hear = "смотри как он смешно чихает"
    tg.files["TH"] = b"thumb"
    tg.files["VID"] = b"mp4"
    clock.advance(300)
    await mind.on_incoming(media_msg(media=["видео 0:20"], attachments=[
        {"kind": "video", "label": "видео 0:20", "ref": "VID", "thumb": "TH", "duration": 20, "speech": True,
         "mime": "video/mp4", "name": "video.mp4"}]))
    await settle(mind, clock)
    check("превью" in llm.looks[-1][0]["text"] and "[видео 0:20: рыжий кот" in last() and "звук/речь" in last(),
          f"видео без ffmpeg: превью и звук: {last()[:90]}")

    # ---------- с настоящим ffmpeg: кадры из видео ----------
    if real_ffmpeg:
        tmp = Path(tempfile.mkdtemp())
        out = tmp / "t.mp4"
        subprocess.run([real_ffmpeg, "-f", "lavfi", "-i", "testsrc=duration=2:size=160x120:rate=10", "-y", str(out)],
                       capture_output=True)
        mind.senses.ffmpeg = real_ffmpeg
        frames = await mind.senses.frames(out.read_bytes(), 2)
        check(len(frames) >= 3 and all(f[:2] == b"\xff\xd8" for f in frames), f"ffmpeg вынул кадры из видео: {len(frames)}")
        shutil.rmtree(tmp, ignore_errors=True)
        mind.senses.ffmpeg = None
    else:
        print("· ffmpeg не найден — проверка кадров пропущена")

    # ---------- в чужой группе — ничего не качает ----------
    n_dl = len(tg.downloads)
    g = msg("telegram", "-77", "222", "", kind="group", title="чужая группа")
    g.media, g.attachments = ["фото"], [{"kind": "image", "label": "фото", "ref": "PH"}]
    await mind.on_incoming(g)
    await settle(mind, clock)
    check(len(tg.downloads) == n_dl, "в группе, где она не живёт, вложения не трогает")

    # ---------- без зрения и слуха вообще ----------
    mind.senses = None
    clock.advance(300)
    await mind.on_incoming(media_msg(media=["фото"], attachments=[{"kind": "image", "label": "фото", "ref": "PH"}]))
    await settle(mind, clock)
    check("не можешь это рассмотреть" in last(), "без модуля чувств — честная пометка")

    # 6. перебор цепочки моделей в Gateway.transcribe() и Gateway.speak()
    from pur.llm import Gateway, Provider
    gw = Gateway(store, clock, providers={"main": Provider("main", "http://fake", "k")})
    store.set_setting("model.audio", "bad-audio, good-audio")
    store.set_setting("model.tts", "bad-tts, good-tts")

    class FakeResp:
        def __init__(self, code, data=None, content=b""):
            self.status_code, self._data, self.content = code, data, content
            self.text = json.dumps(data) if isinstance(data, dict) else ""

        def json(self):
            return self._data

    async def fake_post(url, prov, **kw):
        m = (kw.get("data") or kw.get("json") or {}).get("model")
        if m == "bad-audio":
            return FakeResp(400, {"error": "wrong model"})
        if m == "good-audio":
            return FakeResp(200, {"text": "привет с второй модели"})
        if m == "bad-tts":
            return FakeResp(503, {"error": "down"})
        return FakeResp(200, content=b"ID3mp3bytes")

    gw._post = fake_post
    tr = await gw.transcribe(b"ogg", "v.ogg", "audio/ogg", "ru")
    sp = await gw.speak("тест")
    check(tr == "привет с второй модели" and sp == b"ID3mp3bytes",
          "transcribe() и speak() перебирают цепочку моделей при ошибке первой")
    await gw.close()

    print(f"\n{sum(ok)}/{len(ok)} проверок пройдено")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
