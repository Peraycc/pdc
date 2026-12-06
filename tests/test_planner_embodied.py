"""Тесты Слоя 5: McGoalExecutor (WS v2), Chess (expected до update_estimate + own_exploited), Tricky Towers (match_max_lead переворот).

Запуск:
    python tests/test_planner_embodied.py
"""
import asyncio
import json
import os
import random
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import aiohttp
from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.update(
    OWNER_TG="111", TG_ALLOWED_IDS="111", TG_ADMIN_IDS="111",
    OWNER_MC="-_sniper-_", MC_ALLOWED_NAMES="-_sniper-_", MC_ADMIN_NAMES="-_sniper-_",
    FAST_MODE="1", LLM_API_KEY="x", LICHESS_TOKEN="",
)

from pur import chess as pchess  # noqa: E402
from pur import config  # noqa: E402
config.OWNER_MC = "-_sniper-_"
config.MC_ALLOWED = {"-_sniper-_"}
config.MC_ADMINS = {"-_sniper-_"}

from pur.app import build  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.cognition.contracts import McGoalExecutorProto  # noqa: E402
from pur.cognition.mc_planner import McGoalExecutor  # noqa: E402
from pur.platforms.minecraft import MinecraftPlatform  # noqa: E402
from pur.store import Store  # noqa: E402
from pur.tricky import TrickyTowers  # noqa: E402
from test_core import FakeLLM, FakePlatform, NoSearch, msg, settle  # noqa: E402


class StubWorkspace:
    def __init__(self):
        self.items = []

    def put(self, iid, slot, key, content, salience, ttl_sec=None, now=None):
        self.items.append({
            "iid": iid, "slot": slot, "key": key,
            "content": content, "salience": salience, "ttl_sec": ttl_sec, "now": now,
        })

    def decay_and_prune(self, iid, now=None):
        return 0

    def top(self, iid, limit=6, max_chars=700, now=None):
        return [x for x in self.items if x["iid"] == iid][-limit:]

    def render_prompt(self, iid, now=None):
        return ""

    def snapshot(self, iid, now=None):
        return self.top(iid, now=now)


class StubBeliefs:
    def __init__(self):
        self.rows = []

    def add_or_reinforce(self, iid, domain, rule, confidence=0.6, about_user_id=None, now=None):
        bid = len(self.rows) + 1
        self.rows.append({
            "id": bid, "iid": iid, "domain": domain, "rule": rule,
            "confidence": confidence, "about_user_id": about_user_id, "now": now,
        })
        return bid

    def contradict(self, iid, belief_id, delta=0.15, replacement_rule=None, now=None):
        return None

    def top_for(self, iid, domains=None, limit=6):
        doms = set(domains) if domains else None
        out = [r for r in self.rows if r["iid"] == iid and (doms is None or r["domain"] in doms)]
        return out[-limit:]


class StubMetacog:
    def __init__(self, beliefs: StubBeliefs):
        self.beliefs = beliefs
        self.errors = []

    def record_dialogue_thought(self, iid, cid, rep, now):
        return None

    def evaluate_turn_outcome(self, iid, cid, user_texts, now):
        return None

    def record_error(self, iid, domain, expected, actual, surprise=0.6, lesson_text=None, about_user_id=None, now=None):
        lesson_id = None
        if lesson_text:
            lesson_id = self.beliefs.add_or_reinforce(
                iid, domain, lesson_text, confidence=0.62, about_user_id=about_user_id, now=now
            )
        eid = len(self.errors) + 1
        self.errors.append({
            "id": eid, "iid": iid, "domain": domain, "expected": expected,
            "actual": actual, "surprise": surprise, "lesson_text": lesson_text,
            "lesson_id": lesson_id, "about_user_id": about_user_id, "now": now,
        })
        return eid


class PlannerLLM:
    """Управляемый мок LLM для тестов McGoalExecutor."""

    def __init__(self):
        self.queue = []
        self.calls = []

    async def chat(self, role, messages, max_tokens=450, temperature=0.2, json_mode=False):
        self.calls.append({"role": role, "messages": messages, "json_mode": json_mode})
        if self.queue:
            nxt = self.queue.pop(0)
            if callable(nxt):
                nxt = nxt(role, messages)
            return json.dumps(nxt, ensure_ascii=False) if isinstance(nxt, dict) else str(nxt)
        return json.dumps({"done": True, "abort": False, "summary": "готово", "skill": "", "params": {}, "expected": "", "lesson": ""})


