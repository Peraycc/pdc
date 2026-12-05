"""Шахматы (M6): партия на Lichess как её занятие. Lichess поддельный, Stockfish — настоящий (если найден).

    python tests/test_chess.py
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

from pur import chess as pchess  # noqa: E402
from pur.app import build  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.store import Store  # noqa: E402
from test_core import FakeLLM, FakePlatform, NoSearch, msg, settle  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")


class Resp:
    status_code, text = 200, "ok"


class FakeLichess:
    """Поддельный Lichess: принимает её ходы, отвечает случайными ходами соперника, сдаётся на N-м ходу."""

    def __init__(self, resign_after=6):
        import chess
        self.chess = chess
        self.events = asyncio.Queue()
        self.games = {}
        self.posts, self.illegal = [], 0
        self.users = {"peraycc": {"id": "peraycc", "username": "Peraycc", "perfs": {}},
                      "newguy": {"id": "newguy", "username": "NewGuy", "perfs": {"blitz": {"rating": 1700, "games": 40}}}}
        self.resign_after = resign_after
        self.accept = asyncio.Event()
        self.finished = asyncio.Event()
        self.on_move = None
        self.rng = random.Random(1)
        self.chat_at_move = None

    async def get(self, path, **kw):
        if path == "/api/account":
            return {"id": "pur01bot", "username": "Pur01Bot", "title": "BOT"}
        if path.startswith("/api/user/"):
            u = self.users.get(path.rsplit("/", 1)[1].lower())
            if not u:
                raise RuntimeError("404")
            return u
        if path.startswith("/game/export/"):
            return {"opening": {"name": "Sicilian Defense"}}
        return {}

    async def post(self, path, data=None):
        self.posts.append((path, data))
        parts = path.strip("/").split("/")
        if parts[:3] == ["api", "bot", "game"] and parts[4] == "move":
            gid, uci = parts[3], parts[5]
            g = self.games[gid]
            mv = self.chess.Move.from_uci(uci)
            if mv not in g["board"].legal_moves:
                self.illegal += 1
                return Resp()
            g["board"].push(mv)
            g["her_moves"] += 1
            if self.on_move:
                self.on_move(g)
            if g["her_moves"] == 2 and self.chat_at_move:  # он пишет в чат партии
                await g["q"].put({"type": "chatLine", "username": "Peraycc", "text": self.chat_at_move, "room": "player"})
            if g["her_moves"] >= self.resign_after:
                await g["q"].put(self.state(g, status="resign", winner=g["her"]))
            else:
                legal = list(g["board"].legal_moves)
                g["board"].push(self.rng.choice(legal))
                await g["q"].put(self.state(g))
        return Resp()

    def state(self, g, status="started", winner=None):
        s = {"type": "gameState", "moves": " ".join(m.uci() for m in g["board"].move_stack), "status": status,
             "wtime": 30000, "btime": 30000, "winc": 0, "binc": 0}
        if winner:
            s["winner"] = winner
        return s

    async def start_game(self, gid, her="white", opp="peraycc"):
        board = self.chess.Board()
        g = {"board": board, "q": asyncio.Queue(), "her": her, "her_moves": 0, "opp": opp}
        self.games[gid] = g
        if her == "black":
            board.push(self.chess.Move.from_uci("e2e4"))
        await self.events.put({"type": "gameStart", "game": {"gameId": gid}})

    async def stream(self, path, method="GET", data=None):
        if path == "/api/stream/event":
            while True:
                yield await self.events.get()
        elif path.startswith("/api/challenge/"):
            yield {"challenge": {"id": "CH1", "url": "https://lichess.org/CH1"}}
            await self.accept.wait()
            yield {"done": "accepted"}
        elif path.startswith("/api/bot/game/stream/"):
            gid = path.rsplit("/", 1)[1]
            g = self.games[gid]
            me = {"id": "pur01bot", "name": "Pur01Bot"}
            opp = {"id": g["opp"], "name": self.users.get(g["opp"], {}).get("username", g["opp"])}
            yield {"type": "gameFull", "white": me if g["her"] == "white" else opp,
                   "black": opp if g["her"] == "white" else me, "clock": {"initial": 300000}, "initialFen": "startpos",
                   "state": self.state(g)}
            while True:
                s = await g["q"].get()
                if s.get("type") == "chatLine":
                    yield s
                    continue
                if s["status"] != "started":
                    self.finished.set()
                yield s
                if s["status"] != "started":
                    return


async def until(cond, timeout=90):
    for _ in range(int(timeout * 20)):
        if cond():
            return True
        await asyncio.sleep(0.05)
    return cond()


async def main():
    ok = []

    def check(c, w):
        ok.append(bool(c))
        print(("✓ " if c else "✗ ") + w)

    if pchess.chess is None:
        print("· python-chess не установлен — шахматы пропущены (pip install chess)")
        return True
    sf = pchess.stockfish_path()
    if not sf:
        print("· Stockfish не найден — шахматы пропущены")
        return True

    clock = FakeClock(datetime(2026, 11, 8, 19, 0, tzinfo=TZ))
    store = Store(":memory:")
    tg = FakePlatform("telegram")
    llm = FakeLLM()
    mind, life = build({"telegram": tg}, clock=clock, store=store, llm=llm, search=NoSearch(), rng=random.Random(4))
    mind.sim.availability = lambda iid, now: (now, "", "free")
    await mind.on_incoming(msg("telegram", "111", "111", "привет"))
    await settle(mind, clock)
    cid = store.val("SELECT id FROM convs WHERE kind='dm'")
    iid = store.val("SELECT id FROM instances")
    uid = store.val("SELECT user_id FROM convs WHERE id=?", cid)
    conv = mind.ident.conv(cid)
    # что перенёс import_v1 из v1
    store.run("INSERT INTO legacy(key, data) VALUES(?,?)", "v1_chess_players", json.dumps([{
        "lichess_id": "peraycc", "name": "Peraycc", "tg_user": 111, "chat_id": 111,
        "data": json.dumps({"est": 1227, "games": 4, "w": 1, "l": 3, "d": 0, "portrait": "играет позиционно",
                            "openings": {}, "moments": ["3.11: Peraycc зевнул 29-м ходом Kf2"]})}]))

    api = FakeLichess()
    ch = pchess.Chess(mind, api=api, engine_path=sf)
    mind.chess = ch
    check(await ch.start() and ch.ready and ch.my_name == "Pur01Bot", "шахматы запустились: бот-аккаунт и Stockfish")
    rec = ch.players.by_user(uid)
    check(rec and rec["games"] == 4 and rec["conv_id"] == cid, "счёт и портрет из v1 перенесены и привязаны к нему")
    prompt = mind.system_prompt(conv, mind.recent(cid), None, "")
    check('"type": "chess"' in prompt and "его ник — Peraycc" in prompt and "3–1" in prompt,
          "в промпте — как бросить вызов, его ник и счёт")

    # ---------- её вызов ----------
    acts_seen = []
    api.on_move = lambda g: acts_seen.append((mind.sim.get(iid).get("act") or {}).get("id"))
    llm.queue = [{"decision": "reply", "messages": [{"text": "давай! кидаю вызов"}],
                  "actions": [{"type": "chess", "tc": "5+0"}]}]
    clock.advance(60)
    await mind.on_incoming(msg("telegram", "111", "111", "сыграем в шахматы?"))
    await settle(mind, clock)
    check(await until(lambda: any("lichess.org/CH1" in t for _, t, _ in tg.sent)), "ссылка на вызов ушла ему отдельно")
    check(store.val("SELECT COUNT(*) FROM messages WHERE conv_id=? AND content LIKE '%lichess.org/CH1%'", cid) == 1,
          "и записана в переписку")
    api.accept.set()
    bond0 = mind.bond(conv)
    api.chat_at_move = "ну ты и злая сегодня"
    tg_before = len(tg.sent)
    real_react = pchess.REACT_CHANCE.copy()
    pchess.REACT_CHANCE.update({k: 1.0 for k in pchess.REACT_CHANCE})
    await api.start_game("G1", her="white")
    check(await until(api.finished.is_set, 120), "партия сыграна до конца")
    pchess.REACT_CHANCE.update(real_react)
    chat_posts = [d for p, d in api.posts if p.endswith("/chat")]
    check(chat_posts and all(d["room"] == "player" and len(d["text"]) <= 140 for d in chat_posts),
          f"реплики во время партии — в чат партии на Lichess ({len(chat_posts)})")
    in_tg = [t for _, t, _ in tg.sent[tg_before:]]
    check(not in_tg or all("lichess.org" not in t for t in in_tg), "в личку во время партии — без реакций на ходы")
    check(store.val("SELECT COUNT(*) FROM messages WHERE conv_id=? AND content LIKE '[в чате партии%злая%'", cid) == 1,
          "его реплика из чата партии — в переписке, с пометкой")
    check(any(r == "chat" and "написал тебе в чате партии" in m[0]["content"] for r, m in llm.calls),
          "на его реплику в чате партии — ответ там же")
    await until(lambda: not ch.games, 30)
    await until(lambda: store.val("SELECT COUNT(*) FROM events WHERE kind='chess_game'"), 30)
    check(api.illegal == 0 and len([p for p, _ in api.posts if "/move/" in p]) == api.resign_after,
          f"все её ходы легальные ({api.resign_after})")
    check(acts_seen and all(a == "chess" for a in acts_seen), f"во время партии её занятие — шахматы: {set(acts_seen)}")
    rec = ch.players.get("peraycc")
    check(rec["games"] == 5 and rec["l"] == 4 and rec.get("openings", {}).get("Sicilian Defense") == 1,
          "счёт обновлён (она выиграла), дебют запомнен")
    ev = store.one("SELECT * FROM events WHERE kind='chess_game'")
    check(ev and "выиграла сдачей" in ev["text"] and ev["source"] == "game", f"партия — в журнале жизни: {ev and ev['text']}")
    check(mind.bond(conv) > bond0, "сыграли — она к нему потеплела")
    await until(lambda: any("доиграли партию" in (m[0]["content"] if m else "") for r, m in llm.calls if r == "chat"), 20)
    check(any("доиграли партию" in m[0]["content"] for r, m in llm.calls if r == "chat"), "после партии пишет ему сама")
    st = mind.sim.get(iid)
    tl = [x for x in st.get("timeline", []) if x[2] == "chess"]
    check((st.get("act") or {}).get("id") != "chess" and tl and "выиграла" in tl[-1][3],
          f"после партии — обычная жизнь, в дне: «{tl and tl[-1][3]}»")
    check(any(r == "smart" and "шахматная память" in m[0]["content"] for r, m in llm.calls), "портрет игрока обновлён")

    # ---------- выдуманная ссылка (7 ноября: модель написала lichess.org/game/Kp7mTn2Q, а это 404) ----------
    fake = "конечно, давай\n\nhttps://lichess.org/game/Kp7mTn2Q\n\nтвой ход"
    llm.queue = [fake, fake, fake]   # не JSON, на повтор — тоже, на «перепиши без ссылки» — опять со ссылкой
    links_before = sum("lichess.org/CH1" in t for _, t, _ in tg.sent)
    clock.advance(120)
    await mind.on_incoming(msg("telegram", "111", "111", "давай ещё одну?"))
    await settle(mind, clock)
    await until(lambda: sum("lichess.org/CH1" in t for _, t, _ in tg.sent) > links_before, 10)
    check(not any("Kp7mTn2Q" in t for _, t, _ in tg.sent), "выдуманная ссылка не ушла")
    check(any(r == "chat" and "ссылку на Lichess сама" in m[0]["content"] for r, m in llm.calls),
          "черновик со ссылкой — просьба переписать без неё")
    check(sum("lichess.org/CH1" in t for _, t, _ in tg.sent) > links_before,
          "обещала партию ссылкой — вызов брошен по-настоящему, ссылка настоящая")
    check(ch.link_ok("https://lichess.org/CH1") and ch.link_ok("lichess.org/@/Peraycc")
          and not ch.link_ok("https://lichess.org/game/Kp7mTn2Q"), "настоящие ссылки — можно, выдуманные — нет")

    # ---------- из леса не играет: доска дома ----------
    real_place = mind.sim.place_at
    mind.sim.place_at = lambda st, t: "forest"
    n_links = sum("lichess.org/CH1" in t for _, t, _ in tg.sent)
    await ch.challenge(cid, "5+0")
    await settle(mind, clock)
    check(any(r == "chat" and "не дома" in m[0]["content"] for r, m in llm.calls)
          and sum("lichess.org/CH1" in t for _, t, _ in tg.sent) == n_links,
          "в лесу вызов не бросает — говорит, что дойдёт до дома")
    check(ch.busy_reason(iid) == "away", "вызов от него, пока она в лесу, — «позже»")
    mind.sim.place_at = real_place

    # ---------- вызов, когда она спит ----------
    mind.sim.asleep = lambda i: True
    await api.events.put({"type": "challenge", "challenge": {"id": "C2", "challenger": {"id": "peraycc", "name": "Peraycc"},
                                                            "variant": {"key": "standard"}}})
    await until(lambda: any("/C2/" in p for p, _ in api.posts), 10)
    check(("/api/challenge/C2/decline", {"reason": "later"}) in api.posts, "спит — вызов отклонён «позже»")
    mind.sim.asleep = lambda i: False
    await api.events.put({"type": "challenge", "challenge": {"id": "C3", "challenger": {"id": "peraycc", "name": "Peraycc"},
                                                            "variant": {"key": "standard"}}})
    await until(lambda: any("/C3/" in p for p, _ in api.posts), 10)
    check(("/api/challenge/C3/accept", None) in api.posts, "не спит — принимает")

    # ---------- ссылка на профиль — запоминает ник ----------
    clock.advance(60)
    await mind.on_incoming(msg("telegram", "111", "111", "вот мой второй акк https://lichess.org/@/NewGuy"))
    await until(lambda: (ch.players.by_user(uid) or {}).get("id") == "newguy", 10)
    rec = ch.players.by_user(uid)
    check(rec and rec["id"] == "newguy" and rec["est"] == 1500, "ник из ссылки запомнен, сила — по его рейтингу")
    old = ch.players.get("peraycc")
    check(old and not old.get("user_id") and old["games"] == 5, "старый ник отвязан, но партии с ним помнит")

    # ---------- предложить сыграть самой ----------
    store.run("UPDATE relations SET bond=40 WHERE instance_id=? AND user_id=?", iid, uid)
    clock.advance(4 * 86400)
    st = mind.sim.get(iid)
    st["needs"]["social"] = 0.9
    mind.sim.save(iid, st)
    now = clock.time()
    cand = [c["kind"] for c in mind.initiative.candidates(iid, conv, now)]
    h = clock.local(now).hour
    check(("chess" in cand) == (17 <= h < 23), f"давно не играли, вечер — повод предложить партию ({h}:00, {cand})")
    mind.patch_conv(cid, chess_offer=now)
    check("chess" not in [c["kind"] for c in mind.initiative.candidates(iid, conv, now)], "предлагала недавно — не повторяет")

    # пульт
    s = ch.status()
    check(s["ready"] and len(s["players"]) == 2 and any(p["games"] == 5 for p in s["players"]), "статус для пульта")

    await ch.stop()
    print(f"\n{sum(ok)}/{len(ok)} проверок пройдено")
    return all(ok)


if __name__ == "__main__":
    ok = asyncio.run(main())
    sys.exit(0 if ok else 1)
