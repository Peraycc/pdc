"""Автотесты AGI и когнитивных навыков PUR (Wave A: LearningEngine, SkillLibrary, TheoryOfMind, ReasoningEngine).

    python tests/test_agi_skills.py
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import random
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.update(
    OWNER_TG="111", OWNER_DISCORD="222",
    TG_ALLOWED_IDS="111", DISCORD_ALLOWED_IDS="222",
    TG_ADMIN_IDS="111", DISCORD_ADMIN_IDS="222",
    FAST_MODE="0", LLM_API_KEY="x",
)

# Проверка отсутствия циклических импортов (lazy PEP 562 в pur.cognition)
from pur import prompts  # noqa: E402
from pur.app import build  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.cognition import (  # noqa: E402
    AGI_TOGGLES,
    MIND_CONFIG_BOUNDS,
    BeliefStore,
    CognitiveEngine,
    GlobalWorkspace,
    LearningEngine,
    LearningEngineProto,
    Metacognition,
    ReasoningEngine,
    ReasoningEngineProto,
    SkillLibrary,
    SkillLibraryProto,
    TheoryOfMind,
    TheoryOfMindProto,
    clamp_mind_config,
    get_mind_config,
)
from pur.cognition.learning import effective_mastery, sm2_update  # noqa: E402
from pur.cognition.skills_lib import bayesian_mastery  # noqa: E402
from pur.store import Store  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")


class StubStudyLLM:
    def __init__(self):
        self.calls: list[tuple[str, list[dict]]] = []
        self.study_queue: list[object] = []

    def chain(self, role):
        class P:
            name = "stub"
        return [("stub-smart", P())]

    async def chat(self, role, messages, **kw):
        self.calls.append((role, messages))
        sys_txt = messages[0]["content"] if messages else ""
        if "[STUDY_STEP]" in sys_txt and self.study_queue:
            item = self.study_queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        return "{}"

    async def close(self):
        pass


class StubSearch:
    def __init__(self):
        self.queries: list[str] = []
        self.result = "- Википедия: ПИД-регулятор использует пропорциональную, интегральную и дифференциальную составляющие."

    async def find(self, query):
        self.queries.append(query)
        return self.result


def make_env(start_dt=None):
    start_dt = start_dt or datetime(2026, 11, 7, 14, 0, tzinfo=TZ)
    clock = FakeClock(start_dt)
    store = Store(":memory:")
    llm = StubStudyLLM()
    search = StubSearch()
    mind, life = build(
        platforms={}, clock=clock, store=store, llm=llm, search=search, rng=random.Random(42)
    )
    uid = mind.ident.user_for("telegram", "111", "Алекс")
    cid = mind.ident.dm_conv(uid)
    iid = mind.ident.instance_for(uid)
    mind.sim.step(iid)
    # Гарантируем онлайн-комнату с wifi для контролируемой проверки поиска
    sim_st = mind.sim.get(iid)
    sim_st["act"] = {
        "id": "idle", "name": "у окна",
        "start": clock.time() - 60, "end": clock.time() + 3600,
        "place": "room01", "route": [["room01", clock.time() - 60, clock.time() + 3600]], "ev": [],
    }
    mind.sim.save(iid, sim_st)
    mind.sim.weather.offline = False
    engine = CognitiveEngine(mind)
    mind.cognition = engine
    return mind, life, engine, store, clock, llm, search, uid, cid, iid


async def main() -> bool:
    ok: list[bool] = []

    def check(cond: bool, what: str):
        ok.append(bool(cond))
        print(("✓ " if cond else "✗ ") + what)

    # ------------------------------------------------------------------
    # 1. Импорты, контракты, конфиг, промпты и миграция 005_skills.sql
    # ------------------------------------------------------------------
    mind, life, engine, store, clock, llm, search, uid, cid, iid = make_env()
    t0 = clock.time()

    tables = {
        r["name"] for r in store.all("SELECT name FROM sqlite_master WHERE type='table'")
    }
    check(
        {"concepts", "concept_links", "skills", "mental_models", "hypotheses"}.issubset(tables)
        and store.val("PRAGMA foreign_keys") == 1,
        "миграция 005_skills.sql создаёт все 5 таблиц при PRAGMA foreign_keys=ON",
    )

    cfg = get_mind_config(store)
    check(
        all(k in AGI_TOGGLES for k in ("agi.learning", "agi.skills", "agi.tom", "agi.reasoning"))
        and cfg["agi.study_min"] == 120
        and cfg["agi.max_study_day"] == 3
        and clamp_mind_config("agi.study_min", 5) == 15
        and clamp_mind_config("agi.study_min", 9999) == 720
        and clamp_mind_config("agi.max_study_day", 99) == 12,
        "AGI_TOGGLES, MIND_CONFIG_BOUNDS и get_mind_config содержат и клампят параметры самообучения",
    )

    # Проверка форматирования всех обновлённых промптов без ошибок ключей
    rules_rendered = prompts.RULES.format(name="Пур")
    reflect_rendered = prompts.REFLECT.format(
        name="Пур", now="2026-11-07 14:00", summary="(нет)", people_block="СОБЕСЕДНИК",
        facts="(нет)", self_facts="(нет)", loops="(нет)", dialog="Он: привет",
        bond_block="", bond_field="", about_hint="",
    )
    study_rendered = prompts.STUDY.format(
        name="Пур", mode="review", topic="ПИД-регулятор", current_summary="база",
        gaps="- настройка D", search_context="(нет)", known_concepts="- Фильтр",
    )
    check(
        '"type": "learn"' in rules_rendered
        and '"type": "hypothesis"' in rules_rendered
        and '"concepts_learned"' in reflect_rendered
        and '"user_mental_model"' in reflect_rendered
        and '"hypotheses"' in reflect_rendered
        and "[STUDY_STEP]" in prompts.STUDY_SYS
        and "[STUDY_STEP]" in study_rendered,
        "промпты RULES, REFLECT, STUDY_SYS и STUDY корректно форматируются и содержат нужные поля/маркеры",
    )

    ws = GlobalWorkspace(store, clock)
    beliefs = BeliefStore(store, clock)
    metacog = Metacognition(store, clock, workspace=ws, beliefs=beliefs)
    reasoning = ReasoningEngine(store, clock, beliefs=beliefs, metacog=metacog)
    learning = LearningEngine(store, clock, workspace=ws, reasoning=reasoning)
    skills = SkillLibrary(store, clock)
    tom = TheoryOfMind(store, clock)

    check(
        isinstance(learning, LearningEngineProto)
        and isinstance(skills, SkillLibraryProto)
        and isinstance(tom, TheoryOfMindProto)
        and isinstance(reasoning, ReasoningEngineProto),
        "LearningEngine, SkillLibrary, TheoryOfMind и ReasoningEngine соответствуют своим Protocol-контрактам",
    )

    # ------------------------------------------------------------------
    # 2. LearningEngine: SM-2, Эббингауз, поправки, граф понятий, study_step
    # ------------------------------------------------------------------
    m1, e1, i1, r1, l1 = sm2_update(0.2, 2.5, 24.0, 0, 0, quality=4)
    m2, e2, i2, r2, l2 = sm2_update(m1, e1, i1, r1, l1, quality=5)
    m3, e3, i3, r3, l3 = sm2_update(m2, e2, i2, r2, l2, quality=4)
    check(
        r1 == 1 and i1 == 24.0
        and r2 == 2 and i2 == 144.0
        and r3 == 3 and i3 > 144.0
        and 0.2 < m1 < m2 < m3 <= 0.99
        and e2 > e1 and l3 == 0,
        f"sm2_update корректно растит интервалы (24->{i2}->{i3:.1f}ч) и mastery ({m1:.2f}->{m2:.2f}->{m3:.2f})",
    )

    ml, el, il, rl, ll = sm2_update(m3, e3, i3, r3, l3, quality=1)
    check(
        rl == 0 and ll == 1 and il == 4.0 and ml < m3 and el < e3 and 0.05 <= ml <= 0.99,
        f"sm2_update при сбое (quality=1) сбрасывает reps=0, увеличивает lapses и ставит короткий интервал ({il}ч)",
    )

    # Проверка плавного затухания Эббингауза через FakeClock
    c_pid = learning.learn_concept(
        iid, "ПИД-регулятор",
        summary="Контур управления с обратной связью по ошибке",
        domain="tech",
        gaps=["как подбирать дифференциальный коэффициент D"],
        quality=5,
        now=t0,
    )
    row_pid = store.one("SELECT * FROM concepts WHERE id=?", c_pid)
    eff_on_time = effective_mastery(row_pid, t0 + 12 * 3600)
    eff_due = effective_mastery(row_pid, t0 + 24 * 3600)
    eff_overdue = effective_mastery(row_pid, t0 + 72 * 3600)  # 48ч просрочки при interval_h=24
    expected_overdue = round(max(0.05, min(0.99, row_pid["mastery"] * math.exp(-48.0 / (2.5 * 24.0)))), 4)
    check(
        abs(eff_on_time - row_pid["mastery"]) < 1e-6
        and abs(eff_due - row_pid["mastery"]) < 1e-6
        and abs(eff_overdue - expected_overdue) < 1e-4
        and eff_overdue < eff_due,
        f"effective_mastery точно следует exp(-overdue/(2.5*interval_h)): {eff_due:.3f} -> {eff_overdue:.3f}",
    )

    # record_correction -> сбой, обновление summary и ускоренная перепроверка (< 24ч)
    c_corr = learning.learn_concept(
        iid, "Кеширование DNS",
        summary="DNS-записи хранятся вечно",
        domain="tech", quality=4, now=t0,
    )
    before_corr = store.one("SELECT * FROM concepts WHERE id=?", c_corr)
    learning.record_correction(
        iid, "Кеширование DNS",
        misconception="DNS-записи хранятся вечно",
        correction="Срок жизни DNS-записи задаётся параметром TTL",
        now=t0 + 60,
    )
    after_corr = store.one("SELECT * FROM concepts WHERE id=?", c_corr)
    check(
        after_corr["lapses"] == before_corr["lapses"] + 1
        and after_corr["reps"] == 0
        and after_corr["interval_h"] < before_corr["interval_h"]
        and after_corr["next_review"] < t0 + 60 + 12 * 3600
        and "TTL" in after_corr["summary"],
        "record_correction фиксирует lapse, обновляет понимание и назначает быстрый повтор",
    )

    # Граф понятий: связи, запрет петель, соседи и render_prompt
    c_fb = learning.learn_concept(
        iid, "Обратная связь",
        summary="Передача части выходного сигнала обратно на вход для стабилизации системы",
        domain="tech", quality=5, now=t0,
    )
    # Поднимем mastery до уверенного уровня
    learning.learn_concept(iid, "Обратная связь", quality=5, now=t0 + 10)
    learning.learn_concept(iid, "Обратная связь", quality=5, now=t0 + 20)
    learning.learn_concept(iid, "Обратная связь", quality=5, now=t0 + 30)

    lid_self = learning.link_concepts(iid, c_pid, c_pid, relation="requires", now=t0)
    lid_ok = learning.link_concepts(iid, c_pid, "Обратная связь", relation="requires", note="ПИД опирается на обратную связь", now=t0)
    rel_hits = learning.relevant(iid, "как работает ПИД-регулятор", limit=4, now=t0 + 60)
    prompt_learn = learning.render_prompt(iid, "расскажи про ПИД-регулятор и обратную связь", now=t0 + 60, max_chars=420)
    check(
        lid_self is None
        and lid_ok is not None
        and len(rel_hits) >= 1
        and any(n["id"] == c_fb and n["relation"] == "requires" for n in rel_hits[0]["neighbors"])
        and len(prompt_learn) <= 420
        and ("базово" in prompt_learn or "уверенно" in prompt_learn or "поверхностно" in prompt_learn)
        and "пробел:" in prompt_learn,
        f"concept_links блокирует петли, relevant возвращает соседей, render_prompt ({len(prompt_learn)} симв.) показывает уровень и пробелы",
    )

    # study_step: 1) gap_fill mode с вызовом StubSearch, закрытием пробела, новой связью, гипотезой, WS и thought
    c_opt = learning.learn_concept(iid, "Термостат", summary="Поддерживает температуру через включение и отключение нагрева", domain="life", now=t0)
    llm.study_queue.append({
        "summary": "ПИД-регулятор комбинирует P (пропорциональную), I (интегральную) и D (дифференциальную) части; D гасит колебания.",
        "closed_gaps": ["как подбирать дифференциальный коэффициент D"],
        "new_gaps": ["как бороться с насыщением интегратора (windup)"],
        "recall_quality": 4,
        "links": [{"to": "Термостат", "relation": "analogous", "note": "оба удерживают целевое значение по ошибке"}],
        "hypothesis": {
            "statement": "Слишком большой коэффициент D усиливает шум датчика",
            "prediction": "При резких помехах выход начнёт дёргаться",
        },
        "workspace_note": "разобралась с D-составляющей ПИД-регулятора, остался вопрос про windup",
    })
    res_gap = await learning.study_step(iid, mind, now=t0 + 120)
    pid_after = store.one("SELECT * FROM concepts WHERE id=?", c_pid)
    study_thoughts = store.all("SELECT * FROM thoughts WHERE instance_id=? AND kind='study'", iid)
    check(
        res_gap is not None
        and res_gap["mode"] == "gap_fill"
        and res_gap["searched"] is True
        and len(search.queries) == 1
        and res_gap["closed_gaps"] == 1
        and any("windup" in g for g in res_gap["open_gaps"])
        and res_gap["links_added"] == 1
        and res_gap["hypothesis_id"] is not None
        and len(study_thoughts) == 1
        and any(it["slot"] == "study" for it in ws.snapshot(iid, t0 + 120))
        and pid_after["reps"] >= 2,
        "study_step (gap_fill) ищет в сети, закрывает пробел, добавляет новый, линкует, создаёт гипотезу, WS и thought(kind='study')",
    )

    # study_step: 2) review mode после просрочки (FakeClock вперёд на 8 часов -> c_corr due!)
    clock.advance(8 * 3600)
    t_rev = clock.time()
    due_now = learning.due_for_review(iid, now=t_rev, limit=5)
    llm.study_queue.append({
        "summary": "DNS-записи кешируются на время TTL, после чего резолвер запрашивает обновление.",
        "closed_gaps": [],
        "new_gaps": [],
        "recall_quality": 5,
        "links": [],
        "hypothesis": {"statement": "", "prediction": ""},
        "workspace_note": "повторила про TTL в DNS, запомнила чётко",
    })
    res_rev = await learning.study_step(iid, mind, now=t_rev)
    check(
        any(d["id"] == c_corr for d in due_now)
        and res_rev is not None
        and res_rev["mode"] == "review"
        and res_rev["concept_id"] == c_corr
        and res_rev["mastery"] > after_corr["mastery"],
        "study_step (review) подхватывает просроченное понятие по SM-2 и повышает mastery после припоминания",
    )

    # Дневной лимит agi.max_study_day блокирует study_step(force=False), но force=True обходит
    store.set_setting("agi.max_study_day", "2")
    r_capped = await learning.study_step(iid, mind, now=t_rev + 5, topic="Новая тема", force=False)
    check(r_capped is None, "дневной лимит agi.max_study_day блокирует лишние автономные study_step")
    store.set_setting("agi.max_study_day", "3")

    # study_step: 3) устойчивость к "{}", битому JSON и исключению LLM + дневной лимит
    llm.study_queue.append("{}")
    r_empty = await learning.study_step(iid, mind, now=t_rev + 10, topic="Квантовая запутанность", force=True)
    llm.study_queue.append("сломанный json")
    r_bad = await learning.study_step(iid, mind, now=t_rev + 20, topic="Квантовая запутанность", force=True)
    llm.study_queue.append(RuntimeError("network error"))
    r_exc = await learning.study_step(iid, mind, now=t_rev + 30, topic="Квантовая запутанность", force=True)
    st_learn = learning.stats(iid, now=t_rev + 30)
    check(
        r_empty is None and r_bad is None and r_exc is None
        and st_learn["total"] >= 4 and st_learn["links"] >= 2 and st_learn["studied_today"] == 2,
        "study_step безопасно переносит '{}', битый JSON и исключение модели; stats() корректен",
    )

    # ------------------------------------------------------------------
    # 3. SkillLibrary: регистрация, байесовский рост, дистилляция, эволюция v1->v2, матчинг
    # ------------------------------------------------------------------
    check(
        abs(bayesian_mastery(0, 0) - 0.3333) < 1e-3
        and abs(bayesian_mastery(1, 0) - 0.5) < 1e-4
        and bayesian_mastery(50, 0) <= 0.98
        and bayesian_mastery(0, 50) >= 0.05,
        "bayesian_mastery вычисляет (s+1)/(s+f+3) с клампом [0.05, 0.98]",
    )

    s1 = skills.register(
        iid, "mc", "Быстрое укрытие на ночь",
        "построить ночное убежище и осветить факелом",
        steps=[
            {"skill": "gather_block", "params": {"block": "oak_log", "count": 6}},
            {"skill": "build_structure", "params": {"structure": "shelter"}},
            {"skill": "build_structure", "params": {"structure": "torch"}},
        ],
        success=True, now=t_rev,
    )
    m_s1_0 = store.val("SELECT mastery FROM skills WHERE id=?", s1)
    skills.record_outcome(iid, s1, ok=True, now=t_rev + 10)
    skills.record_outcome(iid, s1, ok=True, now=t_rev + 20)
    m_s1_2 = store.val("SELECT mastery FROM skills WHERE id=?", s1)
    check(
        m_s1_2 > m_s1_0 and store.val("SELECT success_count FROM skills WHERE id=?", s1) == 3,
        f"SkillLibrary растит байесовское мастерство при успехах ({m_s1_0:.3f} -> {m_s1_2:.3f})",
    )

    # Дистилляция из трассы McGoalExecutor (с фильтрацией провалившегося шага)
    mc_trace = [
        {"step": 1, "skill": "scan_area", "params": {"radius": 16}, "status": "done", "summary": "нашла залежи железа"},
        {"step": 2, "skill": "gather_block", "params": {"block": "iron_ore", "count": 3}, "status": "failed", "summary": "мешал скелет"},
        {"step": 3, "skill": "flee_threat", "params": {"distance": 12}, "status": "done", "summary": "отступила"},
        {"step": 4, "skill": "gather_block", "params": {"block": "iron_ore", "count": 3}, "status": "done", "summary": "добыла руду"},
        {"step": 5, "skill": "smelt_item", "params": {"item": "raw_iron", "count": 3}, "status": "done", "summary": "выплавила слитки"},
    ]
    s_dist = skills.distill_from_trace(iid, "mc", "Добыть и выплавить железные слитки", mc_trace, ok=True, now=t_rev + 30)
    dist_row = store.one("SELECT * FROM skills WHERE id=?", s_dist)
    dist_steps = json.loads(dist_row["steps"])
    check(
        s_dist is not None
        and len(dist_steps) == 4
        and all(st.get("skill") != "plan" for st in dist_steps)
        and dist_steps[-1]["skill"] == "smelt_item",
        "distill_from_trace извлекает чистый playbook из успешных шагов трассы McGoalExecutor",
    )

    # Эволюция при провале: v1 -> superseded, v2 -> active с parent_skill_id = v1
    s_v2 = skills.record_outcome(
        iid, s_dist, ok=False,
        improved_steps=[
            {"skill": "scan_area", "params": {"radius": 20}},
            {"skill": "craft_item", "params": {"item": "shield"}},
            {"skill": "gather_block", "params": {"block": "iron_ore", "count": 4}},
            {"skill": "smelt_item", "params": {"item": "raw_iron", "count": 4}},
        ],
        now=t_rev + 40,
    )
    row_v1 = store.one("SELECT * FROM skills WHERE id=?", s_dist)
    row_v2 = store.one("SELECT * FROM skills WHERE id=?", s_v2)
    check(
        s_v2 != s_dist
        and row_v1["status"] == "superseded" and row_v1["version"] == 1
        and row_v2["status"] == "active" and row_v2["version"] == 2
        and row_v2["parent_skill_id"] == s_dist,
        "record_outcome при провале с improved_steps переводит v1 в superseded и создаёт active v2 с parent_skill_id=v1",
    )

    # Матчинг и рендер для планировщика (игнорирует superseded v1 и низкий mastery < 0.25)
    s_weak = skills.register(iid, "mc", "Слабый приём с железом", "добыть железо плохо", steps=["ошибка"], success=False, now=t_rev + 50)
    skills.record_outcome(iid, s_weak, ok=False, now=t_rev + 51)
    skills.record_outcome(iid, s_weak, ok=False, now=t_rev + 52)  # mastery = 1/6 = 0.1667 < 0.25
    matched_mc = skills.match(iid, "нужно добыть и выплавить железо", domain="mc", limit=3)
    planner_txt = skills.render_for_planner(iid, "добыть железо и выплавить слитки", domain="mc", limit=2)
    check(
        len(matched_mc) >= 1
        and matched_mc[0]["id"] == s_v2
        and all(m["id"] != s_dist and m["id"] != s_weak for m in matched_mc)
        and "v2" in planner_txt and "smelt_item" in planner_txt,
        "SkillLibrary.match и render_for_planner подбирают только active навыки с mastery>=0.25 и рендерят v2",
    )

    # FK-безопасное удаление родительского навыка v1 обнуляет parent_skill_id у v2
    check(
        skills.delete(iid, s_dist)
        and store.val("SELECT parent_skill_id FROM skills WHERE id=?", s_v2) is None,
        "SkillLibrary.delete FK-безопасно обнуляет parent_skill_id у дочерней версии",
    )

    # ------------------------------------------------------------------
    # 4. TheoryOfMind: эвристика эмоций и стиля, затухание >4ч, рефлексия, промпт
    # ------------------------------------------------------------------
    m_tired = tom.observe_user_messages(
        iid, uid,
        ["устал ужасно", "нет сил сегодня", "тяжёлый день был"],
        now=t_rev,
    )
    check(
        m_tired["inferred_mood"] == "tired"
        and m_tired["mood_confidence"] >= 0.65
        and m_tired["comm_style"].get("prefers_short") is True
        and m_tired["comm_style"].get("msg_count") == 3,
        f"TheoryOfMind определяет tired и prefers_short без LLM (conf={m_tired['mood_confidence']})",
    )

    # Затухание через 4ч (вдвое) и через 12ч (возврат к neutral)
    m_after_4h = tom.get(iid, uid, now=t_rev + 4 * 3600)
    m_after_12h = tom.get(iid, uid, now=t_rev + 12 * 3600)
    check(
        abs(m_after_4h["mood_confidence"] - m_tired["mood_confidence"] * 0.5) < 0.01
        and m_after_12h["inferred_mood"] == "neutral",
        f"TheoryOfMind плавно затухает за 4ч ({m_tired['mood_confidence']:.2f}->{m_after_4h['mood_confidence']:.2f}) и возвращается к neutral через 12ч",
    )

    # Наблюдение игривого + юмор + эмодзи + вопросы
    m_play = tom.observe_user_messages(
        iid, uid,
        ["ахаха, серьёзно??? 😂", "лол, это был отличный прикол )))"],
        now=t_rev + 13 * 3600,
    )
    check(
        m_play["inferred_mood"] == "playful"
        and m_play["comm_style"]["humor_rate"] > 0.3
        and m_play["comm_style"]["emoji_rate"] > 0.3
        and m_play["comm_style"]["question_rate"] > 0.1,
        "TheoryOfMind детектирует playful, humor_rate, emoji_rate и question_rate",
    )

    # Слияние из рефлексии + промпт <= 280 символов
    m_ref = tom.update_from_reflection(
        iid, uid,
        {
            "mood": "stressed",
            "needs": "спокойный тон без лишнего давления",
            "style_note": "ценит прямоту и лёгкую самоиронию",
            "shared_context": ["общий проект с фотоловушками", "любит шахматы вечером"],
            "trust_notes": "открыто делится рабочими переживаниями",
        },
        now=t_rev + 13 * 3600 + 60,
    )
    tom_prompt = tom.render_prompt(iid, uid, now=t_rev + 13 * 3600 + 120, max_chars=280)
    check(
        m_ref["inferred_mood"] == "stressed"
        and "спокойный тон" in m_ref["current_needs"]
        and len(m_ref["shared_context"]) == 2
        and len(tom_prompt) <= 280
        and "стрессе" in tom_prompt
        and "спокойный тон" in tom_prompt,
        f"TheoryOfMind.update_from_reflection и render_prompt ({len(tom_prompt)} симв.) работают чисто",
    )

    # ------------------------------------------------------------------
    # 5. ReasoningEngine: лимит 8 гипотез, подтверждение->BeliefStore, опровержение->Metacognition, аналогии
    # ------------------------------------------------------------------
    # Очистим гипотезу от study_step чтобы чётко проверить лимит 8
    for h in reasoning.list_all(iid):
        reasoning.delete(iid, h["id"])

    h_weak = reasoning.propose(iid, "general", "Слабая старая догадка про погоду на озере", confidence=0.35, now=t_rev)
    distinct_stmts = [
        "Керамический конденсатор лучше гасит высокочастотные помехи питания",
        "Инфракрасная подсветка фотоловушки сильнее садит батарею на морозе",
        "Длинная антенна улучшает приём сигнала у дальнего края леса",
        "Падение давления на барометре предвещает дождь через несколько часов",
        "Прогрев осциллографа стабилизирует дрейф нуля на слабых сигналах",
        "Термопара в металлическом кожухе реагирует на скачки тепла медленнее",
        "Экранирование кабеля уменьшает наводки от силового трансформатора",
    ]
    for k, st_txt in enumerate(distinct_stmts):
        reasoning.propose(iid, "tech", st_txt, confidence=0.55, now=t_rev + k + 1)
    # Проверка дедупликации близкой формулировки
    h_dup = reasoning.propose(iid, "tech", "Керамический конденсатор лучше гасит высокочастотные помехи питания!", confidence=0.6, now=t_rev + 15)
    h_ninth = reasoning.propose(iid, "tech", "Девятая важная гипотеза про цифровую фильтрацию звука", confidence=0.6, now=t_rev + 20)
    open_list = reasoning.list_all(iid, status="open")
    check(
        len(open_list) == 8
        and h_dup != h_ninth
        and store.val("SELECT status FROM hypotheses WHERE id=?", h_weak) == "expired"
        and any(h["id"] == h_ninth for h in open_list),
        "ReasoningEngine дедуплицирует повторы, держит <=8 открытых гипотез и переводит слабую старую в expired",
    )

    # Подтверждение гипотезы -> status='confirmed' и авто-продвижение в BeliefStore
    h_ok = reasoning.propose(
        iid, "social",
        "После долгой работы он предпочитает короткие тёплые ответы",
        prediction="отреагирует благодарно на короткую фразу",
        confidence=0.55, now=t_rev + 30,
    )
    e_ok1 = reasoning.evaluate(iid, h_ok, confirmed=True, beliefs=beliefs, metacog=metacog, now=t_rev + 40)
    e_ok2 = reasoning.evaluate(iid, h_ok, confirmed=True, beliefs=beliefs, metacog=metacog, now=t_rev + 50)
    check(
        e_ok1["status"] == "open" and e_ok1["confidence"] > 0.55
        and e_ok2["status"] == "confirmed"
        and e_ok2["confidence"] >= 0.80
        and e_ok2["promoted_belief_id"] is not None
        and store.val("SELECT domain FROM beliefs WHERE id=?", e_ok2["promoted_belief_id"]) == "social",
        "подтверждённая гипотеза переходит в status='confirmed' и автоматически создаёт убеждение в BeliefStore",
    )

    # Опровержение гипотезы -> status='refuted' и авто-запись prediction_error через Metacognition
    h_bad = reasoning.propose(
        iid, "mc",
        "Факелы полностью останавливают спавн мобов в пещере",
        prediction="после расстановки факелов мобы перестанут появляться",
        confidence=0.55, now=t_rev + 60,
    )
    e_bad1 = reasoning.evaluate(iid, h_bad, confirmed=False, actual_note="пришёл скелет из темноты", beliefs=beliefs, metacog=metacog, now=t_rev + 70)
    e_bad2 = reasoning.evaluate(iid, h_bad, confirmed=False, actual_note="из соседнего ответвления снова вышли мобы", beliefs=beliefs, metacog=metacog, now=t_rev + 80)
    check(
        e_bad1["status"] == "open" and e_bad1["confidence"] < 0.55
        and e_bad2["status"] == "refuted"
        and e_bad2["confidence"] <= 0.20
        and e_bad2["prediction_error_id"] is not None
        and store.val("SELECT domain FROM prediction_errors WHERE id=?", e_bad2["prediction_error_id"]) == "mc",
        "опровергнутая гипотеза переходит в status='refuted' и автоматически пишет prediction_error через Metacognition",
    )

    # Аналогии: графовая связь (ПИД <-> Термостат) + кросс-доменное сходство без явной связи
    learning.learn_concept(
        iid, "Эмоциональное выгорание",
        summary="Накопление перегрузки и отсутствие обратной связи ведёт к потере устойчивости системы",
        domain="social", now=t_rev + 90,
    )
    learning.learn_concept(
        iid, "Перегрев стабилизатора",
        summary="Накопление тепловой перегрузки при сбое обратной связи ведёт к потере устойчивости системы",
        domain="tech", now=t_rev + 91,
    )
    an_graph = reasoning.find_analogies(iid, "ПИД-регулятор", limit=3)
    an_cross = reasoning.find_analogies(iid, "эмоциональное выгорание", limit=3)
    reas_prompt = reasoning.render_prompt(iid, "фильтрация и ПИД-регулятор", max_chars=260)
    check(
        any(a["target_name"] == "Термостат" and a["kind"] == "graph" for a in an_graph)
        and any(a["target_name"] == "Перегрев стабилизатора" and a["kind"] == "cross_domain" for a in an_cross)
        and len(reas_prompt) <= 260
        and ("аналогия:" in reas_prompt or "гипотеза" in reas_prompt),
        f"ReasoningEngine.find_analogies находит и графовые, и кросс-доменные аналогии; render_prompt={len(reas_prompt)} симв.",
    )

    # ------------------------------------------------------------------
    # 6. FK-безопасность Identity.redeem() across ALL 5 новых таблиц
    # ------------------------------------------------------------------
    uid_alt = mind.ident.user_for("discord", "777", "ВторойАкк")
    mind.ident.dm_conv(uid_alt)
    iid_alt = mind.ident.instance_for(uid_alt)

    # Наполняем все новые таблицы в старом инстансе + конфликтный mental_model в основном инстансе
    c_alt_1 = learning.learn_concept(iid_alt, "Понятие А", summary="тест А", now=t_rev + 100)
    c_alt_2 = learning.learn_concept(iid_alt, "Понятие Б", summary="тест Б", now=t_rev + 101)
    learning.link_concepts(iid_alt, c_alt_1, c_alt_2, relation="causes", now=t_rev + 102)
    reasoning.propose(iid_alt, "general", "Гипотеза старого инстанса", concept_id=c_alt_1, now=t_rev + 103)
    sk_alt_1 = skills.register(iid_alt, "mc", "Навык старый", "триггер", steps=["шаг 1"], now=t_rev + 104)
    skills.record_outcome(iid_alt, sk_alt_1, ok=False, improved_steps=["шаг 2"], now=t_rev + 105)
    # mental_models: (iid_alt, uid_alt) И (iid, uid_alt) при уже существующем (iid, uid)!
    tom.observe_user_messages(iid_alt, uid_alt, ["устал сегодня"], now=t_rev + 106)
    tom.observe_user_messages(iid, uid_alt, ["привет, всё спокойно"], now=t_rev + 107)

    code = mind.ident.new_link_code(uid)
    redeemed = mind.ident.redeem(code, uid_alt)
    check(
        redeemed == uid
        and store.val("SELECT COUNT(*) FROM instances WHERE id=?", iid_alt) == 0
        and store.val("SELECT COUNT(*) FROM users WHERE id=?", uid_alt) == 0
        and store.val("SELECT COUNT(*) FROM concepts WHERE instance_id=?", iid_alt) == 0
        and store.val("SELECT COUNT(*) FROM concept_links WHERE instance_id=?", iid_alt) == 0
        and store.val("SELECT COUNT(*) FROM skills WHERE instance_id=?", iid_alt) == 0
        and store.val("SELECT COUNT(*) FROM hypotheses WHERE instance_id=?", iid_alt) == 0
        and store.val("SELECT COUNT(*) FROM mental_models WHERE instance_id=? OR user_id=?", iid_alt, uid_alt) == 0
        and store.val("SELECT COUNT(*) FROM mental_models WHERE instance_id=? AND user_id=?", iid, uid) == 1,
        "Identity.redeem() FK-безопасно очищает concepts/concept_links/skills/hypotheses/mental_models и сливает дубль mental_models",
    )

    # Проверка удаления понятия с активными ссылками и гипотезами при PRAGMA foreign_keys=ON
    h_link_test = reasoning.propose(iid, "tech", "Гипотеза со ссылкой на понятие", concept_id=c_pid, now=t_rev + 200)
    check(
        learning.delete(iid, c_pid)
        and store.val("SELECT COUNT(*) FROM concept_links WHERE src_id=? OR dst_id=?", c_pid, c_pid) == 0
        and store.val("SELECT concept_id FROM hypotheses WHERE id=?", h_link_test) is None,
        "LearningEngine.delete каскадно удаляет concept_links и обнуляет hypotheses.concept_id",
    )

    # Дедупликация опечаток удвоенных согласных (эффект допплера + Эффект Доплера -> 1 запись)
    cd1 = learning.learn_concept(iid, "эффект допплера", summary="Изменение частоты волн при движении", domain="general", now=t_rev + 210)
    cd2 = learning.learn_concept(iid, "Эффект Доплера", summary="То же и со светом", domain="science", now=t_rev + 211)
    check(
        cd1 == cd2 and store.val("SELECT COUNT(*) FROM concepts WHERE instance_id=? AND norm_name LIKE '%доп%лер%'", iid) == 1,
        f"LearningEngine.learn_concept сливает опечатки удвоенных букв (cd1={cd1}, cd2={cd2})",
    )

    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