async def test_mc_planner(check):
    clock = FakeClock(datetime(2026, 11, 8, 14, 0, tzinfo=ZoneInfo("Europe/Moscow")))
    store = Store(":memory:")
    tg = FakePlatform("telegram")
    mc = MinecraftPlatform(port=0, autostart=False)
    chat_llm = FakeLLM()
    mind, _ = build({"telegram": tg, "minecraft": mc}, clock=clock, store=store, llm=chat_llm, search=NoSearch(), rng=random.Random(1))

    await mind.on_incoming(msg("telegram", "111", "111", "привет"))
    await settle(mind, clock)
    cid = store.val("SELECT id FROM convs WHERE kind='dm'")
    iid = store.val("SELECT id FROM instances")

    ws_stub = StubWorkspace()
    bel_stub = StubBeliefs()
    meta_stub = StubMetacog(bel_stub)
    plan_llm = PlannerLLM()
    planner = McGoalExecutor(
        mind=mind,
        store=store,
        llm=plan_llm,
        clock=clock,
        workspace=ws_stub,
        beliefs=bel_stub,
        metacog=meta_stub,
        mc=mc,
        wall_timeout=120.0,
        skill_timeout=5.0,
    )
    mind.cognition = SimpleNamespace(workspace=ws_stub, beliefs=bel_stub, metacog=meta_stub, mc_planner=planner)
    check(isinstance(planner, McGoalExecutorProto), "McGoalExecutor реализует McGoalExecutorProto")

    # Защита до подключения: вне мира
    refused_offline = await planner.run_goal(cid, iid, "наруби дерева")
    check(refused_offline["status"] == "refused" and refused_offline["reason"] == "not_in_world",
          f"отказ вне мира: {refused_offline['reason']}")

    mc_task = asyncio.create_task(mc.start())
    await mc.ready.wait()

    async with aiohttp.ClientSession() as sess:
        async with sess.ws_connect(f"http://127.0.0.1:{mc.port}/ws") as ws:
            await ws.send_json({
                "type": "hello",
                "bot": "Pur",
                "in_world": True,
                "world": "Тест-мир",
                "state": {"hp": 20, "food": 18, "oxygen": 20, "pos": [0, 64, 0], "threat_dist": 7.5, "threats": ["creeper (8м)"]},
            })
            await asyncio.sleep(0.05)

            # Защита: _handling_event и тумблер agi.mc_autonomy
            mc._handling_event = True
            ref_ev = await planner.run_goal(cid, iid, "наруби дерева")
            mc._handling_event = False
            check(ref_ev["status"] == "refused" and ref_ev["reason"] == "handling_event" and len(plan_llm.calls) == 0,
                  "McGoalExecutor отказывается стартовать внутри _handling_event")

            store.set_setting("agi.mc_autonomy", "0")
            ref_off = await planner.run_goal(cid, iid, "наруби дерева")
            store.set_setting("agi.mc_autonomy", "1")
            check(ref_off["status"] == "refused" and ref_off["reason"] == "autonomy_disabled" and len(plan_llm.calls) == 0,
                  "McGoalExecutor уважает тумблер agi.mc_autonomy=0")

            # --- Сценарий 1: Многошаговый цикл + replan при failed + запись prediction_error/belief/workspace/milestone ---
            plan_llm.queue = [
                {"done": False, "abort": False, "skill": "gather_block", "params": {"block": "oak_log", "count": 4},
                 "expected": "добыть 4 дуба", "lesson": ""},
                {"done": False, "abort": False, "skill": "flee_threat", "params": {"distance": 10},
                 "expected": "отойти от крипера", "lesson": "Сначала уходить от крипера, потом рубить дерево"},
                {"done": False, "abort": False, "skill": "gather_block", "params": {"block": "oak_log", "count": 4},
                 "expected": "безопасно добыть 4 дуба", "lesson": ""},
                {"done": True, "abort": False, "summary": "нарубила 4 дуба после отхода от крипера",
                 "skill": "", "params": {}, "expected": "", "lesson": "При близкой угрозе в Minecraft сначала flee_threat"},
            ]

            lock_held_during_plan = []

            async def mock_node_scenario1():
                seen_skills = []
                for idx in range(3):
                    pkt = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                    assert pkt["type"] == "skill"
                    seen_skills.append(pkt["name"])
                    lock_held_during_plan.append(mind.lock(cid).locked())
                    if idx == 0:
                        await ws.send_json({
                            "type": "skill_result", "id": pkt["id"], "ok": False, "status": "failed",
                            "summary": "крипер подошёл слишком близко",
                            "obs": {"hp": 18, "food": 18, "pos": [1, 64, 0], "threat_dist": 4.2, "threats": ["creeper (4м)"]},
                        })
                    elif idx == 1:
                        await ws.send_json({
                            "type": "skill_result", "id": pkt["id"], "ok": True, "status": "done",
                            "summary": "отступила на 11м",
                            "obs": {"hp": 18, "food": 18, "pos": [11, 64, 0], "threat_dist": None, "threats": []},
                        })
                    else:
                        await ws.send_json({
                            "type": "skill_result", "id": pkt["id"], "ok": True, "status": "done",
                            "summary": "добыла oak_log x4",
                            "obs": {"hp": 18, "food": 17, "pos": [13, 64, 1], "inventory": [{"name": "oak_log", "count": 4}]},
                        })
                return seen_skills

            node_t = asyncio.create_task(mock_node_scenario1())
            res1 = await planner.run_goal(cid, iid, "наруби 4 дуба")
            skills1 = await node_t

            check(res1["ok"] and res1["status"] == "done" and res1["steps"] == 3,
                  f"многошаговый цикл + replan при failed завершён успешно (steps={res1['steps']}, skills={skills1})")
            check(skills1 == ["gather_block", "flee_threat", "gather_block"],
                  f"порядок навыков с перепланированием корректен: {skills1}")
            check(not any(lock_held_during_plan), "McGoalExecutor никогда не удерживает mind.lock(cid)")
            check(any(e["domain"] == "mc" and "крипер" in e["actual"] for e in meta_stub.errors),
                  "провал шага записал prediction_error(domain='mc')")
            check(any(b["domain"] == "mc" and "flee_threat" in b["rule"] for b in bel_stub.rows),
                  "урок плана сохранён в BeliefStore(domain='mc')")
            check(any(w["slot"] == "mc_plan" for w in ws_stub.items),
                  "итог плана попал в GlobalWorkspace")
            mc_evs = store.val("SELECT COUNT(*) FROM events WHERE source='minecraft'")
            check(mc_evs >= 1, f"веха цели записана в events(source='minecraft') ({mc_evs})")
            check(all(c["role"] == "smart" and c["json_mode"] for c in plan_llm.calls),
                  "планировщик вызывает только роль smart с json_mode=True")

            # --- Сценарий 2: status == 'cancelled' -> немедленный abort БЕЗ replan ---
            plan_llm.calls.clear()
            plan_llm.queue = [
                {"done": False, "abort": False, "skill": "gather_block", "params": {"block": "stone", "count": 4}, "expected": "камень"},
                {"done": False, "abort": False, "skill": "scan_area", "params": {}, "expected": "не должно вызваться"},
            ]

            async def mock_node_cancelled():
                pkt = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                await ws.send_json({"type": "skill_result", "id": pkt["id"], "ok": False, "status": "cancelled", "summary": "отменено", "obs": {}})

            nt = asyncio.create_task(mock_node_cancelled())
            res_cancel = await planner.run_goal(cid, iid, "добудь камня")
            await nt
            check(not res_cancel["ok"] and res_cancel["status"] == "aborted" and len(plan_llm.calls) == 1,
                  f"status='cancelled' немедленно прерывает план без replan (llm_calls={len(plan_llm.calls)})")

            # --- Сценарий 3: event(kind='owner_stop') во время шага -> мгновенный abort БЕЗ replan ---
            plan_llm.calls.clear()
            plan_llm.queue = [
                {"done": False, "abort": False, "skill": "goto_pos", "params": {"x": 50, "y": 64, "z": 50}, "expected": "дойти"},
                {"done": False, "abort": False, "skill": "scan_area", "params": {}, "expected": "не должно вызваться"},
            ]

            async def mock_node_owner_stop():
                pkt = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                assert pkt["type"] == "skill"
                # Проверяем status_dict() пока план и навык активны
                st_live = mc.status_dict()
                assert st_live["active_skill"] is not None and st_live["active_plan"] is not None
                await ws.send_json({"type": "event", "kind": "owner_stop", "summary": "хозяин сказал стой"})
                # Должен прийти cancel на WS
                try:
                    c_pkt = await asyncio.wait_for(ws.receive_json(), timeout=0.5)
                    return c_pkt
                except asyncio.TimeoutError:
                    return None

            nt = asyncio.create_task(mock_node_owner_stop())
            res_ostop = await planner.run_goal(cid, iid, "иди на 50 64 50")
            c_pkt = await nt
            check(not res_ostop["ok"] and res_ostop["status"] == "aborted" and res_ostop["reason"] == "owner_stop" and len(plan_llm.calls) == 1,
                  f"owner_stop мгновенно прерывает план без replan (reason={res_ostop.get('reason')}, calls={len(plan_llm.calls)})")
            check(c_pkt is not None and c_pkt.get("type") == "cancel", "при owner_stop на WS отправлен cancel")

            # --- Сценарий 4: event(kind='death') -> мгновенный abort БЕЗ replan + prediction_error ---
            plan_llm.calls.clear()
            errors_before_death = len(meta_stub.errors)
            plan_llm.queue = [
                {"done": False, "abort": False, "skill": "gather_block", "params": {"block": "iron_ore", "count": 3}, "expected": "железо"},
                {"done": False, "abort": False, "skill": "scan_area", "params": {}, "expected": "не должно вызваться"},
            ]

            async def mock_node_death():
                pkt = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                assert pkt["type"] == "skill"
                await ws.send_json({"type": "event", "kind": "death", "pos": [5, 12, 5], "cause": "lava"})
                # Сливаем возможный cancel/say
                for _ in range(3):
                    try:
                        await asyncio.wait_for(ws.receive_json(), timeout=0.1)
                    except asyncio.TimeoutError:
                        break

            nt = asyncio.create_task(mock_node_death())
            res_death = await planner.run_goal(cid, iid, "добудь железа")
            await nt
            check(not res_death["ok"] and res_death["status"] == "aborted" and res_death["reason"] == "death" and len(plan_llm.calls) == 1,
                  f"death мгновенно прерывает план без replan (reason={res_death.get('reason')}, calls={len(plan_llm.calls)})")
            check(len(meta_stub.errors) > errors_before_death, "смерть во время плана фиксирует prediction_error")

            # Подождём завершения фоновой реакции _speak_event на death, чтобы не мешала следующему сценарию
            await settle(mind, clock)
            await asyncio.sleep(0.05)

            # --- Сценарий 5: Лимит шагов agi.mc_max_steps ---
            store.set_setting("agi.mc_max_steps", "2")
            plan_llm.calls.clear()
            plan_llm.queue = [
                {"done": False, "abort": False, "skill": "scan_area", "params": {"radius": 10}, "expected": "осмотр 1"},
                {"done": False, "abort": False, "skill": "scan_area", "params": {"radius": 12}, "expected": "осмотр 2"},
                {"done": True, "abort": False, "summary": "не должно вызваться"},
            ]

            async def mock_node_cap():
                for _ in range(2):
                    pkt = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                    while pkt.get("type") != "skill":
                        pkt = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                    await ws.send_json({"type": "skill_result", "id": pkt["id"], "ok": True, "status": "done", "summary": "осмотрелась", "obs": {}})

            nt = asyncio.create_task(mock_node_cap())
            res_cap = await planner.run_goal(cid, iid, "долгая разведка")
            await nt
            check(not res_cap["ok"] and res_cap["status"] == "max_steps" and res_cap["steps"] == 2 and len(plan_llm.calls) == 2,
                  f"соблюдается лимит шагов agi.mc_max_steps=2 (steps={res_cap['steps']})")
            store.set_setting("agi.mc_max_steps", "6")

            # --- Сценарий 6: Общий дедлайн 120 с по clock.time() ---
            plan_llm.calls.clear()

            def advance_clock_step(role, messages):
                if len(plan_llm.calls) == 1:
                    return {"done": False, "abort": False, "skill": "scan_area", "params": {}, "expected": "шаг 1"}
                return {"done": True, "abort": False, "summary": "не должно выполниться"}

            plan_llm.queue = [advance_clock_step, advance_clock_step]

            async def mock_node_deadline():
                pkt = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                while pkt.get("type") != "skill":
                    pkt = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                clock.advance(125)
                await ws.send_json({"type": "skill_result", "id": pkt["id"], "ok": True, "status": "done", "summary": "долго искала", "obs": {}})

            nt = asyncio.create_task(mock_node_deadline())
            res_dl = await planner.run_goal(cid, iid, "найти деревню")
            await nt
            check(not res_dl["ok"] and res_dl["status"] == "timeout" and res_dl["reason"] == "deadline",
                  f"общий таймаут 120с по clock.time() останавливает план ({res_dl['status']}/{res_dl['reason']})")

            # --- Сценарий 7: Разрыв WS во время шага -> немедленный abort БЕЗ replan ---
            plan_llm.calls.clear()
            plan_llm.queue = [
                {"done": False, "abort": False, "skill": "goto_pos", "params": {"x": 10, "y": 64, "z": 10}, "expected": "идти"},
                {"done": False, "abort": False, "skill": "scan_area", "params": {}, "expected": "не должно вызваться"},
            ]

            async def mock_node_disconnect():
                pkt = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                while pkt.get("type") != "skill":
                    pkt = await asyncio.wait_for(ws.receive_json(), timeout=2.0)
                await ws.close()

            nt = asyncio.create_task(mock_node_disconnect())
            res_disc = await planner.run_goal(cid, iid, "дойти до базы")
            await nt
            check(not res_disc["ok"] and res_disc["status"] == "aborted" and len(plan_llm.calls) == 1,
                  f"разрыв WS немедленно прерывает план без replan (reason={res_disc.get('reason')}, calls={len(plan_llm.calls)})")

    await mc.stop()
    await mc_task


