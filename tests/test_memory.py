"""Память v2 (M3): факты с видом, важностью и заменой, петли, поиск к теме, вспоминание. Без сети.

    python tests/test_memory.py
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
from pur.recall import Recall  # noqa: E402
from pur.store import Store  # noqa: E402
from test_core import FakeLLM, FakePlatform, NoSearch, msg, settle  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")


def at(d, h, m=0):
    return datetime(2026, 11, d, h, m, tzinfo=TZ).timestamp()


class MemLLM(FakeLLM):
    """Умная модель отдаёт заранее заданный разбор разговора."""

    def __init__(self):
        super().__init__()
        self.reflection = None

    async def chat(self, role, messages, **kw):
        if role == "smart" and "ИЗВЕСТНЫЕ ФАКТЫ" in messages[-1]["content"] and self.reflection:
            self.calls.append((role, messages))
            r, self.reflection = self.reflection, None
            return json.dumps(r, ensure_ascii=False)
        return await super().chat(role, messages, **kw)


async def main():
    ok = []

    def check(c, w):
        ok.append(bool(c))
        print(("✓ " if c else "✗ ") + w)

    clock = FakeClock(at(8, 14))
    store = Store(":memory:")
    tg = FakePlatform("telegram")
    llm = MemLLM()
    mind, life = build({"telegram": tg}, clock=clock, store=store, llm=llm, search=NoSearch(), rng=random.Random(2))
    mind.sim.availability = lambda iid, now: (now, "", "free")
    check(store.val("SELECT 1 FROM sqlite_master WHERE name='loops'") and mind.recall.fts,
          "схема памяти v2 и полнотекстовый поиск на месте")

    # старый разговор (будет за пределами окна) и старое событие жизни
    await mind.on_incoming(msg("telegram", "111", "111", "привет"))
    await settle(mind, clock)
    iid = store.val("SELECT id FROM instances")
    cid = store.val("SELECT id FROM convs WHERE kind='dm'")
    uid = store.val("SELECT user_id FROM convs WHERE id=?", cid)
    store.run("INSERT INTO messages(conv_id, platform, chat_ext, role, user_id, content, ts) VALUES(?,?,?,?,?,?,?)",
              cid, "telegram", "111", "user", uid, "я в детстве держал ужа в аквариуме, его звали Бублик", at(1, 20))
    for k in range(50):  # полсотни реплик позже — разговор про ужа уже за пределами окна
        store.run("INSERT INTO messages(conv_id, platform, chat_ext, role, user_id, content, ts) VALUES(?,?,?,?,?,?,?)",
                  cid, "telegram", "111", "user" if k % 2 else "assistant", uid if k % 2 else None,
                  f"обычная болтовня {k}", at(4, 10) + k * 60)
    store.run("INSERT INTO events(instance_id, ts, kind, text, significance, source, told) VALUES(?,?,?,?,?,?,1)",
              iid, at(2, 12), "trap_catch", "ловушка «ручей»: уж греется на камне", 2, "sim")
    old_fact = store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
                         iid, uid, "живёт в Подольске", "fact", 3, at(1, 10))
    for k in range(25):  # много мелких свежих фактов — чтобы важное и «к теме» не тонули
        store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
                  iid, uid, f"мелочь номер {k}", "fact", 1, at(3, 10))
    store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
              iid, uid, "в детстве у него жил уж", "fact", 2, at(1, 21))

    # 1. рефлексия v2: новые факты разных видов, замена устаревшего, петли
    for t in ["я переехал в Химки на прошлой неделе", "кстати, в пятницу у меня экзамен по физике в 10 утра",
              "и ещё — помнишь, ты говорила, что не любишь хорроры?"]:
        llm.queue.append({"decision": "reply", "messages": [{"text": "ага"}]})
        await mind.on_incoming(msg("telegram", "111", "111", t))
        await settle(mind, clock)
        clock.advance(60)
    llm.reflection = {
        "summary": "Он переехал в Химки, в пятницу у него экзамен.", "mood": "радостная", "bond": 2,
        "facts": [
            {"text": "живёт в Химках (переехал в начале ноября)", "kind": "fact", "importance": 3, "replaces": old_fact},
            {"text": "учится, сдаёт физику", "kind": "work", "importance": 4},
            {"text": "сказала ему, что терпеть не может хорроры с резкими звуками", "kind": "self", "importance": 3},
            {"text": "шутка про «уборщицу студии» — их общая", "kind": "shared", "importance": 3},
            {"text": "мелочь номер 3", "kind": "fact"},  # дубль — не должен записаться
        ],
        "loops": [{"text": "экзамен по физике", "when": "2026-11-13 10:00", "ask": "как сдал физику"}],
        "people": {str(uid): "переехал, учится, нервничает перед экзаменами"},
    }
    mind.patch_conv(cid, since_reflect=10)
    await mind.memory.reflect(cid)
    cur = {f["text"]: f for f in store.all("SELECT * FROM facts WHERE replaced_by IS NULL")}
    check("живёт в Химках (переехал в начале ноября)" in cur and "живёт в Подольске" not in cur,
          "устаревший факт заменён новым (Подольск → Химки)")
    check(cur.get("учится, сдаёт физику", {}).get("kind") == "work" and cur["учится, сдаёт физику"]["importance"] == 4,
          "у факта есть вид и важность")
    check(cur.get("сказала ему, что терпеть не может хорроры с резкими звуками", {}).get("about") is None
          and store.val("SELECT COUNT(*) FROM facts WHERE text='мелочь номер 3'") == 1,
          "что она сказала о себе — отдельно; дубли не пишутся")
    loop = store.one("SELECT * FROM loops")
    check(loop and loop["ask"] == "как сдал физику" and abs(loop["due"] - (at(13, 10) + 2 * 3600)) < 60,
          f"петля: «{loop and loop['text']}» — спросить {loop and clock.local(loop['due']).strftime('%d.%m %H:%M')}")

    # 2. память в промпте: важное, к теме, общее, о себе, его дела, вспомнилось
    llm.queue.append({"decision": "reply", "messages": [{"text": "ужа? серьёзно?"}]})
    clock.advance(3 * 3600)
    await mind.on_incoming(msg("telegram", "111", "111", "а у тебя на ловушках ужи бывают? я вот ужей люблю"))
    await settle(mind, clock)
    sp = [c for c in llm.calls if c[0] == "chat"][-1][1][0]["content"]
    check("учится, сдаёт физику (важно)" in sp, "важное — всегда в памяти")
    check("в детстве у него жил уж" in sp, "старый факт к теме (уж) — вспомнила среди 25 свежих мелочей")
    check("Ваше общее" in sp and "уборщицу" in sp, "блок «ваше общее»")
    check("не противоречь" in sp and "хорроры с резкими" in sp, "что она о себе говорила — держится этого")
    check("Его дела" in sp and "экзамен по физике" in sp and "спросить потом" in sp, "его дела, о которых помнит")
    check("Бублик" in sp, "вспомнила старый разговор к теме (уж Бублик)")
    check("уж греется на камне" in sp, "вспомнила старое событие своей жизни к теме")
    check("живёт в Подольске" not in sp, "устаревшее в промпт не попадает")

    # 3. пора спросить, как прошло: петля → инициатива
    clock.t = at(13, 13)
    mind.sim.step(iid)
    mind.patch_conv(cid, init_ts=0, init_count=0, init_waiting=False)
    store.run("UPDATE events SET told=1")
    lst = mind.sim.get(iid)
    lst["needs"]["social"] = 0.1
    mind.sim.save(iid, lst)
    conv = mind.ident.conv(cid)
    cands = mind.initiative.candidates(iid, conv, clock.time())
    lc = next((c for c in cands if c["kind"] == "loop"), None)
    check(lc and "как сдал физику" in lc["reason"], "после экзамена — повод спросить, как прошло")
    llm.queue.append({"decision": "reply", "messages": [{"text": "ну что, физика?"}]})
    await mind.initiative.fire(iid, conv, dict(lc, at=clock.time()), clock.time())
    await settle(mind, clock, 0)
    sp = [c for c in llm.calls if c[0] == "chat"][-1][1][0]["content"]
    check("ты помнишь про его дела" in sp and store.val("SELECT status FROM loops") == "asked",
          "спросила сама, петля отмечена «спросила»")

    # 4. он рассказал — петля закрыта рефлексией
    llm.queue.append({"decision": "reply", "messages": [{"text": "уиии"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "сдал на пять!"))
    await settle(mind, clock)
    llm.reflection = {"summary": "Сдал физику на пять.", "facts": [], "loops_closed": [loop["id"]]}
    mind.patch_conv(cid, since_reflect=10)
    await mind.memory.reflect(cid)
    check(store.val("SELECT status FROM loops") == "closed", "он рассказал — петля закрыта")

    # 5. разбор дат петель
    p = mind.memory.parse_when
    now = at(8, 12)
    check(p("2026-11-09", now) == at(9, 19) and p("2026-11-09 08:30", now) == at(9, 10, 30) and p("завтра", now) is None,
          "даты петель: только дата — вечером; со временем — через 2 ч; непонятное — пропуск")

    # 6. поиск без FTS5 — запасной вариант
    r = Recall(store)
    r.fts = False
    check([f["text"] for f in r.search("facts", "Химках", "t.replaced_by IS NULL")][:1] ==
          ["живёт в Химках (переехал в начале ноября)"], "без FTS5 поиск всё равно находит")

    # 7. группа: факты о конкретном участнике
    mind.ident.chat("telegram", "-5", "group", "TestGroup", uid)
    mind.ident.set_enabled("telegram", "-5", True)  # группа, где она «живёт» — слышит всех
    llm.queue.append({"decision": "reply", "messages": [{"text": "м"}]})
    await mind.on_incoming(msg("telegram", "-5", "222", "пур, я Петя, играю на барабанах", kind="group", name="Петя",
                               title="TestGroup", mentions_bot=True))
    await settle(mind, clock)
    gcid = store.val("SELECT id FROM convs WHERE kind='group'")
    petya = store.val("SELECT user_id FROM accounts WHERE ext_id='222'")
    llm.reflection = {"summary": "Петя барабанщик.", "facts": [{"text": "играет на барабанах", "kind": "like", "about": petya}]}
    mind.patch_conv(gcid, since_reflect=10)
    await mind.memory.reflect(gcid)
    check(store.val("SELECT about FROM facts WHERE text='играет на барабанах'") == petya, "в группе факт привязан к участнику")

    # 8. защита дневника от отказов модели (Claude refusal) и откат на chat
    class RefusalLLM:
        def chain(self, role):
            return [("claude-test" if role == "smart" else "ds-test", type("P", (), {"name": "fake"})())]

        async def chat(self, role, messages, **kw):
            if role == "smart":
                return "Я не могу написать это от первого лица как будто я сама Пур 01. Я Claude, сделан компанией Anthropic."
            return "Весь вечер паяла датчик и слушала дождь за окном. На душе спокойно."

    orig_llm = mind.memory.llm
    mind.memory.llm = RefusalLLM()
    store.run("INSERT INTO events(instance_id, ts, kind, text, significance, source, told) VALUES(?,?,?,?,?,?,0)",
              iid, clock.time() - 3600, "sim", "проверяла датчик", 2, "sim")
    before_d = store.val("SELECT COUNT(*) FROM diary WHERE kind='day'")
    wrote_ok = await mind.memory.write_diary(iid, clock.time() - 86400)
    after_d = store.val("SELECT COUNT(*) FROM diary WHERE kind='day'")
    last_d = store.val("SELECT text FROM diary WHERE kind='day' ORDER BY id DESC LIMIT 1") or ""
    check(wrote_ok and after_d == before_d + 1 and "Claude" not in last_d and "паяла" in last_d,
          "дневник отверг отказ smart и сохранил запись через chat")
    mind.memory.llm = orig_llm

    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
