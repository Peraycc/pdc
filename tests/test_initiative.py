"""Инициатива (M4): когда она пишет первой, а когда — нет. Без сети, поддельная модель.

    python tests/test_initiative.py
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
from pur.clock import FakeClock  # noqa: E402
from pur.store import Store  # noqa: E402
from test_core import FakeLLM, FakePlatform, NoSearch, msg, settle  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")


def at(d, h, m=0):
    return datetime(2026, 11, d, h, m, tzinfo=TZ).timestamp()


async def main():
    ok = []

    def check(c, w):
        ok.append(bool(c))
        print(("✓ " if c else "✗ ") + w)

    clock = FakeClock(at(8, 10))
    store = Store(":memory:")
    tg = FakePlatform("telegram")
    llm = FakeLLM()
    mind, life = build({"telegram": tg}, clock=clock, store=store, llm=llm, search=NoSearch(), rng=random.Random(3))
    real = mind.sim.availability

    def free(iid, now):  # она не занята (кроме сна); занятость проверена в test_life
        a, r, m = real(iid, now)
        return (a, r, m) if m == "asleep" else (now, "", "free")
    mind.sim.availability = free
    ini = mind.initiative
    ini.rng = random.Random(1)

    # знакомство: он пишет, она отвечает
    await mind.on_incoming(msg("telegram", "111", "111", "привет, я тут"))
    await settle(mind, clock)
    iid = store.val("SELECT id FROM instances")
    cid = store.val("SELECT id FROM convs WHERE kind='dm'")
    conv = mind.ident.conv(cid)
    mind.sim.step(iid)

    def chats():
        return [c for c in llm.calls if c[0] == "chat"]

    def event(text, sig, ts=None, low=False):
        return store.run("INSERT INTO events(instance_id, ts, kind, text, data, significance, source, told) "
                         "VALUES(?,?,?,?,?,?,?,0)", iid, ts or clock.time() - 300, "test", text,
                         json.dumps({"tell": "low"} if low else {}), sig, "sim")

    # 1. идёт разговор — не встревает
    e1 = event("вживую видела лося на опушке", 4)
    await ini.tick()
    check(not mind.conv_state(cid).get("init_plan"), "пока идёт разговор — первой не пишет")

    # 2. через час тишины — собирается написать про лося и пишет
    clock.advance(3600)
    await ini.tick()
    plan = mind.conv_state(cid).get("init_plan")
    check(plan and plan["kind"] == "event" and e1 in plan["ids"], f"собирается написать про лося ({plan and plan['kind']})")
    n = len(chats())
    llm.queue.append({"decision": "reply", "messages": [{"text": "я сегодня лося видела. живого"}]})
    clock.t = plan["at"] + 5
    await ini.tick()
    await settle(mind, clock, 0)
    sp = chats()[-1][1][0]["content"] if len(chats()) > n else ""
    check(len(chats()) == n + 1 and "лося" in sp and "написать ему первой" in sp, "написала первой — про лося")
    check(store.val("SELECT told FROM events WHERE id=?", e1) == 1, "лось отмечен как рассказанный")
    check(mind.conv_state(cid).get("init_waiting"), "ждёт его ответа")

    # 3. он молчит — второй раз не пишет, даже с новым поводом
    clock.advance(4 * 3600)
    event("на ловушке у ручья лиса с лисятами", 3)
    await ini.tick()
    check(not mind.conv_state(cid).get("init_plan"), f"через 4 ч — не пишет ({ini.gate(iid, conv, clock.time())})")
    clock.advance(2.5 * 3600)
    mind.sim.step(iid)
    event("на ловушке у ручья кабан развернул камеру", 3)
    await ini.tick()
    check(not mind.conv_state(cid).get("init_plan") and "не ответил" in (ini.gate(iid, conv, clock.time(), {"sig": 3}) or ""),
          "он не ответил на прошлое — второй раз не пишет")
    check(ini.gate(iid, conv, clock.time() + 7 * 3600, {"sig": 4}) in (None, "у него тихие часы", "спит"),
          "…кроме очень значимого через полсуток")

    # 4. он ответил — ожидание снято; ночью — не пишет
    llm.queue.append({"decision": "reply", "messages": [{"text": "ага"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "ого, лось!"))
    await settle(mind, clock)
    check(not mind.conv_state(cid).get("init_waiting"), "его ответ снимает ожидание")
    clock.t = at(9, 3)
    mind.sim.step(iid)
    event("перегорел паяльник", 3)
    await ini.tick()
    check(not mind.conv_state(cid).get("init_plan"), f"ночью не пишет ({ini.gate(iid, conv, clock.time())})")

    # 5. то, что было у неё перед глазами в разговоре, — уже не новость
    clock.t = at(9, 14)
    mind.sim.step(iid)
    store.run("UPDATE events SET told=1 WHERE told=0")
    e3 = event("посылка с деталями на крыльце", 3)
    llm.queue.append({"decision": "reply", "messages": [{"text": "о, а мне посылка пришла"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "ну что у тебя?"))
    await settle(mind, clock)
    check(store.val("SELECT told FROM events WHERE id=?", e3) == 2, "событие из разговора — больше не повод писать первой")
    clock.advance(2 * 3600)
    cands = ini.candidates(iid, conv, clock.time())
    check(not any(c["kind"] == "event" for c in cands), "…и в поводах его нет")

    # 6. неохотные события (столкнулась с 03) — не повод писать самой
    event("столкнулась с 03 в коридоре", 3, low=True)
    check(not any(c["kind"] == "event" for c in ini.candidates(iid, conv, clock.time())), "о неприятном сама не пишет")

    # 7. откровение созрело: отношение 23 → «почему её выключили»
    store.run("UPDATE relations SET bond=23 WHERE instance_id=? AND user_id=?", iid, conv["user_id"])
    store.patch_state("instances", iid, story_told={str(conv["user_id"]): ["inzhener"]}, beat_ts=0)
    clock.t = at(9, 19, 30)
    mind.sim.step(iid)
    mind.patch_conv(cid, init_ts=0, init_count=0)
    cands = ini.candidates(iid, conv, clock.time())
    beat = next((c for c in cands if c["kind"] == "beat"), None)
    check(beat and beat["beat"] == "vyklyuchenie", f"созрело откровение: {beat and beat['beat']}")
    # 7а. написала первой, но о другом (без действия story) — откровение не засчитано (баг 7 ноября)
    llm.queue.append({"decision": "reply", "messages": [{"text": "на ловушке у ручья опять кабан"}]})
    await ini.fire(iid, conv, dict(beat, at=clock.time()), clock.time())
    await settle(mind, clock, 0)
    told = store.get_state("instances", iid)["story_told"][str(conv["user_id"])]
    check("vyklyuchenie" not in told and store.val("SELECT COUNT(*) FROM events WHERE kind='story'") == 0,
          "написала о другом — откровение не засчитано, повод остаётся")
    check(ini.ripe_beat(iid, conv, clock.time()) is not None, "…и всё ещё созревшее")
    sp = chats()[-1][1][0]["content"]
    check("действие story с этой меткой" in sp and "vyklyuchenie" in sp, "в поводе — метка и просьба добавить story")
    check(not any(c["kind"] == "beat" for c in ini.candidates(iid, conv, clock.time() + 3600)),
          "не рассказала — как повод снова не раньше чем через 12 ч")
    # 7б. пока думала, он написал сам — это ответ ему, а не инициатива
    def calm():  # разговор затих два часа назад, она давно не писала сама
        mind.patch_conv(cid, init_ts=0, init_count=0, init_waiting=False,
                        last_bot_ts=clock.time() - 7200, last_user_ts=clock.time() - 7200)
        store.patch_state("instances", iid, beat_ts=0, beat_try={})
    calm()
    n_before = store.val("SELECT COUNT(*) FROM messages WHERE conv_id=? AND role='assistant'", cid)
    # его сообщение пришло уже после проверки «можно ли писать», но до того, как она открыла переписку
    real_gate = ini.gate
    ini.gate = lambda *a, **k: None
    uid_msg = mind.add_message(cid, "user", "го партию?", "telegram", "111", "9001", conv["user_id"], "Алекс")
    llm.queue.append({"decision": "reply", "messages": [{"text": "го, щас кину вызов"}]})
    await ini.fire(iid, conv, dict(beat, at=clock.time()), clock.time())
    await settle(mind, clock, 0)
    ini.gate = real_gate
    st = mind.conv_state(cid)
    check(st.get("answered_id", 0) >= uid_msg and not st.get("init_waiting"),
          "его сообщение отмечено отвеченным, инициатива не засчитана")
    check(store.val("SELECT COUNT(*) FROM messages WHERE conv_id=? AND role='assistant'", cid) == n_before + 1,
          "ответила один раз, без дубля")
    told = store.get_state("instances", iid)["story_told"][str(conv["user_id"])]
    check("vyklyuchenie" not in told, "откровение по-прежнему не рассказано")
    # 7в. рассказала — с действием story
    calm()
    llm.queue.append({"decision": "reply", "messages": [{"text": "слушай. хочу рассказать, почему меня выключили"}],
                      "actions": [{"type": "story", "id": "vyklyuchenie"}]})
    await ini.fire(iid, conv, dict(beat, at=clock.time()), clock.time())
    await settle(mind, clock, 0)
    told = store.get_state("instances", iid)["story_told"][str(conv["user_id"])]
    check("vyklyuchenie" in told and store.val("SELECT COUNT(*) FROM events WHERE kind='story'") == 1,
          "откровение рассказано и записано в журнал")
    sp = chats()[-1][1][0]["content"]
    check("модуль эмоций перегрелся" in sp, "в промпте — текст откровения из карточки")
    store.run("UPDATE relations SET bond=40 WHERE instance_id=? AND user_id=?", iid, conv["user_id"])
    check(ini.ripe_beat(iid, conv, clock.time() + 3600) is None, "следующее откровение — не раньше чем через 20 ч")
    check(ini.ripe_beat(iid, conv, clock.time() + 21 * 3600)["id"] == "papka", "через 20 ч — следующее («папка»)")

    # 8. соскучилась: долгая тишина и высокая потребность в общении
    clock.t = at(11, 15)
    mind.sim.step(iid)
    lst = mind.sim.get(iid)
    lst["needs"]["social"] = 0.95
    mind.sim.save(iid, lst)
    mind.patch_conv(cid, init_waiting=False)
    store.run("UPDATE events SET told=1")
    cands = ini.candidates(iid, conv, clock.time())
    check(any(c["kind"] == "miss" for c in cands), "давно не говорили и соскучилась — повод написать")

    # 9. дневной предел и пауза — по этапу отношения
    day = clock.local(clock.time()).strftime("%Y-%m-%d")
    mind.patch_conv(cid, init_day=day, init_count=5, init_ts=0)
    check("сегодня уже" in (ini.gate(iid, conv, clock.time()) or ""), "дневной предел")
    mind.patch_conv(cid, init_count=0, init_ts=clock.time() - 600)
    check("недавно писала" in (ini.gate(iid, conv, clock.time()) or ""), "пауза между инициативами")

    # 10. его тихие часы — по истории: он пишет вечерами, днём (в 13:00) она не пишет
    clock.t = at(12, 13)
    for k in range(45):
        store.run("INSERT INTO messages(conv_id, platform, chat_ext, role, user_id, content, ts) VALUES(?,?,?,?,?,?,?)",
                  cid, "telegram", "111", "user", conv["user_id"], "x", at(1 + k % 10, 20 + k % 3, 10))
    check(ini.quiet(conv, clock.time()) and not ini.quiet(conv, at(12, 21)), "тихие часы — по тому, когда он обычно пишет")

    # 10. его сообщение пришло, пока она спала: у сообщения пометка (7 ноября — «я всё равно не сплю» в 2:14)
    night = None
    for x in reversed(mind.sim.get(iid).get("timeline", [])):
        if x[2] == "sleep":
            night = x[0] + 3600
            break
    check(night and "спала на зарядке" in mind.away_note(iid, night), f"ночное сообщение помечено: {night and mind.away_note(iid, night)}")
    day_t = next((x[0] + 60 for x in reversed(mind.sim.get(iid).get("timeline", []))
                  if x[2] in ("solder", "study_el", "study_ph", "series", "book", "game")), None)
    check(day_t and mind.away_note(iid, day_t) == "", "дневное, когда она была дома, — без пометки")
    sp = mind.system_prompt(conv, mind.recent(cid), None, "")
    check("Замечай, что не сходится" in sp and "корпус, а не тело" in sp, "в правилах — противоречия и корпус вместо тела")

    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