async def test_chess_learning(check):
    if pchess.chess is None:
        print("· python-chess не установлен — блок Chess пропущен")
        return

    clock = FakeClock(datetime(2026, 11, 8, 19, 0, tzinfo=ZoneInfo("Europe/Moscow")))
    store = Store(":memory:")
    tg = FakePlatform("telegram")
    llm = FakeLLM()
    mind, _ = build({"telegram": tg}, clock=clock, store=store, llm=llm, search=NoSearch(), rng=random.Random(1))
    await mind.on_incoming(msg("telegram", "111", "111", "привет"))
    await settle(mind, clock)
    cid = store.val("SELECT id FROM convs WHERE kind='dm'")
    uid = store.val("SELECT user_id FROM convs WHERE id=?", cid)

    class StubLichessAPI:
        async def get(self, path, **kw):
            if path.startswith("/game/export/"):
                return {"opening": {"name": "French Defense"}}
            return {}

        async def post(self, path, data=None):
            return SimpleNamespace(status_code=200, text="ok")

    ch = pchess.Chess(mind, api=StubLichessAPI())
    ch.me = "pur01bot"
    ch.my_name = "Pur01Bot"
    ch.ready = True

    bel_stub = StubBeliefs()
    meta_stub = StubMetacog(bel_stub)
    mind.cognition = SimpleNamespace(beliefs=bel_stub, metacog=meta_stub)

    # 1. Проверка инкремента Game.own_exploited в react_to_opponent()
    g1 = pchess.Game("G_EXP")
    check(g1.own_exploited == 0, "Game.own_exploited инициализируется нулём")
    board = pchess.chess.Board()
    board.push_uci("e2e4")
    board.push_uci("e7e5")
    g1.color = pchess.chess.WHITE
    g1.sans = ["e4", "e5"]
    g1.last_eval = -250
    g1.own = {"san": "e4", "ply": 1, "before": 50, "after": -250, "missed": False}

    async def fake_eval(b, c):
        return -240  # <= g.own["after"] + 100 => own_exploited!

    ch.evaluate = fake_eval
    ev_res = await ch.react_to_opponent(g1, board)
    check(ev_res.get("own_exploited") is True and g1.own_exploited == 1,
          f"own_exploited инкрементируется при наказании зевка (own_exploited={g1.own_exploited})")

    # 2. Проверка expected ДО update_estimate() в finish():
    # est_before = 1000, g.elo = 1400 => expected = 1 / (1 + 10**1) = 0.0909...
    # После update_estimate с k=100 и player_score=1, rec["est"] станет ~1091!
    rec = ch.players.new("rival", "Rival", 1000)
    rec["user_id"] = uid
    rec["conv_id"] = cid
    ch.players.save(rec)

    g1.rec = rec
    g1.opp = "Rival"
    g1.elo = 1400
    g1.board = board
    g1.blunders = [(12, "Qh5", 320, "ферзём")]

    await ch.finish(g1, {"status": "mate", "winner": "black"}, board)
    await settle(mind, clock)

    updated_rec = ch.players.get("rival")
    check(updated_rec["est"] > 1080, f"update_estimate обновил рейтинг соперника ({updated_rec['est']:.1f})")
    chess_errs = [e for e in meta_stub.errors if e["domain"] == "chess"]
    check(len(chess_errs) == 1, f"записана ошибка предсказания domain='chess' ({len(chess_errs)})")
    check(
        chess_errs
        and "0.09" in chess_errs[0]["expected"]
        and "оценки 1000" in chess_errs[0]["expected"]
        and "наказанных моих зевков: 1" in chess_errs[0]["actual"],
        f"expected вычислен ДО update_estimate() и отражает own_exploited: {chess_errs and chess_errs[0]}",
    )
    chess_bels = [b for b in bel_stub.rows if b["domain"] == "chess"]
    check(len(chess_bels) >= 1 and "Rival" in chess_bels[0]["rule"],
          f"стратегический урок сохранён в beliefs(domain='chess'): {chess_bels and chess_bels[0]['rule']}")

    # 3. Безопасный no-op при mind.cognition is None
    mind.cognition = None
    g2 = pchess.Game("G_NOCOG")
    g2.rec = updated_rec
    g2.opp = "Rival"
    g2.elo = 1500
    g2.board = board
    await ch.finish(g2, {"status": "resign", "winner": "white"}, board)
    await settle(mind, clock)
    check(True, "Chess.finish() безопасно работает при mind.cognition is None")


