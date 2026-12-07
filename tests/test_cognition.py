"""Автотесты когнитивного ядра PUR (Слой 3: GlobalWorkspace, BeliefStore, GoalManager, Metacognition, CognitiveEngine).

    python tests/test_cognition.py
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import random
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.update(
    OWNER_TG="111", OWNER_DISCORD="222",
    TG_ALLOWED_IDS="111", DISCORD_ALLOWED_IDS="222",
    TG_ADMIN_IDS="111", DISCORD_ADMIN_IDS="222",
    FAST_MODE="0", LLM_API_KEY="x",
)

from pur.app import build  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.cognition import (  # noqa: E402
    AGI_TOGGLES,
    COGNITION_BIAS_KEY,
    MIND_CONFIG_BOUNDS,
    AffectiveMemoryProto,
    BeliefStore,
    BeliefStoreProto,
    CognitiveEngine,
    CognitiveEngineProto,
    ContextRouterProto,
    CounterfactualProto,
    CreativeStudioProto,
    DeepResearchProto,
    DeliberationProto,
    DocumentIngestorProto,
    EpistemicVigilanceProto,
    EventBusProto,
    GlobalWorkspace,
    GlobalWorkspaceProto,
    GoalManager,
    GoalManagerProto,
    LearningEngineProto,
    Metacognition,
    MetacognitionProto,
    NarrativeIdentityProto,
    ProspectiveMemoryProto,
    ReasoningEngineProto,
    SafeSandboxProto,
    SelfDiagnosticsProto,
    SkillLibraryProto,
    SocialGraphProto,
    StyleCalibrationProto,
    TheoryOfMindProto,
    ToolRegistryProto,
    VaultSyncProto,
    clamp_mind_config,
    get_mind_config,
    is_agi_enabled,
)
from pur.cognition.workspace import PROMPT_HEADER  # noqa: E402
from pur.store import Store  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")


class StubLLM:
    def __init__(self):
        self.calls: list[tuple[str, list[dict]]] = []
        self.bg_calls: list[list[dict]] = []
        self.goal_calls: list[list[dict]] = []
        self.study_calls: list[list[dict]] = []
        self.reflect_calls: list[list[dict]] = []
        self.creative_calls: list[list[dict]] = []
        self.chapter_calls: list[list[dict]] = []
        self.cons_calls: list[list[dict]] = []
        self.s2_calls: list[list[dict]] = []
        self.research_plan_calls: list[list[dict]] = []
        self.research_synth_calls: list[list[dict]] = []
        self.ingest_calls: list[list[dict]] = []
        self.cal_calls: list[list[dict]] = []
        self.bg_queue: list[object] = []
        self.goal_queue: list[object] = []
        self.study_queue: list[object] = []
        self.reflect_queue: list[object] = []
        self.creative_queue: list[object] = []
        self.chapter_queue: list[object] = []
        self.cons_queue: list[object] = []
        self.s2_queue: list[object] = []
        self.research_plan_queue: list[object] = []
        self.research_synth_queue: list[object] = []
        self.ingest_queue: list[object] = []
        self.cal_queue: list[object] = []

    def chain(self, role):
        class P:
            name = "stub"
        return [("stub-smart", P())]

    async def chat(self, role, messages, **kw):
        self.calls.append((role, messages))
        sys_txt = messages[0]["content"] if messages else ""
        usr_txt = messages[-1]["content"] if messages else ""
        if "[BG_THOUGHT]" in sys_txt:
            self.bg_calls.append(messages)
            queue = self.bg_queue
        elif "[GOAL_REVIEW]" in sys_txt:
            self.goal_calls.append(messages)
            queue = self.goal_queue
        elif "[STUDY_STEP]" in sys_txt or "[STUDY_STEP]" in usr_txt:
            self.study_calls.append(messages)
            queue = self.study_queue
        elif "[CREATIVE_STEP]" in sys_txt or "[CREATIVE_STEP]" in usr_txt:
            self.creative_calls.append(messages)
            queue = self.creative_queue
        elif "[CHAPTER_CONSOLIDATE]" in sys_txt or "[CHAPTER_CONSOLIDATE]" in usr_txt:
            self.chapter_calls.append(messages)
            queue = self.chapter_queue
        elif "[CONSOLIDATE]" in sys_txt or "[CONSOLIDATE]" in usr_txt:
            self.cons_calls.append(messages)
            queue = self.cons_queue
        elif "[SYSTEM2_DEBATE]" in sys_txt or "[SYSTEM2_DEBATE]" in usr_txt:
            self.s2_calls.append(messages)
            queue = self.s2_queue
        elif "[RESEARCH_PLAN]" in sys_txt or "[RESEARCH_PLAN]" in usr_txt:
            self.research_plan_calls.append(messages)
            queue = self.research_plan_queue
        elif "[RESEARCH_SYNTH]" in sys_txt or "[RESEARCH_SYNTH]" in usr_txt:
            self.research_synth_calls.append(messages)
            queue = self.research_synth_queue
        elif "[DOC_INGEST]" in sys_txt or "[DOC_INGEST]" in usr_txt:
            self.ingest_calls.append(messages)
            queue = self.ingest_queue
        elif "[CALIBRATE_STYLE]" in sys_txt or "[CALIBRATE_STYLE]" in usr_txt:
            self.cal_calls.append(messages)
            queue = self.cal_queue
        elif "ИЗВЕСТНЫЕ ФАКТЫ" in usr_txt:
            self.reflect_calls.append(messages)
            queue = self.reflect_queue
        else:
            return "{}"
        if queue:
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        return "{}"

    async def close(self):
        pass


class StubSearch:
    def __init__(self):
        self.queries: list[str] = []
        self.result = "- Википедия: найден полезный технический справочник по датчикам"

    async def find(self, query):
        self.queries.append(query)
        return self.result


async def drain(mind, steps=200):
    for _ in range(steps):
        await asyncio.sleep(0)
        if not any(not t.done() for t in mind.tasks):
            break


def make_env(start_dt=None):
    start_dt = start_dt or datetime(2026, 11, 7, 14, 0, tzinfo=TZ)
    clock = FakeClock(start_dt)
    store = Store(":memory:")
    llm = StubLLM()
    search = StubSearch()
    mind, life = build(
        platforms={}, clock=clock, store=store, llm=llm, search=search, rng=random.Random(42)
    )
    uid = mind.ident.user_for("telegram", "111", "Алекс")
    cid = mind.ident.dm_conv(uid)
    iid = mind.ident.instance_for(uid)
    mind.sim.step(iid)
    engine = CognitiveEngine(mind)
    mind.cognition = engine
    return mind, life, engine, store, clock, llm, search, uid, cid, iid


async def main() -> bool:
    ok: list[bool] = []

    def check(cond: bool, what: str):
        ok.append(bool(cond))
        print(("✓ " if cond else "✗ ") + what)

    # ------------------------------------------------------------------
    # 1. Контракты, Protocol-совместимость и кламп конфигурации
    # ------------------------------------------------------------------
    mind, life, engine, store, clock, llm, search, uid, cid, iid = make_env()
    check(isinstance(engine, CognitiveEngineProto), "CognitiveEngine соответствует CognitiveEngineProto")
    check(isinstance(engine.workspace, GlobalWorkspaceProto), "GlobalWorkspace соответствует GlobalWorkspaceProto")
    check(isinstance(engine.beliefs, BeliefStoreProto), "BeliefStore соответствует BeliefStoreProto")
    check(isinstance(engine.goals, GoalManagerProto), "GoalManager соответствует GoalManagerProto")
    check(isinstance(engine.metacog, MetacognitionProto), "Metacognition соответствует MetacognitionProto")
    check(
        isinstance(engine.learning, LearningEngineProto)
        and isinstance(engine.skills, SkillLibraryProto)
        and isinstance(engine.tom, TheoryOfMindProto)
        and isinstance(engine.reasoning, ReasoningEngineProto)
        and isinstance(engine.counterfactual, CounterfactualProto)
        and isinstance(engine.affect, AffectiveMemoryProto)
        and isinstance(engine.narrative, NarrativeIdentityProto)
        and isinstance(engine.epistemic, EpistemicVigilanceProto)
        and isinstance(engine.creative, CreativeStudioProto)
        and isinstance(engine.sandbox, SafeSandboxProto)
        and isinstance(engine.social, SocialGraphProto)
        and isinstance(engine.router, ContextRouterProto)
        and isinstance(engine.diagnostics, SelfDiagnosticsProto)
        and isinstance(engine.event_bus, EventBusProto)
        and isinstance(engine.deliberation, DeliberationProto)
        and isinstance(engine.research, DeepResearchProto)
        and isinstance(engine.prospective, ProspectiveMemoryProto)
        and isinstance(engine.calibration, StyleCalibrationProto)
        and isinstance(engine.ingestion, DocumentIngestorProto)
        and isinstance(engine.vault, VaultSyncProto)
        and isinstance(engine.tools, ToolRegistryProto),
        "CognitiveEngine подключает все 21 когнитивный модуль по Protocol-контрактам",
    )
    check(
        clamp_mind_config("agi.max_thoughts_hour", 999) == MIND_CONFIG_BOUNDS["agi.max_thoughts_hour"][1]
        and clamp_mind_config("agi.thought_min", 1) == MIND_CONFIG_BOUNDS["agi.thought_min"][0],
        "clamp_mind_config жёстко ограничивает числовые лимиты",
    )

    # ------------------------------------------------------------------
    # 2. GlobalWorkspace: салиентность, затухание, 700 символов, изоляция
    # ------------------------------------------------------------------
    ws = engine.workspace
    t0 = clock.time()
    check(ws.render_prompt(iid, t0) == "", "пустая рабочая память рендерится в пустую строку")

    id_a = ws.put(iid, "thought", "k1", "думаю проверить новую схему фильтра на плате", 0.9, ttl_sec=3600, now=t0)
    id_a2 = ws.put(iid, "thought", "k1", "думаю проверить конденсаторы для фотоловушки", 0.85, ttl_sec=7200, now=t0)
    check(id_a == id_a2 and id_a > 0, "GlobalWorkspace.put делает upsert по (instance_id, slot, key)")
    ws.put(iid, "goal", "g1", "дособирать фотоловушку к выходным", 0.6, ttl_sec=7200, now=t0)
    ws.put(iid, "error", "e1", "ожидала дождь, а небо ясное", 0.95, ttl_sec=1200, now=t0)

    top_items = ws.top(iid, limit=6, max_chars=700, now=t0)
    check(
        len(top_items) == 3 and top_items[0]["key"] == "e1" and top_items[1]["key"] == "k1",
        "GlobalWorkspace.top сортирует по салиентности",
    )

    # Изоляция инстансов
    uid2 = mind.ident.user_for("telegram", "555", "Другой")
    iid2 = mind.ident.instance_for(uid2)
    ws.put(iid2, "thought", "secret", "чужая мысль второго инстанса", 0.99, ttl_sec=7200, now=t0)
    check(
        all("чужая мысль" not in it["content"] for it in ws.top(iid, now=t0))
        and len(ws.top(iid2, now=t0)) == 1,
        "GlobalWorkspace строго изолирует инстансы",
    )

    # Затухание и удаление просроченных
    clock.advance(1800)  # +30 мин: e1 (ttl=1200) истёк, k1 и g1 затухли
    pruned = ws.decay_and_prune(iid, clock.time())
    after = ws.top(iid, now=clock.time())
    check(
        pruned >= 1 and all(it["key"] != "e1" for it in after) and after[0]["salience"] < 0.85,
        "GlobalWorkspace.decay_and_prune удаляет просроченные и ослабляет салиентность",
    )

    # Жёсткий бюджет <= 700 символов и рамка «НЕ свершившиеся события»
    for idx in range(10):
        ws.put(
            iid, "thought", f"long_{idx}",
            f"подробный план номер {idx}: " + "очень длинная мысль про радиодетали и датчики " * 5,
            0.9 - idx * 0.02, ttl_sec=7200, now=clock.time(),
        )
    rendered = ws.render_prompt(iid, clock.time())
    check(
        len(rendered) <= 700 and rendered.startswith(PROMPT_HEADER),
        f"GlobalWorkspace.render_prompt укладывается в <=700 символов ({len(rendered)}) и содержит рамку планов",
    )

    # ------------------------------------------------------------------
    # 3. Background Thought Stream: таймеры, сон, активный чат, бюджет, Repeats, устойчивость
    # ------------------------------------------------------------------
    mind, life, engine, store, clock, llm, search, uid, cid, iid = make_env(
        datetime(2026, 11, 7, 14, 0, tzinfo=TZ)
    )
    # Таймеры инициализируются clock.time(), НЕ 0 — короткий тик НЕ шлёт smart-запросы
    clock.advance(60)
    res0 = engine.tick(clock.time())
    await drain(mind)
    check(
        len(llm.calls) == 0 and res0["spawned"] == [],
        "инициализация таймеров от clock.time(): короткий тик не вызывает smart-запросов",
    )

    # Ворота активного чата (1: mind.active, 2: waiters, 3: lock)
    clock.advance(35 * 60)  # прошло > 30 мин (agi.thought_min)
    mind.patch_conv(cid, last_bot_ts=clock.time() - 30)  # активный чат (< 150с)
    engine.tick(clock.time())
    await drain(mind)
    check(len(llm.calls) == 0, "активный чат (mind.active) блокирует фоновую мысль")

    mind.patch_conv(cid, last_bot_ts=clock.time() - 600)
    mind.waiters[cid] = object()
    engine.tick(clock.time())
    await drain(mind)
    mind.waiters.pop(cid, None)
    check(len(llm.calls) == 0, "активный debounce (mind.waiters) блокирует фоновую мысль")

    async with mind.lock(cid):
        engine.tick(clock.time())
        await drain(mind)
    check(len(llm.calls) == 0, "занятый mind.lock(cid) блокирует фоновую мысль")

    # Теперь чат неактивен -> фоновая мысль запускается и проверяет shared=0 для share_worthy & salience>=0.75
    llm.bg_queue.append({
        "thought": "Подумала про старые конденсаторы и шум кулеров в тихой комнате вечером.",
        "salience": 0.84,
        "share_worthy": True,
        "workspace_note": "проверить конденсаторы и тихий кулер",
        "goal_hint": "доделать блок питания",
    })
    engine.tick(clock.time())
    await drain(mind)
    bg_rows = store.all("SELECT * FROM thoughts WHERE instance_id=? AND kind='bg' ORDER BY id", iid)
    check(
        len(bg_rows) == 1
        and bg_rows[0]["shared"] == 0
        and "кулеров" in bg_rows[0]["text"],
        "фоновая мысль проходит после куллдауна, ставит shared=0 и НЕ режется чат-гиммиками («кулеры»)",
    )

    # mark_thoughts_seen переводит shared=0 -> 2
    marked = engine.mark_thoughts_seen(iid, [bg_rows[0]["id"]])
    check(
        marked == 1 and store.val("SELECT shared FROM thoughts WHERE id=?", bg_rows[0]["id"]) == 2,
        "mark_thoughts_seen переводит shared=0 в shared=2",
    )

    # Анти-руминация через Repeats: дословный и почти-повтор (Jaccard >= 0.5) отклоняются без записи в БД
    attempt_before = engine._last_attempt.get(iid, 0)
    clock.advance(35 * 60)
    llm.bg_queue.append({
        "thought": "Снова подумала про старые конденсаторы и тихий шум кулеров в комнате вечером.",
        "salience": 0.7,
        "share_worthy": False,
        "workspace_note": "",
        "goal_hint": "",
    })
    dup_res = await engine.think_once(iid, trigger="tick", force=False)
    check(
        dup_res is None
        and store.val("SELECT COUNT(*) FROM thoughts WHERE instance_id=? AND kind='bg'", iid) == 1
        and engine._last_attempt[iid] > attempt_before
        and engine._backoff_n[iid] == 1,
        "Repeats анти-руминация отбрасывает почти-повтор (Jaccard>=0.5) без записи в БД и включает backoff",
    )

    # Устойчивость к "{}", битому JSON и исключению LLM + экспоненциальный backoff
    llm.bg_queue.append("{}")
    r_empty = await engine.think_once(iid, force=True)
    llm.bg_queue.append("не валидный json вообще")
    r_bad = await engine.think_once(iid, force=True)
    llm.bg_queue.append(RuntimeError("timeout 504"))
    r_err = await engine.think_once(iid, force=True)
    check(
        r_empty is None and r_bad is None and r_err is None and engine._backoff_n[iid] == 4,
        "think_once безопасно переносит '{}', битый JSON и исключение модели с ростом backoff",
    )

    # Во время backoff tick() не спамит запросами
    calls_before = len(llm.bg_calls)
    clock.advance(60)  # меньше backoff
    engine.tick(clock.time())
    await drain(mind)
    check(len(llm.bg_calls) == calls_before, "экспоненциальный backoff не даёт tick() спамить запросами")

    # Почасовой бюджет по БД (agi.max_thoughts_hour = 2)
    store.set_setting("agi.max_thoughts_hour", "2")
    engine._backoff_n[iid] = 0
    llm.bg_queue.append({
        "thought": "Любопытно, успеет ли озеро схватиться льдом к концу этой недели.",
        "salience": 0.6,
        "share_worthy": False,
    })
    th2 = await engine.think_once(iid, force=False)
    check(th2 is not None and th2["shared"] == 2, "вторая уникальная мысль за час принята (shared=2 при salience<0.75)")

    # Теперь за последний час уже 2 bg-мысли -> 3-я заблокирована бюджетом!
    llm.bg_queue.append({
        "thought": "Надо бы разобрать коробку с резисторами на полке у стола.",
        "salience": 0.65,
        "share_worthy": False,
    })
    th3_blocked = await engine.think_once(iid, force=False)
    check(th3_blocked is None, "почасовой бюджет по SQLite блокирует лишние фоновые мысли")

    # force=True обходит почасовой бюджет (и сон)
    th3_forced = await engine.think_once(iid, trigger="manual", force=True)
    check(th3_forced is not None and th3_forced["trigger"] == "manual", "force=True обходит бюджет и куллдаун")

    # Ворота сна: ночью (02:30) sim.asleep(iid) == True -> tick() и think_once(force=False) молчат
    clock.t = datetime(2026, 11, 8, 2, 30, tzinfo=TZ).timestamp()
    mind.sim.step(iid)
    await drain(mind)  # сбрасываем фоновые задачи Colorist от скачка времени
    check(mind.sim.asleep(iid), "в 02:30 симуляция действительно во сне")
    store.set_setting("agi.max_thoughts_hour", "5")
    engine._last_thought[iid] = clock.time() - 7200
    bg_night_before = len(llm.bg_calls)
    goal_night_before = len(llm.goal_calls)
    res_night = engine.tick(clock.time())
    await drain(mind)
    th_night = await engine.think_once(iid, force=False)
    check(
        res_night["spawned"] == []
        and len(llm.bg_calls) == bg_night_before
        and len(llm.goal_calls) == goal_night_before
        and th_night is None,
        "ворота сна полностью блокируют фоновые мысли и пересмотр целей во время sleep",
    )

    # O(1) on_sim_event (significance >= 3) выставляет флаг без прямого спавна, а tick() днём запускает мысль
    clock.t = datetime(2026, 11, 8, 12, 0, tzinfo=TZ).timestamp()
    mind.sim.step(iid)
    await drain(mind)
    engine._last_thought[iid] = clock.time()  # обычный куллдаун НЕ вышел
    engine._last_real_thought[iid] = clock.time() - 600
    engine._last_goal_review[iid] = clock.time()
    tasks_before = len(mind.tasks)
    engine.on_sim_event(iid, {"id": 99, "kind": "forest_moose_live", "significance": 4, "text": "лось на опушке"})
    check(
        len(mind.tasks) == tasks_before and engine._urgent_thought.get(iid) is True,
        "on_sim_event работает строго O(1) и не спавнит задачи напрямую",
    )
    llm.bg_queue.append({
        "thought": "Лось так близко к опушке — редкость, хочется проверить запись с фотоловушки.",
        "salience": 0.88,
        "share_worthy": True,
    })
    engine.tick(clock.time())
    await drain(mind)
    ev_thought = store.one("SELECT * FROM thoughts WHERE instance_id=? AND kind='bg' ORDER BY id DESC LIMIT 1", iid)
    check(
        ev_thought is not None and ev_thought["trigger"] == "event" and ev_thought["shared"] == 0,
        "tick() подхватывает флаг _urgent_thought и рождает мысль с trigger='event'",
    )

    # Защита _busy_inst от двойного спавна и спавн recall.backfill
    engine._busy_inst.add(iid)
    engine._last_thought[iid] = clock.time() - 7200
    res_busy = engine.tick(clock.time())
    engine._busy_inst.discard(iid)
    check(("think", iid) not in res_busy["spawned"], "in-flight блокировка _busy_inst не допускает двойной спавн think")

    bf_calls = []
    async def fake_backfill(inst_id, limit=25):
        bf_calls.append((inst_id, limit))
        return 3
    mind.recall.backfill = fake_backfill
    engine._last_backfill[iid] = clock.time() - 700
    res_bf = engine.tick(clock.time())
    await drain(mind)
    check(
        ("backfill", iid) in res_bf["spawned"] and bf_calls == [(iid, 25)],
        "tick() запускает recall.backfill(iid, limit=25) по расписанию через mind.spawn",
    )

    # Тумблеры agi.bg_thoughts=0 и agi.enabled=0
    store.set_setting("agi.bg_thoughts", "0")
    engine._last_thought[iid] = clock.time() - 7200
    bg_off_before = len(llm.bg_calls)
    engine.tick(clock.time())
    await drain(mind)
    check(len(llm.bg_calls) == bg_off_before, "тумблер agi.bg_thoughts=0 отключает фоновые мысли")
    store.set_setting("agi.bg_thoughts", "1")
    store.set_setting("agi.enabled", "0")
    res_off = engine.tick(clock.time())
    check(res_off["enabled"] is False and res_off["spawned"] == [], "рубильник agi.enabled=0 полностью останавливает тик когниции")
    store.set_setting("agi.enabled", "1")

    # ------------------------------------------------------------------
    # 4. GoalManager: жизненный цикл, лимит 5 целей, авто-пауза 72ч, shared, cognition_bias, review & search
    # ------------------------------------------------------------------
    mind, life, engine, store, clock, llm, search, uid, cid, iid = make_env(
        datetime(2026, 11, 7, 13, 0, tzinfo=TZ)
    )
    gm = engine.goals
    t0 = clock.time()

    # Сохраняем исходное состояние life, чтобы проверить отсутствие гонки / мутации
    life_before = copy.deepcopy(store.get_state("instances", iid).get("life"))

    g1 = gm.add(iid, "Собрать четвёртую фотоловушку", domain="project", priority=4,
                bias_act="solder", bias_project="trap4", now=t0)
    row_g1 = store.one("SELECT * FROM goals WHERE id=?", g1)
    check(
        row_g1["status"] == "active" and row_g1["shared"] == 1 and row_g1["notified_progress"] == 0.0,
        "новая активная цель создаётся с shared=1 и notified_progress=0.0 (без спама)",
    )

    # Проверка cognition_bias без касания instances.state["life"]
    st_inst = store.get_state("instances", iid)
    cb = st_inst.get(COGNITION_BIAS_KEY) or {}
    check(
        st_inst.get("life") == life_before
        and cb.get("goal_project") == "trap4"
        and "solder" in (cb.get("goal_bias") or {})
        and 0.5 <= cb["goal_bias"]["solder"]["mult"] <= 2.5
        and abs(cb["goal_bias"]["solder"]["until"] - (t0 + 6 * 3600)) < 1.0,
        "sync_sim_bias пишет только в instances.state['cognition_bias'] ([0.5..2.5], +6ч) и не трогает life",
    )

    # Запрещённое обязательное занятие (sleep/clean) не попадает в bias_act
    g_forb = gm.add(iid, "Выспаться", domain="life", priority=2, bias_act="sleep", now=t0 + 1)
    check(
        "sleep" not in ((store.get_state("instances", iid).get(COGNITION_BIAS_KEY) or {}).get("goal_bias") or {}),
        "обязательные занятия (sleep/clean) не попадают в goal_bias",
    )

    # Прогресс < 0.35 не сбрасывает shared; >= 0.35 сбрасывает shared=0
    gm.set_status(iid, g1, "active", progress=0.2, now=t0 + 10)
    check(store.val("SELECT shared FROM goals WHERE id=?", g1) == 1, "прогресс +0.20 (<0.35) оставляет shared=1")
    gm.set_status(iid, g1, "active", progress=0.4, now=t0 + 20)
    check(store.val("SELECT shared FROM goals WHERE id=?", g1) == 0, "прогресс +0.40 (>=0.35) ставит shared=0")
    # Имитируем отправку инициативы (shared=1, notified_progress=0.4) и дальнейший прогресс
    store.run("UPDATE goals SET shared=1, notified_progress=0.4 WHERE id=?", g1)
    gm.set_status(iid, g1, "active", progress=0.6, now=t0 + 30)
    check(store.val("SELECT shared FROM goals WHERE id=?", g1) == 1, "сдвиг +0.20 от notified_progress оставляет shared=1")
    gm.set_status(iid, g1, "done", now=t0 + 40)
    check(
        store.val("SELECT shared FROM goals WHERE id=?", g1) == 0
        and store.val("SELECT status FROM goals WHERE id=?", g1) == "done"
        and store.val("SELECT progress FROM goals WHERE id=?", g1) == 1.0,
        "завершение цели (status='done') ставит progress=1.0 и shared=0",
    )

    # on_activity_done двигает цель и по dict, и по str
    g_act = gm.add(iid, "Дочитать главу по электронике", domain="project", priority=3,
                   bias_act="study_el", bias_project="book_electronics", now=t0 + 50)
    engine.on_activity_done(iid, {"id": "study_el", "project": "book_electronics"}, {})
    p_after_dict = store.val("SELECT progress FROM goals WHERE id=?", g_act)
    engine.on_activity_done(iid, "study_el", {})
    p_after_str = store.val("SELECT progress FROM goals WHERE id=?", g_act)
    check(
        p_after_dict >= 0.19 and p_after_str > p_after_dict,
        f"on_activity_done принимает и dict, и str и двигает прогресс ({p_after_dict:.2f} -> {p_after_str:.2f})",
    )

    # Жёсткий лимит <= 5 одновременно активных целей (добавление 6-й ставит на паузу самую слабую/старую)
    gm.delete(iid, g_forb)
    gm.delete(iid, g_act)
    g_low = gm.add(iid, "Мелкая старая цель", priority=1, now=t0 + 100)
    g_ids = [g_low]
    for k in range(4):
        g_ids.append(gm.add(iid, f"Важная цель {k}", priority=3 + (k % 2), now=t0 + 200 + k * 10))
    check(len(gm.active(iid, limit=10)) == 5, "ровно 5 активных целей до лимита")
    g_sixth = gm.add(iid, "Шестая свежая цель", priority=4, now=t0 + 300)
    actives_after = gm.active(iid, limit=10)
    check(
        len(actives_after) == 5
        and store.val("SELECT status FROM goals WHERE id=?", g_low) == "paused"
        and any(x["id"] == g_sixth for x in actives_after),
        "при добавлении 6-й активной цели самая низкоприоритетная старая ставится на паузу",
    )

    # Авто-пауза зависших целей (> 72ч без обновлений)
    clock.t = t0 + 73 * 3600
    gm.set_status(iid, g_sixth, "active", progress=0.1, now=clock.time())  # обновили недавно
    paused_n = gm.auto_pause_stale(iid, clock.time())
    actives_stale = gm.active(iid, limit=10)
    check(
        paused_n == 4 and len(actives_stale) == 1 and actives_stale[0]["id"] == g_sixth,
        "auto_pause_stale ставит на паузу активные цели без обновлений > 72 ч",
    )

    # Удаление родительской цели при PRAGMA foreign_keys=ON не падает
    g_child = gm.add(iid, "Подцель", parent_id=g_sixth, now=clock.time())
    check(
        gm.delete(iid, g_sixth) and store.val("SELECT parent_id FROM goals WHERE id=?", g_child) is None,
        "GoalManager.delete FK-безопасно обнуляет parent_id дочерней цели",
    )

    # GoalManager.review() + поисковые шаги любопытства (offline / signal / max_search_day)
    g_cur = gm.add(
        iid, "Разобраться с датчиками влажности", domain="curiosity", priority=3,
        steps=[
            {"kind": "search", "query": "BME280 vs DHT22 точность на морозе", "done": False},
            {"kind": "search", "query": "защита датчика температуры от конденсата", "done": False},
        ],
        now=clock.time(),
    )
    # 1) В офлайне (weather.offline == True) поиск НЕ выполняется
    mind.sim.weather.offline = True
    llm.goal_queue.append("{}")
    rev_off = await gm.review(iid, clock.time())
    check(
        rev_off is not None and rev_off["searches"] == 0 and len(search.queries) == 0,
        "GoalManager.review переносит '{}' и не ищет в офлайне",
    )

    # 2) В зоне без связи (lake -> signal == 'none') поиск НЕ выполняется
    mind.sim.weather.offline = False
    sim_st = mind.sim.get(iid)
    sim_st["act"] = {"id": "traps", "name": "у озера", "start": clock.time() - 60, "end": clock.time() + 600,
                     "place": "lake", "route": [["lake", clock.time() - 60, clock.time() + 600]], "ev": []}
    mind.sim.save(iid, sim_st)
    llm.goal_queue.append("{}")
    rev_nosig = await gm.review(iid, clock.time())
    check(rev_nosig["searches"] == 0 and len(search.queries) == 0, "нет связи (lake) — поиск любопытства не запускается")

    # 3) Дома (room01 -> wifi), онлайн, лимит agi.max_search_day = 1 -> выполняется ровно 1 поиск!
    store.set_setting("agi.max_search_day", "1")
    sim_st["act"] = {"id": "idle", "name": "у окна", "start": clock.time() - 60, "end": clock.time() + 600,
                     "place": "room01", "route": [["room01", clock.time() - 60, clock.time() + 600]], "ev": []}
    mind.sim.save(iid, sim_st)
    llm.goal_queue.append({
        "add": [{"title": "Проверить ночное небо при ясном прогнозе", "domain": "life", "priority": 2, "bias_act": "stars"}],
        "update": [{"id": g_child, "status": "paused"}],
        "focus_project": "trap4",
    })
    rev_ok = await gm.review(iid, clock.time())
    check(
        rev_ok["added"] == 1
        and rev_ok["updated"] == 1
        and rev_ok["searches"] == 1
        and len(search.queries) == 1
        and any(it["slot"] == "curiosity" for it in engine.workspace.snapshot(iid, clock.time())),
        "GoalManager.review применяет add/update, уважает agi.max_search_day=1 и пишет находку в GlobalWorkspace",
    )

    # Устойчивость GoalManager.review к кривым типам полей ("add": "oops", "update": 123)
    llm.goal_queue.append({"add": "не список", "update": 123, "focus_project": ""})
    rev_weird = await gm.review(iid, clock.time())
    check(
        rev_weird is not None and rev_weird["added"] == 0 and rev_weird["updated"] == 0,
        "GoalManager.review устойчив к некорректным типам полей в JSON ответа",
    )

    # ------------------------------------------------------------------
    # 5. Metacognition и BeliefStore: мысли диалога, post-debounce ошибки, ревизия и дедупликация убеждений
    # ------------------------------------------------------------------
    bs = engine.beliefs
    mc = engine.metacog
    now = clock.time()

    # BeliefStore: строгий кламп [0.05, 0.98], нормализованная дедупликация, ревизия
    b1 = bs.add_or_reinforce(iid, "social", "Он не любит длинные объяснения по ночам!", confidence=1.5, about_user_id=uid, now=now)
    b1_dup = bs.add_or_reinforce(iid, "social", "он не любит длинные объяснения по ночам", confidence=0.6, about_user_id=uid, now=now + 5)
    row_b1 = store.one("SELECT * FROM beliefs WHERE id=?", b1)
    check(
        b1 == b1_dup and row_b1["evidence"] == 2 and 0.05 <= row_b1["confidence"] <= 0.98,
        "BeliefStore дедуплицирует нормализованные правила и клампит confidence в [0.05, 0.98]",
    )

    b_low = bs.add_or_reinforce(iid, "chess", "Не отдавать центр в дебюте", confidence=-0.5, now=now)
    check(
        store.val("SELECT confidence FROM beliefs WHERE id=?", b_low) == 0.05,
        "BeliefStore клампит нижнюю границу confidence к 0.05",
    )

    # contradict с replacement_rule -> старое revised + replaced_by=new_id, новое active + replaced_by IS NULL
    b1_new = bs.contradict(iid, b1, delta=0.2, replacement_rule="По ночам он предпочитает короткие реплики, кроме серьёзных тем", now=now + 10)
    old_r = store.one("SELECT * FROM beliefs WHERE id=?", b1)
    new_r = store.one("SELECT * FROM beliefs WHERE id=?", b1_new)
    check(
        b1_new != b1
        and old_r["status"] == "revised" and old_r["replaced_by"] == b1_new
        and new_r["status"] == "active" and new_r["replaced_by"] is None,
        "BeliefStore.contradict(replacement_rule=...) чисто ставит status='revised' и replaced_by=new_id",
    )

    # set_confidence и top_for
    check(
        bs.set_confidence(iid, b_low, 0.77, now=now + 15)
        and abs(store.val("SELECT confidence FROM beliefs WHERE id=?", b_low) - 0.77) < 1e-6,
        "BeliefStore.set_confidence обновляет уверенность",
    )
    chess_top = bs.top_for(iid, domains=["chess"], limit=5)
    check(len(chess_top) == 1 and chess_top[0]["id"] == b_low, "BeliefStore.top_for фильтрует по домену")

    # Metacognition: record_dialogue_thought -> thoughts(kind='dialogue') + pending_expectation
    rep_obj = SimpleNamespace(
        thought="Думаю, он обрадуется идее сыграть партию.",
        decision="reply",
        confidence=0.88,
        uncertainty="не уверена, свободен ли он сегодня",
        expectation="он обрадуется и согласится сыграть в шахматы",
    )
    dtid = mc.record_dialogue_thought(iid, cid, rep_obj, now=now + 20)
    t_row = store.one("SELECT * FROM thoughts WHERE id=?", dtid)
    conv_st = store.get_state("convs", cid)
    check(
        t_row is not None and t_row["kind"] == "dialogue" and abs(t_row["confidence"] - 0.88) < 1e-6
        and conv_st.get("pending_expectation", {}).get("text") == rep_obj.expectation,
        "record_dialogue_thought сохраняет thoughts(kind='dialogue') и convs.state['pending_expectation']",
    )

    # evaluate_turn_outcome: высокая неожиданность (>=0.65) -> prediction_error + GlobalWorkspace + очистка pending_expectation
    ev_high = mc.evaluate_turn_outcome(
        iid, cid, ["нет, не хочу сегодня", "я вообще устал, отстань с шахматами"], now=now + 60
    )
    check(
        ev_high is not None
        and ev_high["surprise"] >= 0.65
        and ev_high["error_id"] is not None
        and store.get_state("convs", cid).get("pending_expectation") is None
        and any(it["slot"] == "error" for it in engine.workspace.snapshot(iid, now + 60)),
        f"evaluate_turn_outcome ловит высокую неожиданность ({ev_high['surprise']:.2f}), чистит ожидание и пишет ошибку в GlobalWorkspace",
    )

    # evaluate_turn_outcome: совпавшее ожидание -> без ошибки, pending_expectation очищен
    mc.record_dialogue_thought(iid, cid, rep_obj, now=now + 100)
    ev_low = mc.evaluate_turn_outcome(iid, cid, ["давай, с радостью сыграем в шахматы!"], now=now + 130)
    check(
        ev_low is not None and ev_low["surprise"] < 0.65 and ev_low["error_id"] is None
        and store.get_state("convs", cid).get("pending_expectation") is None,
        f"evaluate_turn_outcome не создаёт ложную ошибку при совпавшем ожидании ({ev_low['surprise']:.2f})",
    )

    # record_error с lesson_text и при повторных ошибках в одном домене
    err_explicit = mc.record_error(
        iid, "mc", expected="соберу дерево рядом", actual="крипер сорвал добычу",
        surprise=0.75, lesson_text="В Minecraft перед рубкой проверять спину на криперов", now=now + 150,
    )
    lesson_id = store.val("SELECT lesson_id FROM prediction_errors WHERE id=?", err_explicit)
    check(
        lesson_id is not None and store.val("SELECT domain FROM beliefs WHERE id=?", lesson_id) == "mc",
        "record_error с lesson_text создаёт убеждение и связывает lesson_id",
    )
    # Повторные ошибки в домене tricky без lesson_text -> авто-урок со 2-й ошибки
    e_tr1 = mc.record_error(iid, "tricky", "удержу перевес", "башня упала", surprise=0.7, now=now + 160)
    e_tr2 = mc.record_error(iid, "tricky", "быстро дострою", "перевернули в финале", surprise=0.8, now=now + 170)
    check(
        store.val("SELECT lesson_id FROM prediction_errors WHERE id=?", e_tr1) is None
        and store.val("SELECT lesson_id FROM prediction_errors WHERE id=?", e_tr2) is not None,
        "повторные ошибки предсказания в одном домене автоматически создают убеждение в BeliefStore",
    )

    # FK-безопасное удаление убеждения, на которое ссылаются prediction_errors.lesson_id и beliefs.replaced_by
    check(
        bs.delete(iid, lesson_id)
        and store.val("SELECT lesson_id FROM prediction_errors WHERE id=?", err_explicit) is None,
        "BeliefStore.delete FK-безопасно обнуляет prediction_errors.lesson_id",
    )

    # Структурные инварианты Audit для таблицы beliefs
    bad_conf = store.val("SELECT COUNT(*) FROM beliefs WHERE confidence < 0 OR confidence > 1")
    bad_active_rep = store.val("SELECT COUNT(*) FROM beliefs WHERE status='active' AND replaced_by IS NOT NULL")
    bad_fk = store.val(
        "SELECT COUNT(*) FROM beliefs b WHERE b.replaced_by IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM beliefs b2 WHERE b2.id=b.replaced_by)"
    )
    active_norms = [
        r["rule"].lower() for r in store.all("SELECT rule FROM beliefs WHERE instance_id=? AND status='active'", iid)
    ]
    check(
        bad_conf == 0 and bad_active_rep == 0 and bad_fk == 0 and len(active_norms) == len(set(active_norms)),
        "таблица beliefs проходит все структурные инварианты Audit",
    )

    # ------------------------------------------------------------------
    # 6. FK-безопасность Identity.redeem() при наличии всех когнитивных таблиц
    # ------------------------------------------------------------------
    uid_alt = mind.ident.user_for("discord", "777", "ВторойАкк")
    cid_alt = mind.ident.dm_conv(uid_alt)
    iid_alt = mind.ident.instance_for(uid_alt)
    t_r = clock.time()

    # Заполняем все новые таблицы у второго инстанса + перекрёстную ссылку about_user_id в основном
    engine.workspace.put(iid_alt, "thought", "t1", "мысль второго инстанса", 0.7, now=t_r)
    gp = engine.goals.add(iid_alt, "Родительская цель", now=t_r)
    engine.goals.add(iid_alt, "Дочерняя цель", parent_id=gp, now=t_r)
    ba1 = engine.beliefs.add_or_reinforce(iid_alt, "social", "Старое правило", about_user_id=uid_alt, now=t_r)
    engine.beliefs.contradict(iid_alt, ba1, replacement_rule="Новое правило", now=t_r + 1)
    engine.metacog.record_error(iid_alt, "social", "ожидал А", "вышло Б", lesson_text="Урок второго", about_user_id=uid_alt, now=t_r + 2)
    store.run(
        "INSERT INTO thoughts(instance_id, conv_id, kind, trigger, text, salience, shared, ts) VALUES(?,?,?,?,?,?,?,?)",
        iid_alt, cid_alt, "bg", "tick", "фоновая мысль второго", 0.5, 2, t_r,
    )
    store.run(
        "INSERT INTO embeddings(src_table, src_id, instance_id, model, dim, vec, text_hash, ts) VALUES(?,?,?,?,?,?,?,?)",
        "beliefs", ba1, iid_alt, "local:ngram256", 4, b"\x00" * 16, "abc", t_r,
    )
    # Убеждение в основном инстансе, ссылающееся на uid_alt
    b_cross = engine.beliefs.add_or_reinforce(iid, "social", "Кросс-убеждение про второго пользователя", about_user_id=uid_alt, now=t_r)

    code = mind.ident.new_link_code(uid)
    redeemed_target = mind.ident.redeem(code, uid_alt)
    check(
        redeemed_target == uid
        and store.val("SELECT COUNT(*) FROM instances WHERE id=?", iid_alt) == 0
        and store.val("SELECT COUNT(*) FROM beliefs WHERE instance_id=?", iid_alt) == 0
        and store.val("SELECT COUNT(*) FROM prediction_errors WHERE instance_id=?", iid_alt) == 0
        and store.val("SELECT about_user_id FROM beliefs WHERE id=?", b_cross) == uid,
        "Identity.redeem() FK-безопасно очищает старый инстанс и переносит beliefs.about_user_id на target",
    )

    # ------------------------------------------------------------------
    # 7. Wave B: study_step в CognitiveEngine.tick(), sleep-gating, reflect routing и SkillLibrary в McGoalExecutor
    # ------------------------------------------------------------------
    mind_s, life_s, eng_s, st_s, clk_s, llm_s, srch_s, uid_s, cid_s, iid_s = make_env(
        datetime(2026, 11, 7, 13, 0, tzinfo=TZ)
    )
    # 7a. _last_study инициализируется от clock.time() -> короткий тик не запускает study_step
    check(
        eng_s._last_study.get(iid_s, 0) >= clk_s.time() - 1.0,
        "CognitiveEngine._last_study инициализируется текущим clock.time(), а не 0",
    )
    eng_s.learning.learn_concept(
        iid_s, "Фильтр нижних частот", summary="Срезает ВЧ-помехи", domain="tech",
        gaps=["формула частоты среза"], now=clk_s.time(),
    )
    clk_s.advance(60)
    res_short = eng_s.tick(clk_s.time())
    await drain(mind_s)
    check(("study", iid_s) not in res_short["spawned"] and len(llm_s.study_calls) == 0,
          "короткий тик не запускает неожиданный smart-запрос study_step")

    # 7b. Ворота сна полностью блокируют study_step ночью (02:30)
    clk_s.t = datetime(2026, 11, 8, 2, 30, tzinfo=TZ).timestamp()
    mind_s.sim.step(iid_s)
    await drain(mind_s)
    eng_s._last_study[iid_s] = clk_s.time() - 10 * 3600
    res_sleep = eng_s.tick(clk_s.time())
    await drain(mind_s)
    check(
        mind_s.sim.asleep(iid_s) and ("study", iid_s) not in res_sleep["spawned"] and len(llm_s.study_calls) == 0,
        "ворота сна блокируют автономный study_step во время sleep",
    )

    # 7c. Днём после study_min: активный чат блокирует, без чата запускается study_step и соблюдается max_study_day
    clk_s.t = datetime(2026, 11, 8, 12, 0, tzinfo=TZ).timestamp()
    mind_s.sim.step(iid_s)
    await drain(mind_s)
    eng_s._last_thought[iid_s] = clk_s.time()
    eng_s._last_goal_review[iid_s] = clk_s.time()
    eng_s._last_backfill[iid_s] = clk_s.time()
    eng_s._last_study[iid_s] = clk_s.time() - 3 * 3600
    mind_s.patch_conv(cid_s, last_bot_ts=clk_s.time() - 20)
    res_chat = eng_s.tick(clk_s.time())
    await drain(mind_s)
    check(("study", iid_s) not in res_chat["spawned"], "активный чат блокирует автономный study_step")

    mind_s.patch_conv(cid_s, last_bot_ts=clk_s.time() - 600)
    llm_s.study_queue.append({
        "summary": "ФНЧ на RC-цепочке имеет частоту среза f = 1 / (2*pi*R*C).",
        "closed_gaps": ["формула частоты среза"],
        "new_gaps": [],
        "recall_quality": 5,
        "links": [],
        "hypothesis": {"statement": "Удвоение ёмкости C вдвое снизит частоту среза ФНЧ", "prediction": "ВЧ ослабнет раньше"},
        "workspace_note": "закрыла пробел по частоте среза RC-фильтра",
    })
    res_st = eng_s.tick(clk_s.time())
    await drain(mind_s)
    check(
        ("study", iid_s) in res_st["spawned"]
        and len(llm_s.study_calls) == 1
        and st_s.val("SELECT COUNT(*) FROM thoughts WHERE instance_id=? AND kind='study'", iid_s) == 1
        and st_s.val("SELECT COUNT(*) FROM hypotheses WHERE instance_id=? AND status='open'", iid_s) >= 1,
        "tick() днём спавнит learning.study_step, обновляет SM-2 и пишет thought(kind='study')",
    )

    # Дневной лимит и тумблер agi.learning
    st_s.set_setting("agi.max_study_day", "1")
    eng_s._last_study[iid_s] = clk_s.time() - 4 * 3600
    res_cap = eng_s.tick(clk_s.time())
    await drain(mind_s)
    check(("study", iid_s) not in res_cap["spawned"], "дневной лимит agi.max_study_day блокирует лишний study_step")
    st_s.set_setting("agi.max_study_day", "3")
    st_s.set_setting("agi.learning", "0")
    res_off_l = eng_s.tick(clk_s.time())
    await drain(mind_s)
    check(("study", iid_s) not in res_off_l["spawned"], "тумблер agi.learning=0 отключает автономный study_step")
    st_s.set_setting("agi.learning", "1")

    # 7d. Keeper._reflect() маршрутизирует concepts_learned, user_mental_model и hypotheses в когницию
    mind_s.add_message(cid_s, "user", "кстати, транзистор в ключевом режиме почти не греется", "telegram", "111", "m1", uid_s, "Алекс")
    mind_s.add_message(cid_s, "assistant", "ого, запомню!", "telegram", "111", "m2")
    mind_s.patch_conv(cid_s, since_reflect=6)
    llm_s.reflect_queue.append({
        "summary": "Обсудили ключевой режим транзистора, он был уставшим после работы.",
        "mood": "спокойная",
        "facts": [],
        "loops": [],
        "people": {},
        "concepts_learned": [
            {"name": "Транзистор", "domain": "tech", "summary": "В ключевом режиме рассеивает минимум тепла", "gaps": ["расчёт базового резистора"]},
            {"name": "Фильтр нижних частот", "domain": "tech", "misconception": "не вносит фазовый сдвиг", "correction": "RC-фильтр даёт фазовый сдвиг до 90 градусов"},
        ],
        "user_mental_model": {
            "mood": "tired",
            "needs": "спокойная беседа без сложных вопросов",
            "style_note": "ценит технические детали кратко",
            "shared_topic": "схемотехника и пайка",
        },
        "hypotheses": [
            {"statement": "Короткие схемы с примерами помогают ему быстрее отдохнуть", "prediction": "ответит теплее", "domain": "social"},
        ],
    })
    await mind_s.memory.reflect(cid_s)
    mm_s = eng_s.tom.get(iid_s, uid_s, now=clk_s.time())
    check(
        st_s.val("SELECT COUNT(*) FROM concepts WHERE instance_id=? AND name='Транзистор'", iid_s) == 1
        and st_s.val("SELECT lapses FROM concepts WHERE instance_id=? AND name='Фильтр нижних частот'", iid_s) >= 1
        and mm_s["inferred_mood"] == "tired"
        and "схемотехника и пайка" in mm_s["shared_context"]
        and st_s.val("SELECT COUNT(*) FROM hypotheses WHERE instance_id=? AND domain='social'", iid_s) >= 1,
        "Keeper._reflect() чисто направил concepts_learned (вкл. correction), user_mental_model (вкл. shared_topic) и hypotheses",
    )

    # 7e. McGoalExecutor <-> SkillLibrary: render_for_planner перед шагом и distill_from_trace / record_outcome после плана
    from pur.cognition.mc_planner import McGoalExecutor

    class MiniMC:
        in_world = True
        _handling_event = False
        last_events: list[dict] = []
        state = {"hp": 20, "food": 20}

        def can_deliver(self):
            return True

        def describe_status(self):
            return "в лесу, HP 20/20"

        def log_milestone(self, text, significance=1):
            return False

        async def send_skill(self, skill, params=None, timeout=10.0):
            return {"ok": True, "status": "done", "summary": f"выполнен {skill}", "obs": {}}

        async def cancel_skill(self):
            return True

    class MiniPlanLLM:
        def __init__(self, answers):
            self.answers = list(answers)
            self.prompts: list[str] = []

        async def chat(self, role, messages, **kw):
            self.prompts.append(messages[-1]["content"])
            return json.dumps(self.answers.pop(0), ensure_ascii=False)

    mini_mc = MiniMC()
    plan_llm_ok = MiniPlanLLM([
        {"done": False, "abort": False, "skill": "gather_block", "params": {"block": "oak_log", "count": 4}, "expected": "добыть 4 дуба"},
        {"done": False, "abort": False, "skill": "craft_item", "params": {"item": "crafting_table"}, "expected": "скрафтить верстак"},
        {"done": True, "abort": False, "summary": "верстак готов", "skill": "", "params": {}},
    ])
    mc_exec = McGoalExecutor(mind=mind_s, store=st_s, llm=plan_llm_ok, clock=clk_s, mc=mini_mc)
    r_ok = await mc_exec.run_goal(cid_s, iid_s, "Собрать дерево и сделать верстак")
    sk_rows = eng_s.skills.list_all(iid_s, domain="mc")
    check(
        r_ok["ok"] and len(sk_rows) == 1 and sk_rows[0]["success_count"] == 1 and len(sk_rows[0]["steps"]) == 2,
        "McGoalExecutor после успешной цели дистиллировал многошаговый playbook в SkillLibrary",
    )

    # Второй запуск похожей цели: playbook попадает в промпт планировщика, а провал снижает mastery!
    m_before_fail = sk_rows[0]["mastery"]
    plan_llm_fail = MiniPlanLLM([
        {"done": False, "abort": False, "skill": "gather_block", "params": {"block": "oak_log", "count": 4}, "expected": "дуб"},
        {"done": False, "abort": True, "summary": "темно и опасно", "skill": "", "params": {}},
    ])
    mc_exec2 = McGoalExecutor(mind=mind_s, store=st_s, llm=plan_llm_fail, clock=clk_s, mc=mini_mc)
    r_fail = await mc_exec2.run_goal(cid_s, iid_s, "Собрать дерево и сделать верстак")
    m_after_fail = st_s.val("SELECT mastery FROM skills WHERE id=?", sk_rows[0]["id"])
    check(
        not r_fail["ok"]
        and any("ПРОВЕРЕННЫЕ ПРИЁМЫ" in pr and "gather_block" in pr for pr in plan_llm_fail.prompts)
        and m_after_fail < m_before_fail,
        f"McGoalExecutor подставил playbook в промпт и снизил mastery при провале ({m_before_fail:.3f} -> {m_after_fail:.3f})",
    )

    # ------------------------------------------------------------------
    # 8. Wave 3: Creative & Decay в tick(), Auto-Budget (#12), Reflect (affect/interests/claims), Consolidate (diag+chapter), MC Counterfactual
    # ------------------------------------------------------------------
    # 8a. _last_creative и _last_decay инициализируются clock.time(), НЕ 0
    mind_w, life_w, eng_w, st_w, clk_w, llm_w, srch_w, uid_w, cid_w, iid_w = make_env(
        datetime(2026, 11, 10, 14, 0, tzinfo=TZ)
    )
    check(
        eng_w._last_creative.get(iid_w, 0) >= clk_w.time() - 1.0
        and eng_w._last_decay.get(iid_w, 0) >= clk_w.time() - 1.0,
        "CognitiveEngine._last_creative и _last_decay инициализируются текущим clock.time(), а не 0",
    )

    # 8b. Auto-budget scaling (#12): 503 всплеск снижает budget_scale -> масштабирует интервалы tick() в 1/scale раз!
    t_b = clk_w.time()
    for k in range(5):
        st_w.run(
            "INSERT INTO llm_calls(ts, role, model, provider, ok, latency, ptok, ctok, err) VALUES(?,?,?,?,?,?,?,?,?)",
            t_b - 60 * (k + 1), "smart", "flaky-model", "main", 0, 2.0, 100, 0, "HTTP 503 Service Unavailable",
        )
    diag_rep = eng_w.diagnostics.run_daily(iid_w, mind_w, now=t_b)
    scale_low = eng_w.diagnostics.current_budget_scale(iid_w)
    check(
        scale_low <= 0.35 and "flaky-model" in diag_rep["problem_models"],
        f"SelfDiagnostics выявил 503-всплеск и снизил budget_scale={scale_low:.2f} (problem_models={diag_rep['problem_models']})",
    )

    # Ставим базовые таймеры ровно на 1x интервал назад — при scale=0.25..0.35 тик НЕ должен запускать фоновые smart-вызовы!
    eng_w._last_thought[iid_w] = t_b - 35 * 60.0        # > 30 мин, но < 30 / 0.25 = 120 мин
    eng_w._last_goal_review[iid_w] = t_b - 190 * 60.0   # > 180 мин, но < 180 / 0.25 = 720 мин
    eng_w._last_study[iid_w] = t_b - 130 * 60.0         # > 120 мин, но < 120 / 0.25 = 480 мин
    eng_w._last_creative[iid_w] = t_b - 250 * 60.0      # > 240 мин, но < 240 / 0.25 = 960 мин
    eng_w._last_backfill[iid_w] = t_b
    eng_w.learning.learn_concept(iid_w, "Катушка", summary="Индуктивность", domain="tech", gaps=["добротность"], now=t_b)
    res_throttled = eng_w.tick(t_b)
    await drain(mind_w)
    check(
        not any(kind in ("think", "goals", "study", "creative") for kind, _ in res_throttled["spawned"])
        and len(llm_w.calls) == 0,
        f"auto-budget (scale={scale_low:.2f}) притормозил фоновые вызовы (spawned={res_throttled['spawned']})",
    )

    # Выключаем agi.auto_budget=0 -> scale становится 1.0, и creative запускается сразу!
    st_w.set_setting("agi.auto_budget", "0")
    eng_w._last_thought[iid_w] = t_b
    eng_w._last_goal_review[iid_w] = t_b
    eng_w._last_study[iid_w] = t_b
    llm_w.creative_queue.append({
        "title": "Заметки о звёздном небе",
        "kind": "note",
        "step_done": 0,
        "artifact_append": "Сегодня Орион особенно чётко виден над кромкой леса.",
        "finished": False,
        "new_steps": ["добавить карту созвездий"],
        "workspace_note": "начала заметку о звёздном небе",
    })
    res_unthrottled = eng_w.tick(t_b)
    await drain(mind_w)
    st_w.set_setting("agi.auto_budget", "1")
    check(
        ("creative", iid_w) in res_unthrottled["spawned"]
        and len(llm_w.creative_calls) == 1
        and st_w.val("SELECT COUNT(*) FROM creative_projects WHERE instance_id=?", iid_w) == 1,
        "при agi.auto_budget=0 (scale=1.0) tick() запускает CreativeStudio.advance_project",
    )

    # Ворота сна блокируют creative; периодическое O(1)-затухание (раз в 6 ч) ослабляет старые аффекты и интересы
    tag_old = eng_w.affect.tag(iid_w, "topic", "старая тема", label="старая тема", valence=0.7, arousal=0.4, now=t_b - 14 * 86400)
    int_old = eng_w.narrative.touch_interest(iid_w, "Старое хобби", delta=0.3, origin="chat", now=t_b - 6 * 86400)
    s_before_d = st_w.val("SELECT strength FROM affective_tags WHERE id=?", tag_old)
    w_before_d = st_w.val("SELECT weight FROM interests WHERE id=?", int_old)
    clk_w.t = datetime(2026, 11, 11, 2, 30, tzinfo=TZ).timestamp()
    mind_w.sim.step(iid_w)
    await drain(mind_w)
    eng_w._last_decay[iid_w] = clk_w.time() - 7 * 3600
    eng_w._last_creative[iid_w] = clk_w.time() - 48 * 3600
    res_slp_cr = eng_w.tick(clk_w.time())
    await drain(mind_w)
    s_after_d = st_w.val("SELECT strength FROM affective_tags WHERE id=?", tag_old)
    w_after_d = st_w.val("SELECT weight FROM interests WHERE id=?", int_old)
    check(
        mind_w.sim.asleep(iid_w)
        and ("creative", iid_w) not in res_slp_cr["spawned"]
        and s_after_d < s_before_d
        and w_after_d < w_before_d,
        f"tick() во сне блокирует creative, но выполняет O(1)-затухание affect ({s_before_d:.3f}->{s_after_d:.3f}) и interests ({w_before_d:.3f}->{w_after_d:.3f})",
    )

    # 8c. Keeper._reflect() маршрутизирует affect, interests и claims (с уважением к тумблерам и safe no-op без cognition)
    mind_w.add_message(cid_w, "user", "люблю старые телескопы, а на Луне вроде есть атмосфера", "telegram", "111", "m10", uid_w, "Алекс")
    mind_w.add_message(cid_w, "assistant", "ого, телескопы классные, а про Луну сомневаюсь", "telegram", "111", "m11")
    mind_w.patch_conv(cid_w, since_reflect=6)
    llm_w.reflect_queue.append({
        "summary": "Поговорили про телескопы и Луну.",
        "mood": "любопытная",
        "facts": [],
        "loops": [],
        "people": {},
        "affect": [{"target": "телескопы", "valence": 0.75, "arousal": 0.5, "note": "вызывают вдохновение"}],
        "interests": ["Оптические телескопы", "Лунные кратеры"],
        "claims": [{"claim": "На Луне есть плотная атмосфера", "source": "user_claim"}],
    })
    await mind_w.memory.reflect(cid_w)
    check(
        st_w.val("SELECT COUNT(*) FROM affective_tags WHERE instance_id=? AND target_key='телескопы'", iid_w) == 1
        and st_w.val("SELECT COUNT(*) FROM interests WHERE instance_id=? AND topic='Оптические телескопы'", iid_w) == 1
        and st_w.val("SELECT COUNT(*) FROM epistemic_claims WHERE instance_id=? AND claim LIKE '%Луне%'", iid_w) == 1,
        "Keeper._reflect() чисто направил affect, interests и claims без лишних LLM-вызовов",
    )

    # 8d. Keeper.consolidate() запускает diagnostics.run_daily и еженедельный narrative.consolidate_chapter (не чаще раза в 7 дн.)
    t_c1 = clk_w.time()
    st_w.run(
        "INSERT INTO diary(instance_id, conv_id, kind, day, text, ts) VALUES(?,?,?,?,?,?)",
        iid_w, None, "day", "2026-11-11", "Сегодня разбиралась с телескопами и паяла схему датчика.", t_c1 - 3600,
    )
    llm_w.cons_queue.append({
        "episode": "Спокойный день с оптикой и электроникой; настроение к вечеру ровное и тёплое.",
        "beliefs_add": [], "beliefs_update": [], "goal_seeds": [],
    })
    llm_w.chapter_queue.append({
        "title": "Неделя оптики и новых наблюдений",
        "summary": "Увлеклась телескопами, настроила заметки по звёздному небу и стала спокойнее проверять сомнительные факты.",
        "themes": ["телескопы", "наблюдения"],
        "growth_notes": "Стала чаще проверять утверждения перед выводами.",
    })
    ok_c1 = await mind_w.memory.consolidate(iid_w, t_c1 - 86400)
    ch_count_1 = st_w.val("SELECT COUNT(*) FROM life_chapters WHERE instance_id=?", iid_w)
    diag_count_1 = st_w.val("SELECT COUNT(*) FROM diagnostics_log WHERE instance_id=?", iid_w)

    # Через 2 дня (< 7 дней): consolidate обновит diagnostics_log, но НЕ создаст новую главу!
    clk_w.advance(2 * 86400)
    t_c2 = clk_w.time()
    st_w.run(
        "INSERT INTO diary(instance_id, conv_id, kind, day, text, ts) VALUES(?,?,?,?,?,?)",
        iid_w, None, "day", "2026-11-13", "Второй день спокойно паяла корпус и читала справочник.", t_c2 - 3600,
    )
    llm_w.cons_queue.append({
        "episode": "Второй спокойный день: закончила корпус и проверила датчики перед сном.",
        "beliefs_add": [], "beliefs_update": [], "goal_seeds": [],
    })
    llm_w.chapter_queue.append({
        "title": "Не должна создаться через 2 дня",
        "summary": "Эта глава не должна появиться раньше 7 дней.",
        "themes": ["тест"], "growth_notes": "",
    })
    ok_c2 = await mind_w.memory.consolidate(iid_w, t_c2 - 86400)
    ch_count_2 = st_w.val("SELECT COUNT(*) FROM life_chapters WHERE instance_id=?", iid_w)
    check(
        ok_c1 and ok_c2 and ch_count_1 == 1 and ch_count_2 == 1 and diag_count_1 >= 1 and len(llm_w.chapter_calls) == 1,
        f"Keeper.consolidate() запустил SelfDiagnostics и создал главу 1 раз за неделю (chapters={ch_count_1}->{ch_count_2})",
    )

    # 8e. McGoalExecutor + CounterfactualSimulator: при угрозе и нарушении MC-убеждения добавляет предостережение в следующий шаг (0 LLM!)
    class RiskyMC:
        in_world = True
        _handling_event = False
        last_events: list[dict] = [{"kind": "threat", "summary": "крипер в 4 метрах"}]
        state = {"hp": 6, "food": 12, "threat_dist": 4.0, "threats": ["creeper (4м)"]}

        def can_deliver(self):
            return True

        def describe_status(self):
            return "в пещере, HP 6/20, рядом крипер"

        def log_milestone(self, text, significance=1):
            return False

        async def send_skill(self, skill, params=None, timeout=10.0):
            return {"ok": True, "status": "done", "summary": f"выполнен {skill}", "obs": {}}

        async def cancel_skill(self):
            return True

    eng_w.beliefs.add_or_reinforce(
        iid_w, "mc", "Никогда не копать и не рубить руду рядом с крипером при низком здоровье",
        confidence=0.95, now=clk_w.time(),
    )
    eng_w.metacog.record_error(
        iid_w, "mc", expected="продолжить напролом gather_block руду",
        actual="крипер взорвался при добыче руды", surprise=0.9, now=clk_w.time(),
    )
    risk_llm = MiniPlanLLM([
        {"done": False, "abort": False, "skill": "gather_block", "params": {"block": "iron_ore", "count": 2}, "expected": "добыть руду рядом с крипером"},
        {"done": True, "abort": False, "summary": "отступила вовремя", "skill": "", "params": {}},
    ])
    mc_cf_exec = McGoalExecutor(mind=mind_w, store=st_w, llm=risk_llm, clock=clk_w, mc=RiskyMC())
    r_cf = await mc_cf_exec.run_goal(cid_w, iid_w, "добыть железную руду")
    check(
        r_cf["ok"] and len(risk_llm.prompts) == 2
        and ("МЫСЛЕННАЯ ПРОВЕРКА" in risk_llm.prompts[1] or "ОСТОРОЖНО" in risk_llm.prompts[1]),
        "McGoalExecutor при высоком риске (Counterfactual) передал детерминированное предостережение в следующий шаг",
    )

    # 8f. Deep Cognition Wave 3: EventBus цепочки реакций, Reflect events, Consolidate (prospective + weekly calibration + no-vault-disk)
    t_eb = clk_w.time()
    b_eb_id = eng_w.beliefs.add_or_reinforce(
        iid_w, "tech", "Диод Шоттки всегда имеет огромное прямое падение напряжения", confidence=0.80, now=t_eb,
    )
    c_eb_before = st_w.val("SELECT confidence FROM beliefs WHERE id=?", b_eb_id)
    ev_corr = eng_w.event_bus.emit(
        iid_w,
        "concept_corrected",
        {
            "topic": "Диод Шоттки",
            "domain": "tech",
            "misconception": "Диод Шоттки всегда имеет огромное прямое падение напряжения",
            "correction": "Диод Шоттки отличается малым прямым падением напряжения около 0.2-0.4 В",
        },
        source="test",
        now=t_eb,
    )
    check(
        "engine.concept_corrected" in (ev_corr.get("handled_by") or [])
        and st_w.val("SELECT confidence FROM beliefs WHERE id=?", b_eb_id) < c_eb_before
        and st_w.val("SELECT COUNT(*) FROM epistemic_claims WHERE instance_id=? AND source_kind='user_claim' AND claim LIKE '%Шоттки%'", iid_w) >= 1
        and st_w.val("SELECT COUNT(*) FROM hypotheses WHERE instance_id=? AND statement LIKE '%Шоттки%'", iid_w) >= 1
        and st_w.val("SELECT COUNT(*) FROM affective_tags WHERE instance_id=? AND target_key='диод шоттки'", iid_w) >= 1
        and any("Шоттки" in it["content"] for it in eng_w.workspace.snapshot(iid_w, t_eb)),
        "EventBus[concept_corrected] запустил полную кросс-модульную цепочку (Belief + Epistemic + Hypothesis + Affect + Workspace)",
    )

    # interest_peak (с совпадающим понятием и <2 активных проектов -> вдохновение в GlobalWorkspace)
    eng_w.learning.learn_concept(iid_w, "Квантовые точки", summary="Полупроводниковые нанокристаллы", domain="science", now=t_eb)
    eng_w.event_bus.emit(iid_w, "interest_peak", {"topic": "Квантовые точки", "weight": 0.88}, source="test", now=t_eb)
    # research_done, doc_ingested, hypothesis_refuted, creative_done
    eng_w.event_bus.emit(
        iid_w, "research_done",
        {"session_id": 77, "topic": "Солнечные панели", "summary": "КПД кремниевых элементов около 20%"},
        source="research", now=t_eb,
    )
    eng_w.event_bus.emit(
        iid_w, "doc_ingested",
        {"doc_id": 88, "title": "Спектроскопия звёзд", "concepts_extracted": ["Спектр"]},
        source="ingestion", now=t_eb,
    )
    eng_w.event_bus.emit(
        iid_w, "hypothesis_refuted",
        {"hyp_id": 99, "domain": "tech", "statement": "Ток утечки не зависит от температуры", "actual_note": "растёт с нагревом"},
        source="reasoning", now=t_eb,
    )
    eng_w.event_bus.emit(
        iid_w, "creative_done",
        {"project_id": 55, "title": "Этюд о зимнем небе", "inspiration": "Астрофотография"},
        source="creative", now=t_eb,
    )
    ws_eb_texts = [it["content"] for it in eng_w.workspace.snapshot(iid_w, t_eb)]
    check(
        any("Квантовые точки" in t for t in ws_eb_texts)
        and any("Солнечные панели" in t for t in ws_eb_texts)
        and any("Спектроскопия" in t for t in ws_eb_texts)
        and any("Ток утечки" in t for t in ws_eb_texts)
        and any("Этюд о зимнем небе" in t for t in ws_eb_texts)
        and st_w.val("SELECT COUNT(*) FROM interests WHERE instance_id=? AND topic='Солнечные панели'", iid_w) == 1
        and st_w.val("SELECT COUNT(*) FROM interests WHERE instance_id=? AND topic='Спектроскопия звёзд'", iid_w) == 1
        and st_w.val("SELECT COUNT(*) FROM interests WHERE instance_id=? AND topic='Астрофотография'", iid_w) == 1,
        "EventBus цепочки (interest_peak, research_done, doc_ingested, hypothesis_refuted, creative_done) обновили Narrative, Affect и Workspace",
    )

    # Keeper.consolidate() из теста 8d уже вызвал prospective.detect_rhythms + calibration.calibrate (1 раз за 7 дн.) и НЕ писал data/vault!
    prosp_n_w = st_w.val("SELECT COUNT(*) FROM prospective_items WHERE instance_id=?", iid_w)
    cal_n_w = st_w.val("SELECT COUNT(*) FROM style_calibration WHERE instance_id=?", iid_w)
    check(
        prosp_n_w >= 1 and cal_n_w == 1 and len(llm_w.cal_calls) == 1,
        f"Keeper.consolidate() выполнил prospective.detect_rhythms ({prosp_n_w}) и недельную calibration ({cal_n_w}, llm={len(llm_w.cal_calls)})",
    )

    # ------------------------------------------------------------------
    # 9. CognitiveEngine.snapshot(iid)
    # ------------------------------------------------------------------
    snap = eng_w.snapshot(iid_w)
    dumped = json.dumps(snap, ensure_ascii=False)
    required_keys = {
        "enabled", "workspace", "goals", "thoughts", "beliefs",
        "prediction_errors", "concepts", "learning_stats", "skills",
        "mental_models", "hypotheses",
        "affective_tags", "chapters", "interests", "epistemic_claims",
        "creative_projects", "social_graph", "diagnostics", "budget_scale",
        "event_bus", "research", "prospective", "calibration",
        "ingested_docs", "vault", "tools",
        "toggles", "config", "bounds", "counters",
    }
    required_deep_counters = {
        "events_total", "research_sessions", "research_today", "max_research_day",
        "prospective_items", "active_prospective", "calibration_version",
        "ingested_docs", "vault_tracked", "tools_enabled", "tools_total",
    }
    check(
        required_keys.issubset(snap.keys())
        and required_deep_counters.issubset(snap["counters"].keys())
        and all(k in snap["toggles"] for k in AGI_TOGGLES)
        and all(k in snap["config"] for k in MIND_CONFIG_BOUNDS)
        and all(k in snap["bounds"] for k in MIND_CONFIG_BOUNDS)
        and len(snap["affective_tags"]) >= 1
        and len(snap["chapters"]) >= 1
        and len(snap["interests"]) >= 1
        and len(snap["epistemic_claims"]) >= 1
        and len(snap["creative_projects"]) >= 1
        and isinstance(snap["social_graph"], dict) and "edges" in snap["social_graph"]
        and isinstance(snap["diagnostics"], dict) and "latest" in snap["diagnostics"] and "timeline" in snap["diagnostics"]
        and isinstance(snap["event_bus"], dict) and len(snap["event_bus"]["recent"]) >= 5 and snap["event_bus"]["stats"]["total"] >= 5
        and isinstance(snap["research"], list)
        and isinstance(snap["prospective"], list) and len(snap["prospective"]) >= 1
        and isinstance(snap["calibration"], dict) and snap["calibration"]["current"]["version"] >= 1
        and isinstance(snap["ingested_docs"], list)
        and isinstance(snap["vault"], dict) and "tracked_files" in snap["vault"]
        and isinstance(snap["tools"], list) and len(snap["tools"]) >= 7
        and 0.25 <= float(snap["budget_scale"]) <= 1.0
        and len(dumped) > 200,
        "CognitiveEngine.snapshot(iid) возвращает все расширенные и глубокие поля (вкл. event_bus, research, prospective, calibration, ingested_docs, vault, tools) и JSON-сериализуемо",
    )

    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
