"""Интеграция с Tricky Towers (PurBridge): python tests/test_tricky.py"""
import asyncio
import os
import random
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.update(OWNER_TG="111", TG_ALLOWED_IDS="111", TG_ADMIN_IDS="111", FAST_MODE="1", LLM_API_KEY="x", LICHESS_TOKEN="")

from pur.app import build  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.store import Store  # noqa: E402
from pur.tricky import TrickyTowers  # noqa: E402
from test_core import FakeLLM, FakePlatform, NoSearch, msg, settle  # noqa: E402


async def main():
    ok = []

    def check(c, w):
        ok.append(bool(c))
        print(("✓ " if c else "✗ ") + w)

    calls = []
    events = [{"seq": 1, "type": "mode", "detail": "SurvivalGameMode"}]
    state = {
        "scene": "Game",
        "device": {"attached": True, "slot": "CONTROLLER_1"},
        "mode": {"type": "SurvivalGameMode"},
        "games": [
            {"id": "KEYBOARD", "finished": False, "height": 12.4, "data": {"bricksPlaced": 18}},
            {"id": "CONTROLLER_1", "finished": False, "height": 15.8, "data": {"bricksPlaced": 20}, "spells": {"light": "PUR_FORTIFY"}},
        ],
        "bot": {"enabled": True, "skill": 0.5, "adaptive": True, "spells": "auto", "note": "ставлю"},
    }

    async def h_info(req):
        return web.json_response({"plugin": "PurBridge", "version": "0.21.4", "port": 7777})

    async def h_state(req):
        return web.json_response(state)

    async def h_events(req):
        since = int(req.query.get("since", "0"))
        last = max([e["seq"] for e in events], default=0)
        return web.json_response({"last": last, "events": [e for e in events if e["seq"] > since]})

    async def h_cmd(req):
        calls.append((req.path, dict(req.query)))
        return web.json_response({"ok": True})

    app = web.Application()
    for p, h in [("/info", h_info), ("/state", h_state), ("/events", h_events), ("/bot", h_cmd), ("/ult", h_cmd), ("/spell", h_cmd), ("/say", h_cmd)]:
        app.router.add_get(p, h)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    random.seed(1)
    clock = FakeClock(datetime(2026, 11, 8, 12, 0, tzinfo=ZoneInfo("Europe/Moscow")))
    store = Store(":memory:")
    tg = FakePlatform("telegram")
    llm = FakeLLM()
    mind, life = build({"telegram": tg}, clock=clock, store=store, llm=llm, search=NoSearch(), rng=random.Random(1))
    mind.tricky = TrickyTowers(mind, base_url=f"http://127.0.0.1:{port}")

    await mind.tricky.poll_once()
    check(mind.tricky.online and mind.tricky.version == "0.21.4", "TrickyTowers подключился к PurBridge")
    check("твоя башня 15.8 м" in mind.tricky.status_text(), "статус башен читается")

    # Просьба в чате → команды skill/ult уходят в игру + ответ всплывает через /say
    llm.queue.append({
        "thought": "жму ульту и играю на максимум",
        "decision": "reply",
        "messages": [{"text": "щас будет наклон!"}],
        "actions": [{"type": "tricky", "cmd": "skill", "value": 1.0}, {"type": "tricky", "cmd": "ult", "slot": "pur"}],
    })
    await mind.on_incoming(msg("telegram", "111", "111", "играй на полную и жми ульту!"))
    await settle(mind, clock)
    for _ in range(25):
        if any(p == "/say" for p, _ in calls):
            break
        await asyncio.sleep(0.02)

    sys_prompt = llm.calls[-1][1][0]["content"]
    check("Вы сейчас играете в Tricky Towers" in sys_prompt and "15.8 м" in sys_prompt, "состояние Tricky Towers в system_prompt")
    check(any(p == "/bot" and q.get("skill") == "1.00" for p, q in calls), "команда skill ушла в PurBridge")
    check(any(p == "/ult" and q.get("slot") == "pur" for p, q in calls), "команда ult ушла в PurBridge")
    shown_txt = tg.sent[0][1] if tg.sent else "щас будет наклон!"
    check(any(p == "/say" and shown_txt in q.get("text", "") for p, q in calls), "ответ показан в игре через /say")

    # Завершение матча → журнал + счёт + bond + авто-реплика
    bond_before = mind.bond(store.one("SELECT * FROM convs WHERE kind='dm'"))
    llm.queue.append({"thought": "выиграла!", "decision": "reply", "messages": [{"text": "ну вот, моя башня устояла)"}], "actions": []})
    events.append({"seq": 2, "type": "ult", "detail": "left"})
    events.append({"seq": 3, "type": "victory_show", "detail": "won"})
    await mind.tricky.poll_once()
    await settle(mind, clock)

    ev_row = store.one("SELECT * FROM events WHERE source='tricky' ORDER BY id DESC LIMIT 1")
    check(bool(ev_row and "выиграла Пур" in ev_row["text"]), "итог матча записан в журнал")
    st = mind.tricky.status()
    check(st["score"] == {"her": 1, "his": 0}, f"счёт обновлён: {st['score']}")
    bond_after = mind.bond(store.one("SELECT * FROM convs WHERE kind='dm'"))
    check(bond_after > bond_before, f"bond вырос ({bond_before:.1f} → {bond_after:.1f})")
    hers = [r["content"] for r in store.all("SELECT content FROM messages WHERE role='assistant'")]
    check(any("моя башня устояла" in txt for txt in hers) and len(tg.sent) >= 2, "Пур прокомментировала итог партии")

    await mind.tricky.stop()
    await runner.cleanup()
    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