async def test_tricky_learning(check):
    events = [{"seq": 1, "type": "mode", "detail": "SurvivalGameMode"}]
    state = {
        "scene": "Game",
        "device": {"attached": True, "slot": "CONTROLLER_1"},
        "mode": {"type": "SurvivalGameMode"},
        "games": [
            {"id": "KEYBOARD", "finished": False, "height": 10.0, "data": {"bricksPlaced": 14}},
            {"id": "CONTROLLER_1", "finished": False, "height": 18.5, "data": {"bricksPlaced": 22}},
        ],
        "bot": {"enabled": True, "skill": 0.6, "adaptive": True, "spells": "auto", "note": ""},
    }

    async def h_info(req):
        return web.json_response({"plugin": "PurBridge", "version": "0.21.4", "port": 7777})

    async def h_state(req):
        return web.json_response(state)

    async def h_events(req):
        since = int(req.query.get("since", "0"))
        last = max([e["seq"] for e in events], default=0)
        return web.json_response({"last": last, "events": [e for e in events if e["seq"] > since]})

    app = web.Application()
    for p, h in [("/info", h_info), ("/state", h_state), ("/events", h_events)]:
        app.router.add_get(p, h)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    clock = FakeClock(datetime(2026, 11, 8, 15, 0, tzinfo=ZoneInfo("Europe/Moscow")))
    store = Store(":memory:")
    tg = FakePlatform("telegram")
    llm = FakeLLM()
    mind, _ = build({"telegram": tg}, clock=clock, store=store, llm=llm, search=NoSearch(), rng=random.Random(1))
    await mind.on_incoming(msg("telegram", "111", "111", "привет"))
    await settle(mind, clock)
    iid = store.val("SELECT id FROM instances")

    bel_stub = StubBeliefs()
    meta_stub = StubMetacog(bel_stub)
    mind.cognition = SimpleNamespace(beliefs=bel_stub, metacog=meta_stub)

    tr = TrickyTowers(mind, base_url=f"http://127.0.0.1:{port}")
    mind.tricky = tr

    # Пол 1: Пур уверенно ведёт +8.5 м (пик 18.5 м)
    await tr.poll_once()
    check(abs(tr.match_max_lead - 8.5) < 1e-6 and abs(tr.match_peak_pur_h - 18.5) < 1e-6,
          f"match_max_lead={tr.match_max_lead}, match_peak_pur_h={tr.match_peak_pur_h}")

    # Пол 2: башня Пур обрушилась до 4.2 м и она проиграла — переворот после большого перевеса!
    mood_before = dict(mind.sim.get(iid)["mood"])
    state["games"][0]["height"] = 14.0
    state["games"][1]["height"] = 4.2
    events.append({"seq": 2, "type": "victory_show", "detail": "lost"})
    await tr.poll_once()
    await settle(mind, clock)

    mood_after = dict(mind.sim.get(iid)["mood"])
    check(mood_after["v"] < mood_before["v"] and mood_after["a"] >= mood_before["a"],
          f"переворот с поражением мягко сдвинул настроение sim (v: {mood_before['v']:.2f}->{mood_after['v']:.2f}, a: {mood_before['a']:.2f}->{mood_after['a']:.2f})")
    tr_errs = [e for e in meta_stub.errors if e["domain"] == "tricky"]
    check(len(tr_errs) == 1 and "+8.5 м" in tr_errs[0]["expected"],
          f"переворот записал prediction_error(domain='tricky'): {tr_errs and tr_errs[0]['expected']}")
    tr_bels = [b for b in bel_stub.rows if b["domain"] == "tricky"]
    check(len(tr_bels) == 1, f"тактический урок Tricky Towers сохранён в beliefs ({len(tr_bels)})")
    st_modes = tr.status()["modes"]
    check(st_modes.get("SurvivalGameMode", {}).get("upsets_lost") == 1,
          f"статистика по режимам фиксирует upsets_lost: {st_modes}")

    # Пол 3: смена режима сбрасывает match_max_lead и match_peak_pur_h, затем победа с отставания (comeback)
    state["mode"] = {"type": "RaceGameMode"}
    state["games"][0]["height"] = 12.0
    state["games"][1]["height"] = 6.0
    events.append({"seq": 3, "type": "mode", "detail": "RaceGameMode"})
    await tr.poll_once()
    check(tr.match_max_lead == 0.0 and abs(tr.match_min_lead - (-6.0)) < 1e-6 and abs(tr.match_peak_pur_h - 6.0) < 1e-6,
          f"событие mode сбросило метрики прошлого матча (max_lead={tr.match_max_lead}, min_lead={tr.match_min_lead})")

    mood_before_win = dict(mind.sim.get(iid)["mood"])
    state["games"][0]["height"] = 15.0
    state["games"][1]["height"] = 17.5
    events.append({"seq": 4, "type": "victory_show", "detail": "won"})
    await tr.poll_once()
    await settle(mind, clock)

    mood_after_win = dict(mind.sim.get(iid)["mood"])
    check(mood_after_win["v"] > mood_before_win["v"], "камбэк с победой поднял валентность настроения")
    check(len([e for e in meta_stub.errors if e["domain"] == "tricky"]) == 2,
          "победа с отставания записала второй prediction_error(domain='tricky')")
    check(tr.status()["modes"].get("RaceGameMode", {}).get("upsets_won") == 1,
          f"статистика по режимам фиксирует upsets_won: {tr.status()['modes']}")

    # Безопасный no-op при mind.cognition is None
    mind.cognition = None
    events.append({"seq": 5, "type": "mode", "detail": "RaceGameMode"})
    events.append({"seq": 6, "type": "victory_show", "detail": "lost"})
    await tr.poll_once()
    await settle(mind, clock)
    check(True, "TrickyTowers._on_match_end() безопасно работает при mind.cognition is None")

    await tr.stop()
    await runner.cleanup()


async def main():
    ok = []

    def check(c, w):
        ok.append(bool(c))
        print(("✓ " if c else "✗ ") + w)

    await test_mc_planner(check)
    await test_chess_learning(check)
    await test_tricky_learning(check)

    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
