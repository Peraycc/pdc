"""Погружение (M5): детектор повторов и откровения в разговоре. Без сети.

    python tests/test_repeats.py
"""
import asyncio
import json
import os
import random
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.update(OWNER_TG="111", TG_ALLOWED_IDS="111", TG_ADMIN_IDS="111", FAST_MODE="0", LLM_API_KEY="x")

from pur.app import build  # noqa: E402
from pur.character import World  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.repeats import Repeats  # noqa: E402
from pur.store import Store  # noqa: E402
from test_core import FakeLLM, FakePlatform, NoSearch, msg, settle  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")


def at(d, h, m=0):
    return datetime(2026, 11, d, h, m, tzinfo=TZ).timestamp()


def say(*texts, actions=None):
    return {"thought": "", "decision": "reply", "messages": [{"text": t} for t in texts], "actions": actions or []}


async def main():
    ok = []

    def check(c, w):
        ok.append(bool(c))
        print(("✓ " if c else "✗ ") + w)

    # ---------- сам детектор ----------
    world = World(ROOT / "worlds" / "pur01")
    R = Repeats(world.character.get("repeats"))
    check(R.gimmicks and R.window == 30, "настройки повторов читаются из карточки")
    mine = ["сегодня весь день паяла плату для фотоловушки, руки пахнут канифолью"]
    iss = R.issues("весь день сегодня паяла плату для ловушки, и руки пахнут канифолью", mine)
    check(R.is_dup(iss), f"почти дословный повтор пойман: {iss}")
    check(not R.issues("а у тебя как прошёл день? ты же собирался к врачу", mine), "другое сообщение — чисто")
    check(not R.issues("спокойной ночи", ["спокойной ночи"]), "короткое «спокойной ночи» повтором не считается")

    filler = [f"мелочь номер {k}" for k in range(20)]
    iss = R.issues("ой, кулеры опять загудели", ["у меня кулеры шумят ужасно"] + filler[:5])
    check("снова про кулеры" in iss, "кулеры чаще раза в 15 сообщений — гиммик")
    check(not R.issues("ой, кулеры опять загудели", ["у меня кулеры шумят ужасно"] + filler),
          "давнее упоминание кулеров не мешает")

    worn = ["вчера смотрела сериал про маяк", "опять смотрела сериал про маяк, две серии"]
    iss = R.issues("ночью тоже смотрела сериал про маяк, а потом пошла в поле считать звёзды и чинить антенну", worn)
    check(any("смотрела сериал про маяк" in x for x in iss), f"заезженная фраза — в исходном виде: {iss}")
    check(any("смотрела сериал про маяк" in x for x in R.avoid(worn)), "и попадает в «не повторяй» для промпта")

    ops = ["слушай, а у вас снег уже?", "слушай, я тут ловушку проверила"]
    check(any("слушай" in x for x in R.issues("слушай, а что ты ешь на завтрак", ops)), "одинаковый зачин подряд")
    check(any("слушай" in x for x in R.avoid(ops)), "зачин — в «не повторяй»")
    parts = R.check(["нашла в лесу шишку размером с кулак, честно", "нашла в лесу шишку размером с кулак, честно!"], [])
    check(parts and parts[0][0] == 1, "дубль внутри одного ответа тоже ловится")

    # ---------- в разговоре ----------
    clock = FakeClock(at(8, 14))
    store = Store(":memory:")
    tg = FakePlatform("telegram")
    llm = FakeLLM()
    mind, life = build({"telegram": tg}, clock=clock, store=store, llm=llm, search=NoSearch(), rng=random.Random(5))
    mind.sim.availability = lambda iid, now: (now, "", "free")
    await mind.on_incoming(msg("telegram", "111", "111", "привет"))
    await settle(mind, clock)
    cid = store.val("SELECT id FROM convs WHERE kind='dm'")
    iid = store.val("SELECT id FROM instances")
    conv = mind.ident.conv(cid)
    store.run("INSERT INTO messages(conv_id, platform, chat_ext, role, content, ts) VALUES(?,?,?,?,?,?)",
              cid, "telegram", "111", "assistant", "сегодня весь день паяла плату для фотоловушки, руки пахнут канифолью",
              mind.now() - 600)

    tg.sent.clear()
    n0 = len([c for c in llm.calls if c[0] == "chat"])
    llm.queue = [say("сегодня весь день паяла плату для фотоловушки, и руки пахнут канифолью"),
                 say("доделала плату! завтра понесу ловушку к ручью")]
    clock.advance(120)
    await mind.on_incoming(msg("telegram", "111", "111", "что сегодня делала?"))
    await settle(mind, clock)
    chats = [c for c in llm.calls if c[0] == "chat"][n0:]
    sent = [t for _, t, _ in tg.sent]
    check(len(chats) == 2 and "ВАЖНО: твой черновик" in chats[1][1][0]["content"],
          "черновик с повтором отправлен на переписку один раз")
    stored = store.val("SELECT content FROM messages WHERE role='assistant' ORDER BY id DESC LIMIT 1")
    check(sent and "доделала плату" in stored and not any("канифол" in t for t in sent), f"ушёл переписанный ответ: {stored}")
    st = mind.conv_state(cid)
    check(st.get("rep_caught") == 1 and st.get("rep_last"), "пойманный повтор виден в состоянии разговора")
    check("Ты в последних сообщениях уже повторялась" not in chats[0][1][0]["content"],
          "без повторов — блока «не повторяй» в промпте нет")

    # дубль-часть выбрасывается, если и переписанный ответ повторяется
    tg.sent.clear()
    dup = say("ну а я ловушку у ручья проверила утром", "доделала плату! завтра понесу ловушку к ручью")
    llm.queue = [dup, dup]
    clock.advance(120)
    await mind.on_incoming(msg("telegram", "111", "111", "а ещё?"))
    await settle(mind, clock)
    sent = [t for _, t, _ in tg.sent]
    stored = store.val("SELECT content FROM messages WHERE role='assistant' ORDER BY id DESC LIMIT 1")
    check(len(sent) == 1 and "ручья проверила" in stored, f"повторяющаяся часть выброшена: {sent}")

    # в «срочном» разговоре ничего не переписывается
    n0 = len([c for c in llm.calls if c[0] == "chat"])
    llm.queue = [say("ну а я ловушку у ручья проверила утром")]
    clock.advance(120)
    await mind.on_incoming(msg("telegram", "111", "111", "мне очень плохо, не хочу жить"))
    await settle(mind, clock)
    check(len([c for c in llm.calls if c[0] == "chat"]) - n0 == 1, "в тревожном разговоре повторы не трогаются")

    # блок «не повторяй» появляется, когда она уже повторялась
    for k, t in enumerate(["вчера смотрела сериал про маяк", "опять смотрела сериал про маяк, две серии"]):
        store.run("INSERT INTO messages(conv_id, platform, chat_ext, role, content, ts) VALUES(?,?,?,?,?,?)",
                  cid, "telegram", "111", "assistant", t, mind.now() - 60 + k)
    prompt = mind.system_prompt(conv, mind.recent(cid), None, "")
    check("смотрела сериал про маяк" in prompt and "уже повторялась" in prompt, "в промпте — что она уже повторяла")

    # ---------- откровение в разговоре ----------
    store.run("UPDATE relations SET bond=12 WHERE instance_id=? AND user_id=?", iid, conv["user_id"])
    clock.advance(25 * 3600)
    await mind.on_incoming(msg("telegram", "111", "111", "слушай, а почему ты в начале так нервничала?"))
    prompt = mind.system_prompt(conv, mind.recent(cid), None, "")
    check("Можешь рассказать (метка inzhener)" in prompt, "созревшее откровение предложено в живом разговоре")
    check("Можешь рассказать (метка" not in mind.system_prompt(conv, mind.recent(cid), "повод", ""),
          "в сообщении по своему поводу — не предлагается")
    llm.queue = [say("если честно, я думала, что ты из инженеров. и проверяешь меня",
                     actions=[{"type": "story", "id": "inzhener"}])]
    await settle(mind, clock)
    told = (store.get_state("instances", iid).get("story_told") or {}).get(str(conv["user_id"]), [])
    check("inzhener" in told, "рассказанное в разговоре отмечено как рассказанное")
    check(store.val("SELECT COUNT(*) FROM events WHERE instance_id=? AND kind='story'", iid) == 1, "и записано в журнал")
    prompt = mind.system_prompt(conv, mind.recent(cid), None, "")
    check("Можешь рассказать (метка" not in prompt and "думала, что он инженер" in prompt,
          "дальше — в «что ты уже рассказала», а не в «можешь рассказать»")

    # чужая метка или незрелое откровение не засчитываются
    store.run("UPDATE relations SET bond=90 WHERE instance_id=? AND user_id=?", iid, conv["user_id"])
    llm.queue = [say("ну вот", actions=[{"type": "story", "id": "rovno"}])]
    clock.advance(60)
    await mind.on_incoming(msg("telegram", "111", "111", "понятно"))
    await settle(mind, clock)
    told = (store.get_state("instances", iid).get("story_told") or {}).get(str(conv["user_id"]), [])
    check("rovno" not in told, "откровение раньше паузы между откровениями не засчитывается")

    print(f"\n{sum(ok)}/{len(ok)} проверок пройдено")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
