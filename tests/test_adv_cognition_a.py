"""Автотесты Wave 2A: CounterfactualSimulator, AffectiveMemory, NarrativeIdentity, EpistemicVigilance.

    python tests/test_adv_cognition_a.py
"""
from __future__ import annotations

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
os.environ.update(
    OWNER_TG="111", OWNER_DISCORD="222",
    TG_ALLOWED_IDS="111", DISCORD_ALLOWED_IDS="222",
    TG_ADMIN_IDS="111", DISCORD_ADMIN_IDS="222",
    FAST_MODE="0", LLM_API_KEY="x",
)

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

from pur import prompts  # noqa: E402
from pur.app import build  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.cognition.affect import AffectiveMemory  # noqa: E402
from pur.cognition.beliefs import BeliefStore  # noqa: E402
from pur.cognition.contracts import (  # noqa: E402
    AffectiveMemoryProto,
    CounterfactualProto,
    EpistemicVigilanceProto,
    NarrativeIdentityProto,
)
from pur.cognition.counterfactual import CounterfactualSimulator  # noqa: E402
from pur.cognition.epistemic import SOURCE_RELIABILITY, EpistemicVigilance  # noqa: E402
from pur.cognition.learning import LearningEngine  # noqa: E402
from pur.cognition.metacog import Metacognition  # noqa: E402
from pur.cognition.narrative import NarrativeIdentity  # noqa: E402
from pur.cognition.workspace import GlobalWorkspace  # noqa: E402
from pur.store import Store  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")


class StubAdvLLM:
    def __init__(self):
        self.calls: list[tuple[str, list[dict]]] = []
        self.cf_queue: list[object] = []
        self.chapter_queue: list[object] = []
        self.fc_queue: list[object] = []

    def chain(self, role):
        class P:
            name = "stub"
        return [("stub-smart", P())]

    async def chat(self, role, messages, **kw):
        self.calls.append((role, messages))
        sys_txt = messages[0]["content"] if messages else ""
        if "[COUNTERFACTUAL]" in sys_txt and self.cf_queue:
            item = self.cf_queue.pop(0)
        elif "[CHAPTER_CONSOLIDATE]" in sys_txt and self.chapter_queue:
            item = self.chapter_queue.pop(0)
        elif "[FACT_CHECK]" in sys_txt and self.fc_queue:
            item = self.fc_queue.pop(0)
        else:
            return "{}"
        if isinstance(item, Exception):
            raise item
        return item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)

    async def close(self):
        pass


class StubSearch:
    def __init__(self):
        self.queries: list[str] = []
        self.queue: list[object] = []
        self.default = "- Википедия: Температура кипения воды при нормальном давлении составляет 100 градусов Цельсия."

    async def find(self, query):
        self.queries.append(query)
        if self.queue:
            item = self.queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return str(item)
        return self.default


def make_env(start_dt=None):
    start_dt = start_dt or datetime(2026, 11, 10, 14, 0, tzinfo=TZ)
    clock = FakeClock(start_dt)
    store = Store(":memory:")
    llm = StubAdvLLM()
    search = StubSearch()
    mind, life = build(
        platforms={}, clock=clock, store=store, llm=llm, search=search, rng=random.Random(77)
    )
    uid = mind.ident.user_for("telegram", "111", "Алекс")
    cid = mind.ident.dm_conv(uid)
    iid = mind.ident.instance_for(uid)
    mind.sim.step(iid)

    # Второй изолированный инстанс для проверки instance_id isolation
    uid2 = mind.ident.user_for("telegram", "999", "Гость")
    mind.ident.dm_conv(uid2)
    iid2 = mind.ident.instance_for(uid2)
    mind.sim.step(iid2)

    return mind, life, store, clock, llm, search, uid, cid, iid, uid2, iid2


