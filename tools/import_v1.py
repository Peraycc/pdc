"""Перенос памяти персонажа из v1 (data/<персонаж>.db) в базу v2.

    python tools/import_v1.py путь/к/pur01.db --owner-tg 123456789

Что переносится: переписка (личка и группы Telegram), сводки, настроение, факты, портреты людей,
дневник и заметки, отношение и имя от тебя, рассказанные откровения, шахматные портреты (про запас).
Повторный запуск ничего не дублирует: импорт помечается в базе.
"""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pur import config  # noqa: E402
from pur.clock import Clock  # noqa: E402
from pur.identity import Identity  # noqa: E402
from pur.memory import russian  # noqa: E402
from pur.store import Store  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("v1_db", help="файл памяти v1, например data/pur01.db")
    ap.add_argument("--owner-tg", default=config.OWNER_TG, help="твой Telegram id (по умолчанию из .env)")
    ap.add_argument("--db", default=str(config.DB_PATH), help="база v2 (по умолчанию data/<мир>.db)")
    ap.add_argument("--force", action="store_true", help="импортировать, даже если уже был импорт")
    a = ap.parse_args(argv)
    src = sqlite3.connect(a.v1_db)
    src.row_factory = sqlite3.Row
    if not a.owner_tg:  # единственная личка в v1 — это ты
        dms = [r[0] for r in src.execute("SELECT DISTINCT chat_id FROM messages WHERE chat_id>0")]
        if len(dms) != 1:
            sys.exit("Нужен твой Telegram id: --owner-tg или OWNER_TG в .env")
        a.owner_tg = str(dms[0])
        print(f"  владелец по единственной личке: {a.owner_tg}")
    store, clock = Store(a.db), Clock(config.TZ)
    key = f"import_v1:{Path(a.v1_db).name}"
    if store.val("SELECT 1 FROM legacy WHERE key=?", key) and not a.force:
        sys.exit(f"Уже импортировано ({key}). Повторить: --force (будут дубли).")
    ident = Identity(store, clock)
    tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    # владелец
    owner = store.val("SELECT user_id FROM accounts WHERE platform='telegram' AND ext_id=?", str(a.owner_tg))
    if not owner:
        owner = store.run("INSERT INTO users(name, is_owner, created) VALUES(?,?,?)", "", 1, clock.time())
        store.run("INSERT INTO accounts(platform, ext_id, user_id, display) VALUES(?,?,?,?)",
                  "telegram", str(a.owner_tg), owner, "")
    store.run("UPDATE users SET is_owner=1 WHERE id=?", owner)
    inst = ident.instance_for(owner)

    names = {}
    if "people" in tables:
        for p in src.execute("SELECT user_id, name FROM people"):
            if p["name"]:
                names[str(p["user_id"])] = p["name"]

    def user_of(tg_id):
        if tg_id is None:
            return None
        tg_id = str(tg_id)
        uid = store.val("SELECT user_id FROM accounts WHERE platform='telegram' AND ext_id=?", tg_id)
        if uid:
            return uid
        uid = store.run("INSERT INTO users(name, is_owner, created) VALUES(?,?,?)", names.get(tg_id, ""), 0, clock.time())
        store.run("INSERT INTO accounts(platform, ext_id, user_id, display) VALUES(?,?,?,?)",
                  "telegram", tg_id, uid, names.get(tg_id, ""))
        return uid

    if names.get(str(a.owner_tg)):
        store.run("UPDATE users SET name=? WHERE id=? AND (name IS NULL OR name='')", names[str(a.owner_tg)], owner)

    states = {r["chat_id"]: json.loads(r["data"] or "{}") for r in src.execute("SELECT chat_id, data FROM state")}
    chat_ids = sorted({r[0] for r in src.execute("SELECT DISTINCT chat_id FROM messages")} | set(states))
    stats = {"messages": 0, "facts": 0, "diary": 0, "people": 0}
    instance_state = store.get_state("instances", inst)

    for chat_id in chat_ids:
        st = states.get(chat_id, {})
        is_group = chat_id < 0 or st.get("is_group")
        if is_group:
            title = st.get("title") or "группа"
            chat = ident.chat("telegram", chat_id, "group", title, owner)
            if st.get("group_ok"):
                ident.set_enabled("telegram", chat_id, True)
            dm_user = None
        else:
            dm_user = user_of(chat_id)
            if dm_user != owner:
                print(f"  личка {chat_id} — не владелец, переношу в его собственную копию жизни")
            chat = ident.chat("telegram", chat_id, "dm", names.get(str(chat_id), ""), dm_user)
        cid = chat["conv_id"]
        conv = ident.conv(cid)
        ciid = conv["instance_id"]

        last = 0
        for m in src.execute("SELECT * FROM messages WHERE chat_id=? ORDER BY id", (chat_id,)):
            m = dict(m)
            uid = user_of(m.get("user_id")) if m.get("user_id") else (dm_user if m["role"] == "user" else None)
            last = store.run(
                "INSERT INTO messages(conv_id, platform, chat_ext, ext_id, role, user_id, author, content, ts) "
                "VALUES(?,?,?,?,?,?,?,?,?)", cid, "telegram", str(chat_id),
                str(m["tg_id"]) if m.get("tg_id") else None, m["role"], uid if m["role"] == "user" else None,
                "", m["content"], m["ts"])
            stats["messages"] += 1
        conv_state = store.get_state("convs", cid)
        conv_state.update({"answered_id": last, "since_reflect": 0,
                           "last_user_ts": st.get("last_user_ts", 0), "last_bot_ts": st.get("last_bot_ts", 0)})
        if st.get("summary"):
            conv_state["summary"] = st["summary"]
        if st.get("show_thoughts"):
            conv_state["show_thoughts"] = 1
        if is_group and st.get("bond") is not None:
            conv_state["bond"] = float(st["bond"])
        store.set_state("convs", cid, conv_state)

        if st.get("mood") and dm_user == owner:
            instance_state["mood"] = st["mood"]
        if dm_user is not None:
            bond = st.get("bond")
            store.run("INSERT OR IGNORE INTO relations(instance_id, user_id, bond) VALUES(?,?,?)",
                      ciid, dm_user, float(bond) if bond is not None else 5.0)
            if bond is not None:
                store.run("UPDATE relations SET bond=? WHERE instance_id=? AND user_id=?", float(bond), ciid, dm_user)
                store.run("INSERT INTO bond_log(instance_id, user_id, delta, reason, ts) VALUES(?,?,?,?,?)",
                          ciid, dm_user, 0, f"импорт из v1: {float(bond):.1f}", clock.time())
            if st.get("nickname"):
                store.run("UPDATE relations SET nickname=? WHERE instance_id=? AND user_id=?",
                          st["nickname"], ciid, dm_user)
            if st.get("story_told"):
                ist = store.get_state("instances", ciid) if ciid != inst else instance_state
                told = ist.setdefault("story_told", {})
                told[str(dm_user)] = sorted(set(told.get(str(dm_user), [])) | set(st["story_told"]))
                if ciid != inst:
                    store.set_state("instances", ciid, ist)

        for f in src.execute("SELECT fact, ts FROM facts WHERE chat_id=? ORDER BY id", (chat_id,)):
            store.run("INSERT INTO facts(instance_id, about, text, source, ts) VALUES(?,?,?,?,?)",
                      ciid, dm_user, f["fact"], f"conv:{cid}" if is_group else "import_v1", f["ts"])
            stats["facts"] += 1
        if "diary" in tables:
            for d in src.execute("SELECT kind, day, text, ts FROM diary WHERE chat_id=? ORDER BY id", (chat_id,)):
                if d["kind"] == "day" and not (russian(d["text"]) and d["text"].rstrip()[-1:] in ".!?…)»"):
                    print(f"  пропускаю обрезанную запись дневника за {d['day']}: «{d['text'][:50]}»")
                    stats["skipped"] = stats.get("skipped", 0) + 1
                    continue
                store.run("INSERT INTO diary(instance_id, conv_id, kind, day, text, ts) VALUES(?,?,?,?,?,?)",
                          ciid, cid if d["kind"] == "note" else None, d["kind"], d["day"], d["text"], d["ts"])
                stats["diary"] += 1
        print(f"  {'группа' if is_group else 'личка'} {chat_id} «{conv['title'] or ''}» → разговор #{cid}")

    if "people" in tables:
        for p in src.execute("SELECT user_id, scope, text, ts FROM people"):
            uid = user_of(p["user_id"])
            store.run("INSERT OR REPLACE INTO people(instance_id, user_id, scope, text, ts) VALUES(?,?,?,?,?)",
                      inst, uid, p["scope"], p["text"], p["ts"])
            stats["people"] += 1
    store.set_state("instances", inst, instance_state)
    if "chess_players" in tables:
        rows = [dict(r) for r in src.execute("SELECT * FROM chess_players")]
        store.run("INSERT OR REPLACE INTO legacy(key, data) VALUES(?,?)", "v1_chess_players",
                  json.dumps(rows, ensure_ascii=False))
    store.run("INSERT OR REPLACE INTO legacy(key, data) VALUES(?,?)", key,
              json.dumps({"ts": clock.time(), **stats}, ensure_ascii=False))
    rel = store.one("SELECT bond, nickname FROM relations WHERE instance_id=? AND user_id=?", inst, owner) or {}
    print(f"Готово: сообщений {stats['messages']}, фактов {stats['facts']}, записей дневника {stats['diary']}, "
          f"портретов {stats['people']}. Отношение к тебе: {rel.get('bond', 0):.1f}, имя: {rel.get('nickname') or '—'}, "
          f"рассказано: {', '.join(instance_state.get('story_told', {}).get(str(owner), [])) or '—'}")


if __name__ == "__main__":
    main()
