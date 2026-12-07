"""Автотесты Wave 2B расширенной когниции PUR:
CreativeStudio, SafeSandbox, SocialGraph, DynamicContextRouter, SelfDiagnostics.

    python tests/test_adv_cognition_b.py
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import random
import sys
import time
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

from pur.app import build  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.cognition.context_router import BLOCK_KEYS, DynamicContextRouter  # noqa: E402
from pur.cognition.contracts import (  # noqa: E402
    ContextRouterProto,
    CreativeStudioProto,
    SafeSandboxProto,
    SelfDiagnosticsProto,
    SocialGraphProto,
)
from pur.cognition.creativity import CreativeStudio, MAX_ARTIFACT_CHARS  # noqa: E402
from pur.cognition.diagnostics import SelfDiagnostics  # noqa: E402
from pur.cognition.sandbox import SafeSandbox  # noqa: E402
from pur.cognition.skills_lib import SkillLibrary  # noqa: E402
from pur.cognition.social_graph import SocialGraph  # noqa: E402
from pur.cognition.workspace import GlobalWorkspace  # noqa: E402
from pur.store import Store  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")


class StubCreativeLLM:
    def __init__(self):
        self.calls: list[tuple[str, list[dict]]] = []
        self.queue: list[object] = []

    def chain(self, role):
        class P:
            name = "stub"
        return [("stub-smart", P())]

    async def chat(self, role, messages, **kw):
        self.calls.append((role, messages))
        sys_txt = messages[0]["content"] if messages else ""
        if "[CREATIVE_STEP]" in sys_txt and self.queue:
            item = self.queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        return "{}"

    async def close(self):
        pass


def make_env(start_dt=None):
    start_dt = start_dt or datetime(2026, 11, 10, 14, 0, tzinfo=TZ)
    clock = FakeClock(start_dt)
    store = Store(":memory:")
    llm = StubCreativeLLM()
    mind, life = build(
        platforms={}, clock=clock, store=store, llm=llm, rng=random.Random(42)
    )
    uid = mind.ident.user_for("telegram", "111", "Алекс")
    cid = mind.ident.dm_conv(uid)
    iid = mind.ident.instance_for(uid)
    mind.sim.step(iid)
    return mind, life, store, clock, llm, uid, cid, iid


async def main() -> bool:
    ok: list[bool] = []

    def check(cond: bool, what: str):
        ok.append(bool(cond))
        print(("✓ " if cond else "✗ ") + what)

    mind, life, store, clock, llm, uid, cid, iid = make_env()
    t0 = clock.time()
    ws = GlobalWorkspace(store, clock)

    # Второй независимый инстанс для проверки instance_id изоляции.
    uid2 = mind.ident.user_for("telegram", "999", "Марина")
    mind.ident.dm_conv(uid2)
    iid2 = mind.ident.instance_for(uid2)
    mind.sim.step(iid2)

    # ------------------------------------------------------------------
    # 0. Protocol-контракты для всех 5 модулей
    # ------------------------------------------------------------------
    studio = CreativeStudio(store, clock, workspace=ws)
    sandbox = SafeSandbox()
    social = SocialGraph(store, clock, ident=mind.ident)
    router = DynamicContextRouter()
    diag = SelfDiagnostics(store, clock)

    check(
        isinstance(studio, CreativeStudioProto)
        and isinstance(sandbox, SafeSandboxProto)
        and isinstance(social, SocialGraphProto)
        and isinstance(router, ContextRouterProto)
        and isinstance(diag, SelfDiagnosticsProto),
        "все 5 модулей соответствуют @runtime_checkable Protocol-контрактам из contracts.py",
    )

    # ------------------------------------------------------------------
    # 1. CreativeStudio
    # ------------------------------------------------------------------
    # Валидация kind, shared=2 на старте, жёсткий кап <= 3 активных проектов (автопауза старейшего).
    p1 = studio.create(iid, "Заметка про фотоловушку", kind="note", steps=["набросок", "финал"], now=t0)
    p2 = studio.start_project(iid, "Эксперимент с ШИМ", kind="experiment", steps=["расчёт", "вывод"], now=t0 + 10)
    p3 = studio.create(iid, "Короткая история про озеро", kind="story", now=t0 + 20)
    p4 = studio.create(iid, "Схема башни в Minecraft", kind="mc_build", now=t0 + 30)
    p_bad_kind = studio.create(iid, "Учебный мини-проект", kind="unknown_kind", now=t0 + 40)

    active_after_5 = studio.list_all(iid, status="active")
    paused_after_5 = studio.list_all(iid, status="paused")
    row_p1 = studio.get(iid, p1)
    row_p2 = studio.get(iid, p2)
    row_p4 = studio.get(iid, p4)
    row_bad = studio.get(iid, p_bad_kind)
    check(
        len(active_after_5) == 3
        and len(paused_after_5) == 2
        and row_p1["status"] == "paused"
        and row_p2["status"] == "paused"
        and row_p4["status"] == "active" and row_p4["shared"] == 2 and row_p4["kind"] == "mc_build"
        and row_bad["kind"] == "note",
        "CreativeStudio держит <= 3 активных проектов (автопауза старейших), валидирует kind и ставит shared=2",
    )

    # Удаляем проекты первого набора и проверяем spark -> step -> finish
    for pr in studio.list_projects(iid, limit=20):
        studio.delete(iid, pr["id"])
    check(len(studio.list_all(iid)) == 0, "CreativeStudio.delete очищает проекты инстанса")

    # Засеем интересы и понятия для spark-режима
    store.run(
        "INSERT INTO interests(instance_id, topic, norm_topic, weight, origin, last_engaged, created) "
        "VALUES(?,?,?,?,?,?,?)",
        iid, "Радиоэлектроника", "радиоэлектроника", 0.85, "chat", t0, t0,
    )
    store.run(
        "INSERT INTO concepts(instance_id, name, norm_name, domain, summary, gaps, created, updated) "
        "VALUES(?,?,?,?,?,?,?,?)",
        iid, "Фильтр нижних частот", "фильтр нижних частот", "tech",
        "RC-цепочка пропускает низкие частоты и режет шум", "[]", t0, t0,
    )

    # 1) Spark нового мини-проекта (активных 0 -> mode='start')
    llm.queue.append({
        "title": "Полевая заметка про RC-фильтры",
        "kind": "note",
        "step_done": 0,
        "artifact_append": "Собрала набросок про то, как простой RC-фильтр спасает датчик от дребезга.",
        "finished": False,
        "new_steps": ["Сделать набросок идеи", "Посчитать частоту среза", "Оформить вывод"],
        "workspace_note": "начала заметку про RC-фильтры для датчиков",
    })
    res_spark = await studio.advance_project(iid, mind, now=t0 + 100)
    check(
        res_spark is not None
        and res_spark["mode"] == "start"
        and res_spark["status"] == "active"
        and res_spark["shared"] == 2
        and len(res_spark["steps"]) == 3
        and res_spark["steps"][0]["done"] is True
        and "RC-фильтр" in res_spark["artifact"]
        and any(it["slot"] == "creative" for it in ws.snapshot(iid, t0 + 100)),
        "advance_project запускает новый мини-проект (start), пишет черновик и кладёт заметку в workspace",
    )

    # 2) Продвижение шага + завершение через Protocol-метод step() -> status='done', completed=now, shared=0
    pid_live = res_spark["id"]
    huge_chunk = "А" * 5000  # проверка безопасного ограничения <= MAX_ARTIFACT_CHARS (4000)
    llm.queue.append({
        "title": "Полевая заметка про RC-фильтры",
        "kind": "note",
        "step_done": 1,
        "artifact_append": huge_chunk,
        "finished": False,
        "new_steps": [],
        "workspace_note": "дополнила расчётом частоты среза",
    })
    res_step1 = await studio.step(iid, mind, project_id=pid_live, now=t0 + 200)
    check(
        res_step1 is not None
        and res_step1["mode"] == "step"
        and res_step1["steps"][1]["done"] is True
        and len(res_step1["artifact"]) <= MAX_ARTIFACT_CHARS
        and res_step1["status"] == "active"
        and res_step1["shared"] == 2,
        f"step() продвигает проект, отмечает step_done и ограничивает артефакт ({len(res_step1['artifact'])} <= {MAX_ARTIFACT_CHARS})",
    )

    # Дневной лимит agi.max_creative_day=2 должен заблокировать 3-й шаг при force=False, но пропустить force=True
    r_capped = await studio.advance_project(iid, mind, now=t0 + 250, project_id=pid_live, force=False)
    check(r_capped is None, "agi.max_creative_day блокирует лишние автономные шаги при force=False")

    llm.queue.append({
        "title": "Полевая заметка про RC-фильтры",
        "kind": "note",
        "step_done": 2,
        "artifact_append": "Итог: f_c = 1 / (2 * pi * R * C), удобно и надёжно.",
        "finished": True,
        "new_steps": [],
        "workspace_note": "закончила заметку про RC-фильтры, можно поделиться",
    })
    res_done = await studio.advance_project(iid, mind, now=t0 + 300, project_id=pid_live, force=True)
    prompt_cre = studio.render_prompt(iid, max_chars=240)
    check(
        res_done is not None
        and res_done["status"] == "done"
        and res_done["completed"] == t0 + 300
        and res_done["shared"] == 0
        and res_done["steps"][2]["done"] is True
        and len(prompt_cre) <= 240
        and "RC-фильтры" in prompt_cre
        and "готово" in prompt_cre,
        "finished=True переводит проект в status='done', completed=now, shared=0; render_prompt укладывается в лимит",
    )

    # Устойчивость к "{}", битому JSON и исключению модели
    llm.queue.append("{}")
    r_empty = await studio.advance_project(iid, mind, now=t0 + 310, force=True)
    llm.queue.append("невалидный json {{{")
    r_bad_json = await studio.advance_project(iid, mind, now=t0 + 320, force=True)
    llm.queue.append(RuntimeError("upstream 503"))
    r_exc = await studio.advance_project(iid, mind, now=t0 + 330, force=True)
    check(
        r_empty is None and r_bad_json is None and r_exc is None,
        "CreativeStudio чисто переносит '{}', битый JSON и исключение модели",
    )

    # ------------------------------------------------------------------
    # 2. SafeSandbox: точные вычисления + полная блокировка побегов и DoS
    # ------------------------------------------------------------------
    r_ohm = sandbox.run("U = 12.0\nR = 470.0\nI_mA = (U / R) * 1000\nround(I_mA, 2)")
    check(
        r_ohm["ok"] is True and r_ohm["result"] == "25.53" and r_ohm["error"] == "" and r_ohm["steps"] > 0,
        f"SafeSandbox точно считает закон Ома (I={r_ohm['result']} мА, steps={r_ohm['steps']})",
    )

    r_phys = sandbox.evaluate("h = 0.5 * g * (3 ** 2)\nE = h_planck * c / 500e-9\nround(h, 4), round(E * 1e19, 3)")
    check(
        r_phys["ok"] is True and "44.1299" in r_phys["result"] and "3.973" in r_phys["result"],
        f"SafeSandbox поддерживает физические константы (g, h_planck, c): {r_phys['result']}",
    )

    r_stat = sandbox.run(
        "vals = [10, 12, 15, 18, 25]\n"
        "m = mean(vals)\n"
        "med = median(vals)\n"
        "sd = round(stdev(vals), 3)\n"
        "print(f'mean={m}, med={med}, sd={sd}')\n"
        "round(sqrt(144) + factorial(5) + gcd(48, 18) + lcm(6, 8) + degrees(pi/2), 1)"
    )
    # 12 + 120 + 6 + 24 + 90 = 252.0
    check(
        r_stat["ok"] is True
        and r_stat["result"] == "252.0"
        and "mean=16" in r_stat["output"]
        and "med=15" in r_stat["output"],
        f"SafeSandbox поддерживает math/statistics/f-строки/print: res={r_stat['result']} out={r_stat['output']!r}",
    )

    r_loop = sandbox.run(
        "def fib(n):\n"
        "    if n <= 1:\n"
        "        return n\n"
        "    a, b = 0, 1\n"
        "    for _ in range(n - 1):\n"
        "        a, b = b, a + b\n"
        "    return b\n"
        "xs = [fib(k) for k in range(1, 8)]\n"
        "d = {'sum': sum(xs), 'max': max(xs)}\n"
        "xs.append(d.get('sum'))\n"
        "', '.join([str(x) for x in xs])"
    )
    check(
        r_loop["ok"] is True and r_loop["result"] == "1, 1, 2, 3, 5, 8, 13, 33",
        f"SafeSandbox поддерживает def, циклы, comprehensions и безопасные методы list/dict/str: {r_loop['result']}",
    )

    r_methods = sandbox.run(
        "s = '  Привет, МИР  '.strip().lower()\n"
        "parts = s.split(', ')\n"
        "d = {'a': 3, 'b': 1, 'c': 2}\n"
        "ordered = sorted(d.items(), key=lambda kv: kv[1])\n"
        "ordered[0][0] + ':' + parts[1].upper()"
    )
    check(
        r_methods["ok"] is True and r_methods["result"] == "b:МИР",
        f"SafeSandbox поддерживает безопасный lambda в sorted() и строковые методы: {r_methods['result']}",
    )

    # Полный набор атак на песочницу — КАЖДАЯ обязана завершиться ok=False!
    attacks: list[tuple[str, str]] = [
        ("dunder __subclasses__", "().__class__.__bases__[0].__subclasses__()"),
        ("dunder __mro__", "(1).__class__.__mro__"),
        ("str.format escape", "'{0.__class__}'.format(())"),
        ("import os", "import os\nos.system('echo pwn')"),
        ("from sys import", "from sys import modules"),
        ("__import__", "__import__('os')"),
        ("open file", "open('/etc/passwd').read()"),
        ("eval call", "eval('2+2')"),
        ("exec call", "exec('x=1')"),
        ("getattr bypass", "getattr([], '__class__')"),
        ("class def", "class Hack:\n    pass"),
        ("pow 10**1000000", "10**1000000"),
        ("pow() huge exp", "pow(10, 1000000)"),
        ("chained pow bomb", "(10**500)**1000"),
        ("shift bomb", "1 << 100000"),
        ("str mult bomb", "'a' * 100000"),
        ("list mult bomb", "[0] * 100000"),
        ("infinite while True", "while True:\n    pass"),
        ("deep recursion", "def f(n):\n    return f(n + 1)\nf(0)"),
        ("oversized range", "range(1000000)"),
        ("oversized factorial", "factorial(500)"),
        ("oversized code len", "x = 1\n" * 500),
        ("try/except forbidden", "try:\n    x = 1\nexcept:\n    x = 2"),
        ("with forbidden", "with open('a') as f:\n    pass"),
        ("global forbidden", "global x"),
        ("async forbidden", "async def f():\n    return 1"),
        ("yield forbidden", "def g():\n    yield 1"),
        ("fn __globals__", "def f():\n    return 1\nf.__globals__"),
        ("str.replace bomb", "('a' * 1000).replace('a', 'b' * 1000)"),
        ("cyclic list eq", "a = []\na.append(a)\nb = []\nb.append(b)\na == b"),
    ]
    failed_blocks = []
    t_sec0 = time.monotonic()
    for label, payload in attacks:
        res = sandbox.run(payload, timeout_sec=0.3)
        if res["ok"] is not False or not res["error"]:
            failed_blocks.append((label, res))
    sec_elapsed = time.monotonic() - t_sec0
    check(
        len(failed_blocks) == 0 and sec_elapsed < 1.5,
        f"SafeSandbox заблокировал все {len(attacks)}/{len(attacks)} атак побега/DoS за {sec_elapsed:.3f} с"
        + (f" (пропущены: {failed_blocks})" if failed_blocks else ""),
    )

    ok_val_good, _ = sandbox.validate_ast("x = 2 + 2\nx * 3")
    ok_val_bad, err_val_bad = sandbox.validate_ast("import os")
    check(
        ok_val_good is True and ok_val_bad is False and bool(err_val_bad),
        "SafeSandbox.validate_ast чисто различает безопасный и запрещённый AST",
    )

    # ------------------------------------------------------------------
    # 3. SocialGraph
    # ------------------------------------------------------------------
    u_alex = uid
    u_max = mind.ident.user_for("telegram", "301", "Макс")
    u_lena = mind.ident.user_for("telegram", "302", "Лена")
    g_chat = mind.ident.chat("telegram", "-100500", "group", "Клуб паяльников", u_alex)
    g_cid = int(g_chat["conv_id"])

    # Канонизация user_a < user_b и запрет self-edge
    social.observe_group_message(
        iid, g_cid, u_max, "Макс",
        "Спасибо за схему, отлично выручил! 🔥",
        reply_to_user_id=u_alex, now=t0,
    )
    social.observe_group_message(
        iid, g_cid, u_alex, "Алекс",
        "Всегда пожалуйста, бро! Классная плата получилась",
        reply_to_user_id=u_max, now=t0 + 10,
    )
    social.observe_group_message(
        iid, g_cid, u_alex, "Алекс",
        "сам себе отвечаю",
        reply_to_user_id=u_alex, now=t0 + 15,
    )
    edges_am = social.edges_for(iid, g_cid)
    check(
        len(edges_am) == 1
        and edges_am[0]["user_a"] < edges_am[0]["user_b"]
        and edges_am[0]["interactions"] == 2
        and edges_am[0]["affinity"] > 0.60
        and edges_am[0]["user_a_name"] in ("Алекс", "Макс")
        and edges_am[0]["user_b_name"] in ("Алекс", "Макс"),
        f"SocialGraph канонизирует user_a<user_b, блокирует self-edge и растит affinity ({edges_am[0]['affinity']})",
    )

    # Banter, tense, детекция знатока и канального мема через observe_group_messages()
    batch = [
        {
            "user_id": u_max, "user_name": "Макс",
            "text": "Для STM32 лучше поставь подтягивающий резистор 10 кОм, а питание развяжи конденсатором и проверь осциллографом",
            "reply_to_user_id": u_alex, "ts": t0 + 30,
        },
        {
            "user_id": u_lena, "user_name": "Лена",
            "text": "Ахаха, опять легендарный «красный чайник» в деле 😂",
            "reply_to_user_id": u_max, "ts": t0 + 40,
        },
        {
            "user_id": u_alex, "user_name": "Алекс",
            "text": "Ну да, без «красный чайник» вечер не начинается)))",
            "reply_to_user_id": u_lena, "ts": t0 + 50,
        },
        {
            "user_id": u_max, "user_name": "Макс",
            "text": "красный чайник снова победил паяльник ахаха",
            "reply_to_user_id": u_lena, "ts": t0 + 60,
        },
        {
            "user_id": u_lena, "user_name": "Лена",
            "text": "Хватит спорить, ты не прав, это полная чушь и бред!",
            "reply_to_user_id": u_alex, "ts": t0 + 70,
        },
    ]
    social.observe_group_messages(iid, g_cid, batch, now=t0 + 80)
    prof = social.group_profile(iid, g_cid)
    snap = social.snapshot(iid, conv_id=g_cid)
    g_prompt = social.render_group_prompt(iid, g_cid, speakers=[u_max, u_lena], max_chars=300)
    p_prompt = social.render_prompt(iid, g_cid, active_user_ids=[u_max], max_chars=280)

    max_lena_edge = next(
        (e for e in snap["edges"] if {e["user_a"], e["user_b"]} == {u_max, u_lena}), None
    )
    alex_lena_edge = next(
        (e for e in snap["edges"] if {e["user_a"], e["user_b"]} == {u_alex, u_lena}), None
    )
    check(
        "электроника" in prof["experts"]
        and prof["experts"]["электроника"]["name"] == "Макс"
        and any("красный чайник" in m.lower() for m in prof["memes"])
        and bool(prof["vibe"])
        and max_lena_edge is not None and max_lena_edge["relation"] == "banter"
        and alex_lena_edge is not None and alex_lena_edge["relation"] == "tense"
        and len(g_prompt) <= 300 and "КОНТЕКСТ ГРУППЫ:" in g_prompt and "Макс" in g_prompt
        and len(p_prompt) <= 280,
        f"SocialGraph определяет знатока (электроника->Макс), мемы ({prof['memes']}), banter/tense и рендерит промпт ({len(g_prompt)} симв.)",
    )

    # ------------------------------------------------------------------
    # 4. DynamicContextRouter
    # ------------------------------------------------------------------
    m_cas = router.classify("привет, как дела? норм всё")
    m_emo = router.classify("что-то так устал сегодня, тяжело на душе и тревожно")
    m_emo_tom = router.classify("сижу молчу", tom_mood="stressed")
    m_emo_conf = router.classify("нам надо поговорить", has_conflict=True)
    m_tech = router.classify("посчитай ток через резистор 470 Ом при 12 вольт и проверь python скрипт")
    m_learn = router.classify("объясни, как работает ПИД-регулятор и в чём разница с обычным термостатом?")
    m_game = router.classify("добудь железную руду в майнкрафте и сделай кирку")
    m_game_act = router.classify("ну поехали", active_game="chess")
    m_grp = router.classify("ребят, кто сегодня вечером свободен?", is_group=True)

    check(
        m_cas == "casual"
        and m_emo == "emotional"
        and m_emo_tom == "emotional"
        and m_emo_conf == "emotional"
        and m_tech == "technical"
        and m_learn == "learning"
        and m_game == "game"
        and m_game_act == "game"
        and m_grp == "group",
        f"DynamicContextRouter точно классифицирует все 6 режимов ({m_cas}/{m_emo}/{m_tech}/{m_learn}/{m_game}/{m_grp})",
    )

    # Проверка скорости (< 1 мс на классификацию)
    t_r0 = time.perf_counter()
    for _ in range(500):
        router.classify("объясни как работает python и резистор на 10 кОм")
    per_call_ms = (time.perf_counter() - t_r0) * 1000.0 / 500.0
    check(per_call_ms < 1.0, f"DynamicContextRouter.classify работает за {per_call_ms:.4f} мс (< 1 мс)")

    alloc_cas = router.allocate("casual")
    alloc_tech = router.allocate("technical")
    alloc_emo = router.allocate("emotional")
    alloc_learn = router.allocate("learning")
    alloc_game = router.allocate("game")
    alloc_grp = router.allocate("group")
    check(
        all(k in alloc_cas for k in (*BLOCK_KEYS, "total_cap"))
        and alloc_cas["total_cap"] == 900
        and alloc_emo["total_cap"] == 1650
        and alloc_tech["total_cap"] == 1800
        and alloc_learn["total_cap"] == 1800
        and alloc_game["total_cap"] == 1550
        and alloc_grp["total_cap"] == 1350 and alloc_grp["tom"] == 0 and alloc_grp["social"] > 0
        and alloc_cas["total_cap"] < alloc_emo["total_cap"] < alloc_tech["total_cap"],
        "DynamicContextRouter.allocate задаёт точные бюджеты по всем 6 режимам (casual=900 < emotional=1650 < technical=1800, group tom=0)",
    )

    sample_blocks = {k: f"[{k.upper()}] " + ("Подробный контекст блока. " * 25) for k in BLOCK_KEYS}
    txt_cas, meta_cas = router.assemble("casual", sample_blocks)
    txt_tech, meta_tech = router.assemble("technical", sample_blocks)
    txt_emo, meta_emo = router.assemble("emotional", sample_blocks)
    txt_grp, meta_grp = router.assemble("group", sample_blocks)
    check(
        len(txt_cas) <= alloc_cas["total_cap"]
        and len(txt_tech) <= alloc_tech["total_cap"]
        and len(txt_emo) <= alloc_emo["total_cap"]
        and len(txt_grp) <= alloc_grp["total_cap"]
        and meta_cas["chars"] == len(txt_cas)
        and len(txt_cas) < len(txt_tech)
        and len(txt_cas) < len(txt_emo)
        and "learning" not in meta_cas["included"]
        and "learning" in meta_tech["included"]
        and "tom" in meta_emo["included"]
        and "social" in meta_grp["included"]
        and "tom" not in meta_grp["included"],
        f"assemble() соблюдает поблочные и общие капы (casual={len(txt_cas)}, emo={len(txt_emo)}, tech={len(txt_tech)}, group={len(txt_grp)})",
    )

    # Protocol-методы classify_intent, select_blocks, render
    intent_vec = router.classify_intent("посчитай ток через резистор 100 Ом", conv_kind="dm")
    sel = router.select_blocks(sample_blocks, intent_vec, total_budget=1000)
    rendered = router.render(sample_blocks, "привет, как дела?", conv_kind="dm", total_budget=1800)
    check(
        max(intent_vec, key=intent_vec.get) == "technical"
        and len("\n\n".join(v for _, v in sel)) <= 1000
        and len(rendered) <= 900,
        "ContextRouterProto (classify_intent, select_blocks, render) работает согласованно и соблюдает бюджет",
    )

    # ------------------------------------------------------------------
    # 5. SelfDiagnostics
    # ------------------------------------------------------------------
    # Подготовим навык и ошибку предсказания для агрегации
    sk = SkillLibrary(store, clock)
    sk.register(iid, "mc", "Тест навык", "добыть уголь", steps=["mine"], success=True, now=t0)
    store.run(
        "INSERT INTO prediction_errors(instance_id, domain, expected, actual, surprise, resolved, ts) "
        "VALUES(?,?,?,?,?,?,?)",
        iid, "social", "ожидала шутку", "ответил серьёзно", 0.6, 0, t0 - 100,
    )

    # День 1: здоровый день -> budget_scale = 1.0
    d1_ts = t0
    for k in range(5):
        store.run(
            "INSERT INTO llm_calls(ts, role, model, provider, ok, latency, ptok, ctok, err) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            d1_ts - 60 * (k + 1), "chat", "good-model", "main", 1, 1.2, 100, 50, None,
        )
    r_d1 = diag.run_daily(iid, mind, now=d1_ts)
    check(
        r_d1["llm_calls"] == 5
        and r_d1["llm_fail_rate"] == 0.0
        and r_d1["budget_scale"] == 1.0
        and r_d1["problem_models"] == []
        and r_d1["pred_errors"] == 1
        and r_d1["skill_success_rate"] == 1.0
        and diag.current_budget_scale(iid) == 1.0,
        f"SelfDiagnostics на здоровом дне даёт budget_scale=1.0, pred_errors=1, skill_success_rate=1.0",
    )

    # День 2: всплеск HTTP 503 на flaky-model (5 из 6 сбоев) + 2 OK на good-model -> fail_rate=5/8=0.625, budget_scale=0.35!
    d2_ts = t0 + 86400
    for k in range(5):
        store.run(
            "INSERT INTO llm_calls(ts, role, model, provider, ok, latency, ptok, ctok, err) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            d2_ts - 100 - k * 10, "smart", "flaky-model", "main", 0, 5.0, 0, 0, "HTTP 503 Service Unavailable",
        )
    store.run(
        "INSERT INTO llm_calls(ts, role, model, provider, ok, latency, ptok, ctok, err) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        d2_ts - 200, "smart", "flaky-model", "main", 1, 2.0, 80, 40, None,
    )
    for k in range(2):
        store.run(
            "INSERT INTO llm_calls(ts, role, model, provider, ok, latency, ptok, ctok, err) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            d2_ts - 300 - k * 10, "chat", "good-model", "main", 1, 1.0, 80, 40, None,
        )
    # Модель с 2 ошибками (< 3 вызовов) НЕ должна попадать в problem_models
    for k in range(2):
        store.run(
            "INSERT INTO llm_calls(ts, role, model, provider, ok, latency, ptok, ctok, err) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            d2_ts - 400 - k * 10, "chat", "tiny-model", "main", 0, 1.0, 0, 0, "bad reply",
        )
    r_d2 = diag.collect_daily(iid, mind=None, now=d2_ts)  # проверяем и работу без mind!
    check(
        r_d2["budget_scale"] == 0.35
        and "flaky-model" in r_d2["problem_models"]
        and "good-model" not in r_d2["problem_models"]
        and "tiny-model" not in r_d2["problem_models"]
        and diag.current_budget_scale(iid) == 0.35
        and diag.budget_scale(iid) == 0.35,
        f"SelfDiagnostics при 503-всплеске снижает budget_scale до {r_d2['budget_scale']} и помечает problem_models={r_d2['problem_models']}",
    )

    # При выключенном тумблере agi.auto_budget -> current_budget_scale всегда 1.0
    store.set_setting("agi.auto_budget", "0")
    scale_disabled = diag.current_budget_scale(iid)
    store.set_setting("agi.auto_budget", "1")
    check(scale_disabled == 1.0 and diag.current_budget_scale(iid) == 0.35,
          "agi.auto_budget=0 возвращает budget_scale=1.0, при включении восстанавливается текущий масштаб")

    # Дни 3..8: плавное восстановление и проверка 7-дневного timeline() по возрастанию дат
    rec_scales = []
    for day_idx in range(3, 9):
        dts = t0 + (day_idx - 1) * 86400
        for k in range(4):
            store.run(
                "INSERT INTO llm_calls(ts, role, model, provider, ok, latency, ptok, ctok, err) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                dts - 60 * (k + 1), "chat", "good-model", "main", 1, 1.0, 100, 40, None,
            )
        r = diag.run_daily(iid, mind=None, now=dts)
        rec_scales.append(r["budget_scale"])

    tl7 = diag.timeline(iid, days=7)
    hist14 = diag.history(iid, days=14)
    lat = diag.latest(iid)
    days_order = [row["day"] for row in tl7]
    check(
        rec_scales[0] > 0.35 and rec_scales[0] < 1.0
        and rec_scales[-1] == 1.0
        and len(tl7) == 7
        and len(hist14) == 8
        and days_order == sorted(days_order)
        and lat is not None and lat["day"] == tl7[-1]["day"],
        f"SelfDiagnostics плавно восстанавливает budget_scale (0.35 -> {rec_scales[:3]} -> 1.0), timeline(7) отсортирован хронологически",
    )

    # Проверка порогов budget_scale: 0.6 при 30%..49% сбоев (без 503-всплеска) и 0.25 при >= 75% сбоев
    d_mod_ts = t0 + 10 * 86400
    for k in range(3):
        store.run(
            "INSERT INTO llm_calls(ts, role, model, provider, ok, latency, ptok, ctok, err) VALUES(?,?,?,?,?,?,?,?,?)",
            d_mod_ts - 10 - k, "chat", "mod-model", "main", 0, 1.0, 0, 0, "bad json",
        )
    for k in range(7):
        store.run(
            "INSERT INTO llm_calls(ts, role, model, provider, ok, latency, ptok, ctok, err) VALUES(?,?,?,?,?,?,?,?,?)",
            d_mod_ts - 50 - k, "chat", "mod-model", "main", 1, 1.0, 50, 20, None,
        )
    r_mod = diag.run_daily(iid2, mind=None, now=d_mod_ts)

    d_sev_ts = t0 + 11 * 86400
    for k in range(4):
        store.run(
            "INSERT INTO llm_calls(ts, role, model, provider, ok, latency, ptok, ctok, err) VALUES(?,?,?,?,?,?,?,?,?)",
            d_sev_ts - 10 - k, "smart", "dead-model", "main", 0, 10.0, 0, 0, "HTTP 503",
        )
    r_sev = diag.run_daily(iid2, mind=None, now=d_sev_ts)
    check(
        r_mod["budget_scale"] == 0.6 and r_sev["budget_scale"] == 0.25 and "dead-model" in r_sev["problem_models"],
        f"SelfDiagnostics выдерживает пороги budget_scale (30%->{r_mod['budget_scale']}, >=75%->{r_sev['budget_scale']})",
    )

    # ------------------------------------------------------------------
    # 6. Строгая изоляция по instance_id во всех БД-модулях
    # ------------------------------------------------------------------
    p_iso = studio.create(iid2, "Проект Марины", kind="idea", now=t0)
    r_diag2 = diag.run_daily(iid2, mind=None, now=d2_ts)
    check(
        all(p["id"] != p_iso for p in studio.list_all(iid))
        and studio.delete(iid, p_iso) is False
        and studio.get(iid2, p_iso) is not None
        and len(social.edges_for(iid2, g_cid)) == 0
        and social.snapshot(iid2)["edges"] == []
        and len(diag.timeline(iid2, days=7)) == 3
        and len(diag.timeline(iid, days=7)) == 7
        and r_diag2["instance_id"] == iid2,
        "CreativeStudio, SocialGraph и SelfDiagnostics строго изолированы по instance_id",
    )

    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