async def main() -> bool:
    ok: list[bool] = []

    def check(cond: bool, what: str):
        ok.append(bool(cond))
        print(("✓ " if cond else "✗ ") + what)

    mind, life, store, clock, llm, search, uid, cid, iid, uid2, iid2 = make_env()
    t0 = clock.time()

    # ------------------------------------------------------------------
    # 1. Схема 006, Protocols, форматирование промптов
    # ------------------------------------------------------------------
    tables = {
        r["name"] for r in store.all("SELECT name FROM sqlite_master WHERE type='table'")
    }
    check(
        {"affective_tags", "life_chapters", "interests", "epistemic_claims"}.issubset(tables)
        and store.val("PRAGMA foreign_keys") == 1,
        "миграция 006_advanced_cognition.sql создаёт таблицы и держит PRAGMA foreign_keys=ON",
    )

    ws = GlobalWorkspace(store, clock)
    beliefs = BeliefStore(store, clock)
    metacog = Metacognition(store, clock, workspace=ws, beliefs=beliefs)
    learning = LearningEngine(store, clock, workspace=ws)

    cf = CounterfactualSimulator(store, clock, beliefs=beliefs, metacog=metacog)
    affect = AffectiveMemory(store, clock)
    narrative = NarrativeIdentity(store, clock)
    epistemic = EpistemicVigilance(store, clock)

    check(
        isinstance(cf, CounterfactualProto)
        and isinstance(affect, AffectiveMemoryProto)
        and isinstance(narrative, NarrativeIdentityProto)
        and isinstance(epistemic, EpistemicVigilanceProto),
        "все 4 модуля соответствуют своим @runtime_checkable Protocol-контрактам",
    )

    cf_prompt = prompts.COUNTERFACTUAL.format(
        name="Пур", situation="спор", tom="stressed", beliefs="- без резкости",
        errors="- нет", options="- спокойно",
    )
    ch_prompt = prompts.CHAPTER.format(
        name="Пур", period="3–10 ноября", diary="- день", goals="- цель",
        beliefs="- урок", interests="- электроника",
    )
    fc_prompt = prompts.FACT_CHECK.format(
        claim="Вода кипит при 80", conflict="вода кипит при 100", search_context="100 градусов",
    )
    check(
        "[COUNTERFACTUAL]" in cf_prompt
        and "[CHAPTER_CONSOLIDATE]" in ch_prompt
        and "[FACT_CHECK]" in fc_prompt,
        "промпты COUNTERFACTUAL, CHAPTER и FACT_CHECK корректно форматируются",
    )

    # ------------------------------------------------------------------
    # 2. CounterfactualSimulator (#1)
    # ------------------------------------------------------------------
    # Обычный спокойный чат — нулевой оверхед (False)
    check(
        not cf.should_simulate(mood_v=0.1, tom_mood="neutral", has_risky_intent=False, domain="dialogue")
        and not cf.should_simulate(iid, "привет, как дела? хорошая погода сегодня", tom={"inferred_mood": "neutral"}, mood_v=0.0)
        and not cf.should_simulate(domain="mc", situation="иду по равнине собирать цветы"),
        "CounterfactualSimulator.should_simulate возвращает False в обычном спокойном чате и безопасном MC",
    )

    # Повышенные ставки/риск — True (вкл. позиционный вызов обоих стилей)
    check(
        cf.should_simulate(mood_v=-0.35)
        and cf.should_simulate(mood_v=-0.7)
        and cf.should_simulate(-0.4, "neutral", False, "dialogue")
        and not cf.should_simulate(0.0, "neutral", False, "dialogue")
        and cf.should_simulate(0.0, "stressed", False, "dialogue")
        and cf.should_simulate(tom_mood="stressed")
        and cf.should_simulate(tom_mood="sad")
        and cf.should_simulate(tom_mood="tired")
        and cf.should_simulate(has_risky_intent=True)
        and cf.should_simulate(iid, "обычная фраза", tom={"inferred_mood": "stressed", "mood_confidence": 0.7})
        and cf.should_simulate(domain="mc", situation="рядом крипер и мало хп")
        and cf.should_simulate(domain="mc", mc_state={"hp": 6}),
        "CounterfactualSimulator.should_simulate срабатывает при stressed/sad/tired, mood_v<=-0.35, risky_intent и угрозе в MC",
    )

    # Тумблер agi.counterfactual отключает гейт
    store.set_setting("agi.counterfactual", "0")
    check(
        not cf.should_simulate(mood_v=-0.9, tom_mood="stressed", has_risky_intent=True),
        "тумблер agi.counterfactual=0 отключает should_simulate",
    )
    store.set_setting("agi.counterfactual", "1")

    # Детерминированный simulate_options против BeliefStore и prediction_errors
    beliefs.add_or_reinforce(
        iid, "social",
        "Когда собеседник устал, не давить советами и не шутить резко",
        confidence=0.90, now=t0,
    )
    beliefs.add_or_reinforce(
        iid, "social",
        "Лучше спокойно поддержать и мягко уточнить детали",
        confidence=0.85, now=t0,
    )
    metacog.record_error(
        iid, "social",
        expected="саркастическая подколка его развеселит",
        actual="он обиделся на резкую шутку и замолчал",
        surprise=0.85, now=t0,
    )

    det_res = cf.simulate_options(
        iid,
        situation="Собеседник вымотан после тяжёлого дедлайна",
        options=[
            "Резко подколоть и надавить с непрошеными советами",
            "Спокойно поддержать и мягко уточнить, как он держится",
            "Сухо поспорить о его графике работы",
        ],
        domain="dialogue",
        beliefs=beliefs,
        metacog=metacog,
        tom={"inferred_mood": "tired"},
    )
    check(
        "Спокойно поддержать" in det_res["best_option"]
        and 0.0 <= det_res["risk"] <= 1.0
        and len(det_res["scores"]) == 3
        and len(det_res["avoid"]) >= 1
        and det_res["source"] == "deterministic"
        and det_res["scores"][0]["risk"] > det_res["scores"][1]["risk"],
        f"simulate_options детерминированно выбирает безопасный вариант (risk={det_res['risk']}) и помечает рискованный",
    )

    # llm_simulate: успешный LLM, cooldown -> deterministic fallback, force=True -> LLM
    llm.cf_queue.append({
        "best_option": "Коротко и тепло поддержать без советов",
        "risk": 0.25,
        "avoid": ["подколы про дедлайн", "длинные нравоучения"],
        "hint": "Скажи пару тёплых слов без советов и давления.",
    })
    calls_before = len(llm.calls)
    res_llm = await cf.llm_simulate(
        iid, mind, "Собеседник вымотан", domain="dialogue", tom_hint="устал",
    )
    res_cool = await cf.llm_simulate(
        iid, mind, "Собеседник вымотан", domain="dialogue", tom_hint="устал",
    )
    llm.cf_queue.append({
        "best_option": "Уточнить спокойно",
        "risk": 0.2,
        "avoid": ["резкость"],
        "hint": "Мягкий тон.",
    })
    res_forced = await cf.llm_simulate(
        iid, mind, "Собеседник вымотан", domain="dialogue", force=True,
    )
    check(
        res_llm["source"] == "llm"
        and res_llm["best_option"] == "Коротко и тепло поддержать без советов"
        and res_cool["source"] == "deterministic"
        and res_forced["source"] == "llm"
        and len(llm.calls) == calls_before + 2,
        "llm_simulate соблюдает cooldown (фоллбек без лишнего LLM-вызова) и обходит его при force=True",
    )

    # Устойчивость к "{}", битому JSON, отказу и исключению + Protocol simulate()
    llm.cf_queue.append("{}")
    r_cf_empty = await cf.llm_simulate(iid, mind, "Спор", force=True)
    llm.cf_queue.append("сломанный json")
    r_cf_bad = await cf.llm_simulate(iid, mind, "Спор", force=True)
    llm.cf_queue.append({"best_option": "Я не могу выполнить как языковая модель", "hint": "I cannot"})
    r_cf_refusal = await cf.llm_simulate(iid, mind, "Спор", force=True)
    llm.cf_queue.append(RuntimeError("offline"))
    r_cf_err = await cf.simulate(iid, mind, "Спор", tom={"inferred_mood": "sad"}, force=True)
    r_cf_none_mind = await cf.llm_simulate(iid, None, "Спор", force=True)
    cf_rendered = cf.render_prompt(res_llm, max_chars=240)
    check(
        all(r["source"] == "deterministic" and r["best_option"] for r in (r_cf_empty, r_cf_bad, r_cf_refusal, r_cf_err, r_cf_none_mind))
        and bool(cf_rendered) and len(cf_rendered) <= 240
        and cf.render_prompt(None) == "",
        f"llm_simulate/simulate безопасно падают на детерминированный фоллбек; render_prompt={len(cf_rendered)} симв.",
    )

    # ------------------------------------------------------------------
    # 3. AffectiveMemory (#2)
    # ------------------------------------------------------------------
    invalid_raised = False
    try:
        affect.tag(iid, "unknown_type", "тест", "тест", 0.5, now=t0)
    except ValueError:
        invalid_raised = True

    t_id1 = affect.tag(
        iid, "topic", "паяльник", label="паяльник", valence=1.8, arousal=1.4,
        note="обожает мастерить платы", now=t0,
    )
    row_t1 = store.one("SELECT * FROM affective_tags WHERE id=?", t_id1)
    t_id1_again = affect.tag(
        iid, "topic", "Паяльник", label="паяльник", valence=0.4, arousal=0.2,
        now=t0 + 60,
    )
    row_t1_after = store.one("SELECT * FROM affective_tags WHERE id=?", t_id1)
    check(
        invalid_raised
        and t_id1 == t_id1_again
        and row_t1["valence"] == 1.0 and row_t1["arousal"] == 1.0
        and row_t1_after["hits"] == 2
        and 0.4 < row_t1_after["valence"] < 1.0
        and row_t1_after["strength"] > row_t1["strength"]
        and 0.05 <= row_t1_after["strength"] <= 1.0,
        "AffectiveMemory.tag валидирует target_type, клампит [-1..1]/[0..1], смешивает через EMA и растит hits/strength",
    )

    # Слабый тег (strength < 0.45) не должен срабатывать в react_to_text
    t_weak = affect.tag(iid, "topic", "одуванчик", label="одуванчик", valence=0.9, arousal=0.5, now=t0)
    store.run("UPDATE affective_tags SET strength=0.30 WHERE id=?", t_weak)

    # Негативные сильные маркеры для проверки жёсткого клампа mood shift на реальном LifeSim
    affect.tag(iid, "event", "короткое замыкание", label="короткое замыкание", valence=-1.0, arousal=1.0, now=t0)
    affect.tag(iid, "place", "гараж", label="тёмный гараж", valence=-1.0, arousal=1.0, now=t0)
    affect.tag(iid, "fact", "сгоревшая плата", label="сгоревшая плата", valence=-1.0, arousal=1.0, now=t0)
    # Усилим их strength до ~0.95
    store.run("UPDATE affective_tags SET strength=0.95 WHERE instance_id=? AND valence<0", iid)

    # Проверка соматического сдвига на реальном LifeSim, не ломая sleep / charge!
    sim_st = mind.sim.get(iid)
    sim_st["act"] = {
        "id": "sleep", "name": "спит на зарядке",
        "start": t0 - 1800, "end": t0 + 7200,
        "place": "room01", "route": [["room01", t0 - 1800, t0 + 7200]], "ev": [],
    }
    sim_st["charge"] = 47.5
    sim_st["mood"] = {"v": 0.1, "a": 0.4}
    mind.sim.save(iid, sim_st)

    # Стемминг Snowball: «паяльником» матчит «паяльник», а слабый «одуванчик» отфильтровывается
    hit_pos = affect.react_to_text(iid, "Я сегодня снова сидела с паяльником и смотрела на одуванчики", sim=mind.sim, now=t0 + 120)
    st_after_pos = mind.sim.get(iid)
    dv_pos = st_after_pos["mood"]["v"] - 0.1
    da_pos = st_after_pos["mood"]["a"] - 0.4

    # Массовое срабатывание 3 сильных негативных маркеров -> кламп dv >= -0.18, da <= +0.15
    v_pre_neg = st_after_pos["mood"]["v"]
    a_pre_neg = st_after_pos["mood"]["a"]
    hit_neg = affect.react_to_text(
        iid,
        "В тёмном гараже случилось короткое замыкание и сгоревшая плата задымилась",
        sim=mind.sim,
        now=t0 + 180,
    )
    st_after_neg = mind.sim.get(iid)
    dv_neg = st_after_neg["mood"]["v"] - v_pre_neg
    da_neg = st_after_neg["mood"]["a"] - a_pre_neg

    check(
        len(hit_pos) == 1 and hit_pos[0]["id"] == t_id1
        and 0.0 < dv_pos <= 0.18 and -0.10 <= da_pos <= 0.15
        and len(hit_neg) == 3
        and -0.1801 <= dv_neg < 0.0 and -0.10 <= da_neg <= 0.1501
        and st_after_neg["act"]["id"] == "sleep"
        and st_after_neg["charge"] == 47.5,
        f"react_to_text ловит Snowball-основы, отсекает strength<0.45, держит dv({dv_neg:+.3f})/da({da_neg:+.3f}) в рамках и не ломает sleep/charge",
    )

    # somatic_bias, top, оба стиля render_prompt, decay (>7d + pruning шума + идемпотентность), list_all, delete
    bias = affect.somatic_bias(iid, "работа с паяльником", now=t0 + 180)
    p_aff_markers = affect.render_prompt(hit_pos, max_chars=220)
    p_aff_proto = affect.render_prompt(iid, "паяльником", now=t0 + 180, max_chars=260)
    check(
        bias["count"] == 1 and bias["valence"] > 0
        and len(affect.top(iid, target_type="topic", limit=5, now=t0 + 180)) >= 1
        and bool(p_aff_markers) and len(p_aff_markers) <= 220
        and bool(p_aff_proto) and len(p_aff_proto) <= 260,
        "somatic_bias, top и оба варианта AffectiveMemory.render_prompt работают в рамках max_chars",
    )

    # Шумовой тег для прунинга + недельное затухание
    t_noise = affect.tag(iid, "topic", "шумная мелочь", label="шум", valence=0.0, arousal=0.1, now=t0)
    store.run("UPDATE affective_tags SET strength=0.05 WHERE id=?", t_noise)
    s_before_decay = store.val("SELECT strength FROM affective_tags WHERE id=?", t_id1)
    # Через 3 дня (<= 7d): основной тег не трогается, но шум < 0.08 чистится
    affect.decay(iid, now=t0 + 3 * 86400)
    s_after_3d = store.val("SELECT strength FROM affective_tags WHERE id=?", t_id1)
    noise_gone = store.one("SELECT id FROM affective_tags WHERE id=?", t_noise) is None
    # Через 14 дней (> 7d): плавно затухает к полу >= 0.10; повторный вызов в тот же момент идемпотентен
    dec_14d = affect.decay(iid, now=t0 + 14 * 86400)
    s_after_14d = store.val("SELECT strength FROM affective_tags WHERE id=?", t_id1)
    dec_14d_repeat = affect.decay(iid, now=t0 + 14 * 86400)
    check(
        noise_gone
        and abs(s_after_3d - s_before_decay) < 1e-6
        and dec_14d >= 1
        and 0.10 <= s_after_14d < s_before_decay
        and dec_14d_repeat == 0
        and len(affect.list_all(iid)) >= 3
        and affect.delete(iid, t_weak)
        and not affect.delete(iid, t_weak),
        f"AffectiveMemory.decay чистит шум, затухает >7д к полу >=0.10 ({s_before_decay:.3f}->{s_after_14d:.3f}) и идемпотентен",
    )

    # ------------------------------------------------------------------
    # 4. NarrativeIdentity (#3)
    # ------------------------------------------------------------------
    i_el = narrative.touch_interest(iid, "  Радиоэлектроника ", delta=0.15, origin="chat", now=t0)
    i_el_dup = narrative.touch_interest(iid, "радиоэлектроника", delta=0.20, origin="study", now=t0 + 60)
    i_hi = narrative.touch_interest(iid, "Астрономия", delta=5.0, origin="event", now=t0)
    i_lo = narrative.touch_interest(iid, "Скучная бюрократия", delta=-5.0, origin="chat", now=t0)
    w_el = store.val("SELECT weight FROM interests WHERE id=?", i_el)
    w_hi = store.val("SELECT weight FROM interests WHERE id=?", i_hi)
    w_lo = store.val("SELECT weight FROM interests WHERE id=?", i_lo)
    check(
        i_el == i_el_dup
        and 0.70 <= w_el <= 0.80
        and w_hi == 1.0 and w_lo == 0.05,
        f"touch_interest нормализует дубли и клампит веса [0.05, 1.0] (w_el={w_el}, hi={w_hi}, lo={w_lo})",
    )

    # Затухание интересов: <= 3 дней не трогается, > 3 дней мягко затухает
    dec_i_2d = narrative.decay_interests(iid, now=t0 + 2 * 86400)
    w_el_2d = store.val("SELECT weight FROM interests WHERE id=?", i_el)
    dec_i_6d = narrative.decay_interests(iid, now=t0 + 6 * 86400)
    w_el_6d = store.val("SELECT weight FROM interests WHERE id=?", i_el)
    dec_i_6d_rep = narrative.decay_interests(iid, now=t0 + 6 * 86400)
    check(
        dec_i_2d == 0 and abs(w_el_2d - w_el) < 1e-6
        and dec_i_6d >= 1 and 0.05 <= w_el_6d < w_el
        and dec_i_6d_rep == 0
        and len(narrative.top_interests(iid, limit=8, now=t0 + 6 * 86400)) == 3,
        f"decay_interests бережёт <=3д, плавно снижает >3д ({w_el:.3f}->{w_el_6d:.3f}) и идемпотентен",
    )

    # Наполняем дневник (day + episode) и завершённую цель для консолидации главы
    store.run(
        "INSERT INTO diary(instance_id, conv_id, kind, day, text, ts) VALUES(?,?,?,?,?,?)",
        iid, None, "day", "2026-11-11", "Собирала простую схему на макетке и смотрела звёзды вечером.", t0 + 86400,
    )
    store.run(
        "INSERT INTO diary(instance_id, conv_id, kind, day, text, ts) VALUES(?,?,?,?,?,?)",
        iid, None, "episode", "2026-11-12", "Неделя прошла в спокойных опытах с электроникой и долгих разговорах.", t0 + 2 * 86400,
    )
    store.run(
        "INSERT INTO goals(instance_id, domain, title, why, priority, status, progress, created, updated, completed) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        iid, "project", "Собрать датчик температуры", "хочу мерить тепло у окна", 3, "done", 1.0,
        t0, t0 + 2 * 86400, t0 + 2 * 86400,
    )

    # Первая глава (успех)
    t_ch1 = t0 + 7 * 86400
    llm.chapter_queue.append({
        "title": "Неделя паяльника и звёздного неба",
        "summary": "Я собрала свой первый датчик температуры и много думала о том, как бережнее разговаривать с близкими. Было спокойно и любопытно.",
        "themes": ["радиоэлектроника", "астрономия", "бережный разговор"],
        "growth_notes": "Стала меньше торопиться с советами, когда собеседник устал.",
    })
    ch1 = await narrative.consolidate_chapter(iid, mind, now=t_ch1, force=False)

    # Недельный барьер: через 2 дня без force -> None!
    llm.chapter_queue.append({
        "title": "Слишком ранняя глава",
        "summary": "Эта глава не должна записаться без force.",
        "themes": ["тест"],
        "growth_notes": "",
    })
    ch_blocked = await narrative.maybe_consolidate_chapter(iid, mind, now=t_ch1 + 2 * 86400, force=False)
    # С force=True -> проходит и забирает этот ответ из очереди!
    ch_forced = await narrative.consolidate_chapter(iid, mind, now=t_ch1 + 2 * 86400, force=True)

    # Отбраковка не-русского ответа, отказа, "{}", битого JSON и исключения
    llm.chapter_queue.append({
        "title": "English chapter title",
        "summary": "This summary is written completely in English and must be rejected cleanly.",
        "themes": ["english"],
        "growth_notes": "none",
    })
    ch_en = await narrative.consolidate_chapter(iid, mind, now=t_ch1 + 10 * 86400, force=False)
    llm.chapter_queue.append({
        "title": "Отказ",
        "summary": "Я не могу вести дневник от первого лица как языковая модель.",
        "themes": [],
        "growth_notes": "",
    })
    ch_ref = await narrative.consolidate_chapter(iid, mind, now=t_ch1 + 10 * 86400, force=False)
    llm.chapter_queue.append("{}")
    ch_empty = await narrative.consolidate_chapter(iid, mind, now=t_ch1 + 10 * 86400, force=False)
    llm.chapter_queue.append(RuntimeError("boom"))
    ch_err = await narrative.consolidate_chapter(iid, mind, now=t_ch1 + 10 * 86400, force=False)

    # После >= 7 дней от ch_forced снова разрешено без force
    llm.chapter_queue.append({
        "title": "Тихие опыты и новые вопросы",
        "summary": "После сборки датчика захотелось глубже разобраться в оптике и астрономии.",
        "themes": ["оптика", "астрономия"],
        "growth_notes": "Появилось больше терпения в долгих проектах.",
    })
    ch_next = await narrative.maybe_consolidate_chapter(iid, mind, now=t_ch1 + 10 * 86400, force=False)

    p_narr = narrative.render_prompt(iid, max_chars=300)
    p_narr_proto = narrative.render_prompt(iid, now=t_ch1 + 10 * 86400, max_chars=320)
    check(
        ch1 is not None and ch1["title"] == "Неделя паяльника и звёздного неба"
        and isinstance(ch1["themes"], list) and len(ch1["themes"]) == 3
        and -1.0 <= ch1["mood_avg"] <= 1.0
        and ch_blocked is None
        and ch_forced is not None
        and ch_en is None and ch_ref is None and ch_empty is None and ch_err is None
        and ch_next is not None
        and len(narrative.list_chapters(iid)) == 3
        and len(narrative.chapters(iid, limit=2)) == 2
        and bool(p_narr) and len(p_narr) <= 300
        and bool(p_narr_proto) and len(p_narr_proto) <= 320,
        f"consolidate_chapter держит недельный барьер, force=True, фильтр языка/отказов/'{{}}'/ошибок; render_prompt={len(p_narr)} симв.",
    )

    # ------------------------------------------------------------------
    # 5. EpistemicVigilance (#4)
    # ------------------------------------------------------------------
    # Базовая карта надёжности и статусов по source_kind
    c_calc = epistemic.record_claim(iid, "Сумма 17 и 25 равна 42", source_kind="sandbox_calc", now=t0)
    c_srch = epistemic.record_claim(iid, "Температура кипения воды при нормальном давлении равна 100 градусам", source_kind="verified_search", now=t0)
    c_inf = epistemic.record_claim(iid, "Зимой заряд батареи садится быстрее на улице", source_kind="own_inference", now=t0)
    c_usr = epistemic.record_claim(iid, "Завтра в парке будет ярмарка", source_kind="user_claim", now=t0)
    c_gss = epistemic.record_claim(iid, "Кажется, в этом городе три моста", source_kind="guess", now=t0)
    c_clamped = epistemic.record_claim(iid, "Проверка клампа надёжности", source_kind="guess", reliability=9.9, now=t0)
    check(
        c_calc["status"] == "verified" and abs(c_calc["reliability"] - SOURCE_RELIABILITY["sandbox_calc"]) < 1e-6
        and c_srch["status"] == "verified" and abs(c_srch["reliability"] - SOURCE_RELIABILITY["verified_search"]) < 1e-6
        and c_inf["status"] == "unverified" and abs(c_inf["reliability"] - SOURCE_RELIABILITY["own_inference"]) < 1e-6
        and c_usr["status"] == "unverified" and abs(c_usr["reliability"] - SOURCE_RELIABILITY["user_claim"]) < 1e-6
        and c_gss["status"] == "unverified" and abs(c_gss["reliability"] - SOURCE_RELIABILITY["guess"]) < 1e-6
        and c_clamped["reliability"] == 0.99,
        "EpistemicVigilance.record_claim применяет SOURCE_RELIABILITY, статусы verified/unverified и кламп [0.05, 0.99]",
    )

    # Активный факт, заменённый факт, уверенное понятие (>=0.45) и слабое понятие (<0.45)
    store.run(
        "INSERT INTO facts(instance_id, about, text, source, ts, replaced_by) VALUES(?,?,?,?,?,NULL)",
        iid, uid, "У Алекса есть рыжий кот Барсик", "reflect", t0,
    )
    store.run(
        "INSERT INTO facts(instance_id, about, text, source, ts, replaced_by) VALUES(?,?,?,?,?,999)",
        iid, uid, "У Алекса есть синяя машина", "reflect", t0,
    )
    # Уверенное понятие (mastery >= 0.45)
    c_dns = learning.learn_concept(
        iid, "Кеширование DNS",
        summary="DNS-записи хранятся временно с TTL 3600 секунд",
        domain="tech", quality=5, now=t0,
    )
    store.run("UPDATE concepts SET mastery=0.75 WHERE id=?", c_dns)
    # Слабое понятие (mastery < 0.45 — не должно создавать конфликт)
    c_low = learning.learn_concept(
        iid, "Марсианские каналы",
        summary="На Марсе есть 500 водных каналов",
        domain="science", now=t0,
    )
    store.run("UPDATE concepts SET mastery=0.20 WHERE id=?", c_low)

    # 1) Противоречие отрицанием против активного факта
    conf_neg_fact = epistemic.detect_conflict(iid, "У Алекса никогда не было кота")
    c_disp_neg = epistemic.record_claim(iid, "У Алекса никогда не было кота", source_kind="user_claim", now=t0 + 10)
    # 2) Противоречие числом против подтверждённого epistemic_claim (100 vs 80)
    conf_num_claim = epistemic.detect_conflict(iid, "Температура кипения воды при нормальном давлении равна 80 градусам")
    c_disp_num = epistemic.record_claim(iid, "Вода кипит при нормальном давлении при 80 градусах", source_kind="user_claim", now=t0 + 20)
    # 3) Противоречие числом против уверенного concept (3600 vs 60)
    conf_num_concept = epistemic.detect_conflict(iid, "Кеширование DNS хранит записи с TTL 60 секунд")
    # 4) Заменённый факт и слабое понятие (<0.45) НЕ должны давать ложных конфликтов
    conf_replaced = epistemic.detect_conflict(iid, "У Алекса нет синей машины")
    conf_low_concept = epistemic.detect_conflict(iid, "На Марсе 10 водных каналов")
    # 5) Согласованное утверждение НЕ даёт конфликта
    conf_same = epistemic.detect_conflict(iid, "У Алекса есть рыжий кот")

    check(
        bool(conf_neg_fact) and "negation" in conf_neg_fact
        and c_disp_neg["status"] == "disputed" and bool(c_disp_neg["conflict_with"])
        and bool(conf_num_claim) and "numeric" in conf_num_claim
        and c_disp_num["status"] == "disputed"
        and bool(conf_num_concept) and "concept:numeric" in conf_num_concept
        and conf_replaced == ""
        and conf_low_concept == ""
        and conf_same == "",
        "detect_conflict ловит смену полярности и расхождение чисел по facts/concepts(>=0.45)/verified claims без ложных срабатываний",
    )

    # fact_check: переход в refuted (через search + LLM)
    llm.fc_queue.append({
        "verdict": "refuted",
        "reliability": 0.08,
        "evidence": "По данным Википедии при нормальном давлении вода кипит при 100 градусах, а не при 80.",
    })
    fc_ref = await epistemic.fact_check(iid, c_disp_num["id"], search=search, llm=llm, now=t0 + 30)

    # verify_claim (Protocol): переход в verified (через mind.search + mind.llm)
    search.queue.append("- Википедия: Скорость света в вакууме составляет примерно 299792 км/с.")
    llm.fc_queue.append({
        "verdict": "verified",
        "reliability": 0.94,
        "evidence": "Подтверждено справочными данными: скорость света в вакууме около 299792 км/с.",
    })
    fc_ver = await epistemic.verify_claim(iid, mind, "Скорость света в вакууме около 299792 км/с", now=t0 + 40)

    # Устойчивость fact_check при офлайне / ошибке search / "{}" / исключении LLM
    search.queue.append(RuntimeError("network down"))
    llm.fc_queue.append("{}")
    fc_offline = await epistemic.fact_check(iid, c_disp_neg["id"], search=search, llm=llm, now=t0 + 50)

    search.queue.append("- Википедия: В Москве протекает река Москва и множество мостов.")
    llm.fc_queue.append(RuntimeError("llm timeout"))
    fc_llm_err = await epistemic.fact_check(iid, c_gss["id"], search=search, llm=llm, now=t0 + 60)

    p_epi = epistemic.render_prompt(iid, "у Алекса нет кота и вода кипит при 80", max_chars=260)
    p_epi_clean = epistemic.render_prompt(iid, "сумма равна 42", max_chars=260)
    check(
        fc_ref["status"] == "refuted" and fc_ref["reliability"] <= 0.30 and "100" in fc_ref["evidence"]
        and fc_ver is not None and fc_ver["status"] == "verified" and fc_ver["reliability"] >= 0.90
        and fc_offline["status"] == "disputed"
        and fc_llm_err["id"] == c_gss["id"]
        and bool(p_epi) and len(p_epi) <= 260 and ("спорно" in p_epi or "опровергнуто" in p_epi)
        and p_epi_clean == ""
        and len(epistemic.list_all(iid, status="refuted")) == 1
        and len(epistemic.list_claims(iid, status="verified")) >= 3
        and epistemic.delete(iid, c_clamped["id"])
        and not epistemic.delete(iid, c_clamped["id"]),
        f"fact_check/verify_claim корректно переводят в verified/refuted, терпят офлайн/'{{}}'/ошибки; render_prompt={len(p_epi)} симв.",
    )

    # ------------------------------------------------------------------
    # 6. Изоляция instance_id (iid vs iid2) и FK-каскад при удалении
    # ------------------------------------------------------------------
    affect.tag(iid2, "topic", "секретный тег гостя", label="секрет гостя", valence=-0.8, now=t0)
    narrative.touch_interest(iid2, "Гончарное дело", delta=0.3, now=t0)
    epistemic.record_claim(iid2, "У Гостя есть собака", source_kind="verified_search", now=t0)

    check(
        all(m["target_key"] != "секретный тег гостя" for m in affect.list_all(iid))
        and affect.react_to_text(iid, "секретный тег гостя", now=t0) == []
        and all(it["topic"] != "Гончарное дело" for it in narrative.top_interests(iid))
        and narrative.list_chapters(iid2) == []
        and epistemic.detect_conflict(iid, "У Гостя нет собаки") == ""
        and all(c["claim"] != "У Гостя есть собака" for c in epistemic.list_all(iid))
        and cf.simulate_options(iid2, "устал", options=["спокойно", "резко"])["scores"][0]["reasons"] != det_res["scores"][1]["reasons"],
        "жёсткая изоляция instance_id между iid и iid2 во всех 4 модулях",
    )

    # FK ON DELETE CASCADE при удалении инстанса iid2 (проверка целостности схемы 006)
    store.run("DELETE FROM instances WHERE id=?", iid2)
    check(
        store.val("SELECT COUNT(*) FROM affective_tags WHERE instance_id=?", iid2) == 0
        and store.val("SELECT COUNT(*) FROM interests WHERE instance_id=?", iid2) == 0
        and store.val("SELECT COUNT(*) FROM life_chapters WHERE instance_id=?", iid2) == 0
        and store.val("SELECT COUNT(*) FROM epistemic_claims WHERE instance_id=?", iid2) == 0,
        "FK ON DELETE CASCADE чисто удаляет affective_tags/interests/life_chapters/epistemic_claims",
    )

    # Регрессии: record_claim(user_claim) не затирает refuted/verified, а _compare_texts не ловит ложный конфликт по ночам/часам
    fc_ref_row = epistemic.record_claim(iid, c_disp_num["claim"], source_kind="user_claim", now=t0 + 60)
    check(
        fc_ref_row["status"] == "refuted" and fc_ref_row["reliability"] <= 0.30,
        "record_claim(user_claim) не перезаписывает уже вынесенный вердикт refuted",
    )
    epistemic.record_claim(iid, "В War Dogs проводит ночи, пилотит Хавока, уже накопил 176 часов", source_kind="verified_search", now=t0 + 61)
    check(
        epistemic.detect_conflict(iid, "«как дела?» он написал в три ночи, а не в час") == "",
        "detect_conflict не даёт ложноположительного конфликта по общим временным/чатовым словам (ночи/час)",
    )

    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
