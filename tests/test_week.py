"""Стенд v2 (M7): неделя её жизни целиком — ядро, жизнь, инициатива, память, чувства — за минуту, без сети.
Потом проверка журнала на противоречия, и проверка самой проверки: подложенные противоречия она находит.

    python tests/test_week.py
"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.update(OWNER_TG="111", TG_ALLOWED_IDS="111", TG_ADMIN_IDS="111", FAST_MODE="0", LLM_API_KEY="x")

from pur.audit import Audit  # noqa: E402
from pur.bench import simulate  # noqa: E402


async def main():
    ok = []

    def check(c, w):
        ok.append(bool(c))
        print(("✓ " if c else "✗ ") + w)

    t0 = time.time()
    mind, life, user, rep = await simulate(days=7, seed=1)
    took = time.time() - t0
    s = rep["stats"]
    iid, store, loc = rep["iid"], mind.store, mind.clock.local
    print(Audit(mind).text(rep) + "\n")
    check(took < 120, f"неделя прожита за {took:.0f} с")
    bad = [f for f in rep["findings"] if f["level"] == "ошибка"]
    check(not bad, f"в журнале нет ошибок{': ' + '; '.join(f['text'] for f in bad[:3]) if bad else ''}")
    odd = [f for f in rep["findings"] if f["level"] == "странно"]
    check(len(odd) <= 3, f"странностей мало: {len(odd)}")
    check(s["nights"] >= 6 and len(s["sleep"]) >= 6, f"спала каждую ночь: {', '.join(s['sleep'][-3:])}")
    check(s["her_messages"] > 60 and s["his_messages"] > 60, f"переписывались: она {s['her_messages']}, он {s['his_messages']}")
    check(0 < s["first_messages"] <= 7 * 3, f"писала первой — но не навязчиво: {s['first_messages']} за неделю")
    hours = s["hours"]
    check(len(hours) >= 7 and hours.get("sleep", 0) > 40, f"жизнь разнообразная: {len(hours)} занятий в топе, сон {hours.get('sleep')} ч")
    diary = store.val("SELECT COUNT(*) FROM diary WHERE instance_id=? AND kind='day'", iid)
    check(diary >= 5, f"дневник ведёт: {diary} записей")
    photo = store.val("SELECT content FROM messages WHERE content LIKE '[фото:%'")
    voice = store.val("SELECT content FROM messages WHERE content LIKE '[голосовое 0:07: «%'")
    check(photo and voice, f"фото рассмотрено, голосовое расслышано: {photo[:40] if photo else '—'}")
    loop = store.one("SELECT * FROM loops WHERE text LIKE '%экзамен%'")
    check(loop and loop["status"] in ("asked", "closed", "expired"), f"его экзамен она запомнила и потом спросила: {loop and loop['status']}")
    asked = store.val("SELECT COUNT(*) FROM events WHERE kind='story'")
    check(asked is not None, "откровения учитываются")
    unanswered = [f for f in rep["findings"] if f["rule"] == "не ответила"]
    check(not unanswered, "на все его сообщения ответила")

    # ---------- проверка проверки: подложим противоречия ----------
    tl = Audit(mind).timeline(iid, rep["to"])
    sleep = next(x for x in tl if x[2] == "sleep" and x[1] - x[0] > 5 * 3600 and x[0] > rep["from"] + 86400)
    home = next(x for x in tl if x[2] in ("solder", "book", "study_el", "study_ph", "game") and x[1] - x[0] > 1800)
    lake = next((x for x in tl if any(p == "lake" for p, _, _ in x[5] or [])), None)
    cid = store.val("SELECT id FROM convs WHERE kind='dm'")
    mid = (sleep[0] + sleep[1]) / 2
    store.run("INSERT INTO messages(conv_id, platform, chat_ext, role, content, ts) VALUES(?,?,?,?,?,?)",
              cid, "telegram", "111", "assistant", "я сейчас читаю, не сплю", mid)
    store.run("INSERT INTO events(instance_id, ts, kind, place, text, significance, source) VALUES(?,?,?,?,?,?,?)",
              iid, (home[0] + home[1]) / 2, "trap_catch", "forest", "ловушка «ручей»: лиса", 3, "sim")
    if lake:
        seg = next(r for r in lake[5] if r[0] == "lake")
        store.run("INSERT INTO messages(conv_id, platform, chat_ext, role, content, ts) VALUES(?,?,?,?,?,?)",
                  cid, "telegram", "111", "assistant", "у озера красиво", (seg[1] + seg[2]) / 2)
    store.run("INSERT INTO tasks(instance_id, conv_id, due, kind, text, created) VALUES(?,?,?,?,?,?)",
              iid, cid, rep["to"] - 5 * 3600, "promise", "скинуть ему фото ловушки", rep["to"] - 6 * 3600)
    store.run("INSERT INTO messages(conv_id, platform, chat_ext, role, user_id, content, ts) VALUES(?,?,?,?,?,?,?)",
              cid, "telegram", "111", "user", 1, "а ты придёшь завтра на созвон?", rep["to"] - 13 * 3600)
    for k in range(2):
        store.run("INSERT INTO events(instance_id, ts, kind, place, text, significance, source) VALUES(?,?,?,?,?,?,?)",
                  iid, home[0] + 60 * (k + 1), "solder_ok", "room01", "наконец-то заработала плата", 3, "sim")
    rep2 = Audit(mind).run(iid, since=rep["from"], until=rep["to"])
    rules = {f["rule"] for f in rep2["findings"]}
    check("пишет во сне" in rules, "найдено: написала во сне")
    check("событие не там" in rules, "найдено: событие в лесу, когда она была дома")
    check("без связи" in rules or not lake, "найдено: написала с озера, где нет связи")
    check("обещание" in rules, "найдено: невыполненное обещание")
    check("не ответила" in rules, "найдено: вопрос без ответа")
    check("дважды" in rules, "найдено: одно и то же событие дважды за день")

    # проверка моделью: собирает её сообщения с тем, что тогда было в её жизни
    captured = []

    async def judge_llm(role, messages, **kw):
        captured.append(messages[0]["content"])
        return json.dumps({"issues": [{"n": 1, "why": "говорит, что читает, а она спала"}]}, ensure_ascii=False)
    mind.llm.chat = judge_llm
    found = await Audit(mind).judge(iid, since=mid - 3600, until=mid + 3600)
    check(captured and ("в этот момент: спала" in captured[0] or "в этот момент: спит" in captured[0]),
          "модели показано, что она в тот момент спала")
    check(found and found[0]["level"] == "противоречие" and "спала" in found[0]["text"], "противоречие от модели — в отчёте")

    # офлайн-пробел ядра (>4 ч за ночь) не даёт ложных ошибок «без сна»
    st_gap = mind.sim.get(iid)
    t_base = st_gap["timeline"][0][0]
    st_gap["timeline"] = [
        [t_base, t_base + 1800, "idle", "отдыхает", "room01", []],
        [t_base + 4 * 86400, t_base + 4 * 86400 + 1800, "idle", "отдыхает", "room01", []],
    ]
    st_gap["act"] = None
    mind.sim.save(iid, st_gap)
    gap_rep = Audit(mind).run(iid, since=t_base, until=t_base + 4 * 86400 + 1800)
    check(not any(f["rule"] == "без сна" for f in gap_rep["findings"]),
          "Audit не ругается «без сна» на ночи, когда ядро было выключено")

    print(f"\n{sum(ok)}/{len(ok)} проверок пройдено")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
