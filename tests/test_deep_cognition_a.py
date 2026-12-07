"""Автотесты Wave 2A глубокой когниции PUR:
CognitiveEventBus, System2Deliberator, DeepResearcher (+ SSRF fetch_page_text), ProspectiveMemory.

    python tests/test_deep_cognition_a.py
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import sys
from datetime import datetime, timedelta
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
from pur.cognition.contracts import (  # noqa: E402
    DeepResearchProto,
    DeliberationProto,
    EventBusProto,
    ProspectiveMemoryProto,
)
from pur.cognition.deliberation import System2Deliberator  # noqa: E402
from pur.cognition.epistemic import EpistemicVigilance  # noqa: E402
from pur.cognition.event_bus import KNOWN_EVENT_TYPES, CognitiveEventBus  # noqa: E402
from pur.cognition.learning import LearningEngine  # noqa: E402
from pur.cognition.prospective import (  # noqa: E402
    ProspectiveMemory,
    compute_next_due,
    validate_schedule,
)
from pur.cognition.research import (  # noqa: E402
    DeepResearcher,
    fetch_page_text,
    html_to_text,
    is_safe_public_url,
)
from pur.cognition.workspace import GlobalWorkspace  # noqa: E402
from pur.store import Store  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")


class StubDeepLLM:
    def __init__(self):
        self.calls: list[tuple[str, list[dict]]] = []
        self.s2_queue: list[object] = []
        self.plan_queue: list[object] = []
        self.synth_queue: list[object] = []

    def chain(self, role):
        class P:
            name = "stub"
        return [("stub-smart", P())]

    async def chat(self, role, messages, **kw):
        self.calls.append((role, messages))
        sys_txt = messages[0]["content"] if messages else ""
        if "[SYSTEM2_DEBATE]" in sys_txt and self.s2_queue:
            item = self.s2_queue.pop(0)
        elif "[RESEARCH_PLAN]" in sys_txt and self.plan_queue:
            item = self.plan_queue.pop(0)
        elif "[RESEARCH_SYNTH]" in sys_txt and self.synth_queue:
            item = self.synth_queue.pop(0)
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
        self.default = (
            "- Википедия: Резонанс в RLC-контуре возникает при равенстве реактивных сопротивлений "
            "индуктивности и ёмкости на частоте f = 1 / (2*pi*sqrt(L*C))."
        )

    async def find(self, query):
        self.queries.append(query)
        if self.queue:
            item = self.queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return str(item)
        return self.default


class SpyHttpResponse:
    def __init__(self, text: str, status_code: int = 200, content_type: str = "text/html; charset=utf-8"):
        self.status_code = status_code
        self.headers = {"content-type": content_type}
        self.content = text.encode("utf-8")
        self.text = text


class SpyHttpClient:
    def __init__(self, responses: dict[str, SpyHttpResponse] | None = None):
        self.calls: list[str] = []
        self.responses = responses or {}

    async def get(self, url: str, timeout: float = 10.0):
        self.calls.append(url)
        if url in self.responses:
            return self.responses[url]
        return SpyHttpResponse("<html><title>Default</title><body><p>Ok</p></body></html>")


def make_env(start_dt=None):
    # 2026-11-10 — вторник (weekday == 1), 14:00 МСК.
    start_dt = start_dt or datetime(2026, 11, 10, 14, 0, tzinfo=TZ)
    clock = FakeClock(start_dt)
    store = Store(":memory:")
    llm = StubDeepLLM()
    search = StubSearch()
    mind, life = build(
        platforms={}, clock=clock, store=store, llm=llm, search=search, rng=random.Random(91)
    )
    uid = mind.ident.user_for("telegram", "111", "Алекс")
    cid = mind.ident.dm_conv(uid)
    iid = mind.ident.instance_for(uid)
    mind.sim.step(iid)

    uid2 = mind.ident.user_for("telegram", "999", "Кира")
    cid2 = mind.ident.dm_conv(uid2)
    iid2 = mind.ident.instance_for(uid2)
    mind.sim.step(iid2)

    return mind, life, store, clock, llm, search, uid, cid, iid, uid2, cid2, iid2


async def main() -> bool:
    ok: list[bool] = []

    def check(cond: bool, what: str):
        ok.append(bool(cond))
        print(("✓ " if cond else "✗ ") + what)

    mind, life, store, clock, llm, search, uid, cid, iid, uid2, cid2, iid2 = make_env()
    t0 = clock.time()

    # ------------------------------------------------------------------
    # 0. Схема 007, Protocol-контракты и форматирование промптов
    # ------------------------------------------------------------------
    tables = {
        r["name"] for r in store.all("SELECT name FROM sqlite_master WHERE type='table'")
    }
    check(
        {"cognition_events", "research_sessions", "prospective_items"}.issubset(tables)
        and store.val("PRAGMA foreign_keys") == 1,
        "миграция 007_deep_cognition.sql создаёт таблицы и держит PRAGMA foreign_keys=ON",
    )

    ws = GlobalWorkspace(store, clock)
    learning = LearningEngine(store, clock, workspace=ws)
    epistemic = EpistemicVigilance(store, clock)

    bus = CognitiveEventBus(store, clock)
    delib = System2Deliberator(store, clock)
    researcher = DeepResearcher(
        store, clock, workspace=ws, learning=learning, epistemic=epistemic, event_bus=bus
    )
    prospective = ProspectiveMemory(store, clock)

    check(
        isinstance(bus, EventBusProto)
        and isinstance(delib, DeliberationProto)
        and isinstance(researcher, DeepResearchProto)
        and isinstance(prospective, ProspectiveMemoryProto),
        "все 4 модуля соответствуют @runtime_checkable Protocol-контрактам из contracts.py",
    )

    # Проверка форматирования промптов Wave 1 без KeyError.
    p_s2 = prompts.SYSTEM2.format(
        name="Пур", situation="DM", user_text="тест", tom="-", beliefs="-", conflicts="-", affect="-"
    )
    p_rp = prompts.RESEARCH_PLAN.format(hop=1, max_hops=3, topic="RLC", known="-", gaps="-")
    p_rs = prompts.RESEARCH_SYNTH.format(topic="RLC", previous_summary="-", gaps="-", sources="-")
    check(
        "[SYSTEM2_DEBATE]" in p_s2 and "[RESEARCH_PLAN]" in p_rp and "[RESEARCH_SYNTH]" in p_rs,
        "промпты SYSTEM2 / RESEARCH_PLAN / RESEARCH_SYNTH корректно форматируются",
    )

    # ------------------------------------------------------------------
    # 1. CognitiveEventBus: подписки, wildcard, изоляция ошибок, лимит рекурсии, pruning
    # ------------------------------------------------------------------
    seen_exact: list[dict] = []
    seen_wild: list[tuple[int, dict]] = []

    bus.subscribe("concept_learned", "exact_obs", lambda ev: seen_exact.append(ev))
    # Проверка порядка EventBusProto: subscribe(event_type, handler, name) + 2-арг обработчик (iid, payload)
    bus.subscribe("*", lambda inst_id, pl: seen_wild.append((inst_id, pl)), "wild_obs")
    # Обработчик, который явно отказывается реагировать (возвращает False)
    bus.subscribe("concept_learned", "noop_handler", lambda ev: False)
    # Обработчик, который падает с исключением — не должен ломать остальных!
    def _boom(ev):
        raise RuntimeError("boom in handler")

    bus.subscribe("concept_learned", "broken_handler", _boom)

    ev1 = bus.emit(iid, "concept_learned", "learning", {"name": "ШИМ"}, now=t0)
    check(
        ev1["id"] > 0
        and ev1["source"] == "learning"
        and ev1["payload"] == {"name": "ШИМ"}
        and ev1["handled_by"] == ["exact_obs", "wild_obs"]
        and len(seen_exact) == 1
        and len(seen_wild) == 1 and seen_wild[0] == (iid, {"name": "ШИМ"}),
        "EventBus: exact + wildcard '*', изоляция падающего и False-обработчиков, точный handled_by",
    )

    # Проверка порядка аргументов EventBusProto: emit(iid, event_type, payload, source, now)
    ev2 = bus.emit(iid, "belief_revised", {"rule": "не спешить"}, source="beliefs", now=t0 + 1)
    check(
        ev2["id"] > 0
        and ev2["source"] == "beliefs"
        and ev2["payload"] == {"rule": "не спешить"}
        and ev2["handled_by"] == ["wild_obs"]
        and len(KNOWN_EVENT_TYPES) >= 11,
        "EventBus: поддерживает порядок аргументов EventBusProto и известные типы событий",
    )

    # Защита от бесконечного цикла: взаимная рекурсия ping <-> pong без явного _depth
    # должна оборваться ровно на max_depth == 3 (глубины 0, 1, 2, 3 выполняются; глубина 4 — dropped).
    chain_depths: list[int] = []

    def on_ping(ev):
        chain_depths.append(ev["depth"])
        bus.emit(ev["instance_id"], "loop_pong", {"n": ev["depth"]}, source="ping", now=t0 + 2)

    def on_pong(ev):
        chain_depths.append(ev["depth"])
        bus.emit(ev["instance_id"], "loop_ping", {"n": ev["depth"]}, source="pong", now=t0 + 2)

    bus.subscribe("loop_ping", "ping_h", on_ping)
    bus.subscribe("loop_pong", "pong_h", on_pong)
    bus.emit(iid, "loop_ping", {"start": True}, source="test", now=t0 + 2)
    dropped_explicit = bus.emit(iid, "loop_ping", {"x": 1}, source="test", now=t0 + 3, _depth=4)
    check(
        chain_depths == [0, 1, 2, 3]
        and dropped_explicit["dropped"] is True
        and dropped_explicit["reason"] == "max_depth"
        and dropped_explicit["id"] == 0,
        "EventBus: защита от рекурсии/циклов жёстко обрывает цепочку на depth <= 3",
    )
    bus.unsubscribe("loop_ping", "ping_h")
    bus.unsubscribe("loop_pong", "pong_h")

    # Проверка тумблера agi.event_bus = "0"
    store.set_setting("agi.event_bus", "0")
    disabled_ev = bus.emit(iid, "affect_spike", {"v": -0.8}, source="affect", now=t0 + 4)
    store.set_setting("agi.event_bus", "1")
    check(
        disabled_ev.get("disabled") is True and disabled_ev["id"] == 0 and disabled_ev["handled_by"] == [],
        "EventBus: уважает тумблер agi.event_bus",
    )

    # Проверка pruning до 500 записей на инстанс + строгая изоляция iid / iid2
    bus.emit(iid2, "interest_peak", {"topic": "астрономия"}, source="narrative", now=t0 + 5)
    for i in range(525):
        bus.emit(iid, "calibration_updated", {"seq": i}, source="cal", now=t0 + 10 + i)
    cnt_iid = store.val("SELECT COUNT(*) FROM cognition_events WHERE instance_id=?", iid)
    cnt_iid2 = store.val("SELECT COUNT(*) FROM cognition_events WHERE instance_id=?", iid2)
    rec_iid = bus.recent(iid, limit=5, event_type="calibration_updated")
    rec_proto = bus.recent(iid, "calibration_updated", 3)
    rec_iid2 = bus.recent(iid2, limit=10)
    st_iid = bus.stats(iid)
    check(
        cnt_iid == 500
        and cnt_iid2 == 1
        and len(rec_iid) == 5 and rec_iid[0]["payload"]["seq"] == 524
        and len(rec_proto) == 3 and rec_proto[0]["payload"]["seq"] == 524
        and len(rec_iid2) == 1 and rec_iid2[0]["event_type"] == "interest_peak"
        and st_iid["total"] == 500 and st_iid["by_type"]["calibration_updated"] == 500,
        "EventBus: pruning держит ровно <= 500 событий на инстанс, recent/stats и изоляция iid работают",
    )

    # ------------------------------------------------------------------
    # 2. System2Deliberator: гейт should_deliberate, cooldown, "{}"-устойчивость, render_prompt
    # ------------------------------------------------------------------
    check(
        delib.should_deliberate("привет") is False
        and delib.should_deliberate("как дела сегодня?") is False
        and delib.should_deliberate("почему?") is False
        and delib.should_deliberate(
            "сегодня гулял в парке и видел очень смешного корги в дождевике", mode="casual"
        ) is False
        and delib.should_deliberate(iid, "ок, понял") is False,
        "System2.should_deliberate: False на бытовом и коротком чате (System 1 остаётся быстрым)",
    )

    check(
        delib.should_deliberate("да нет же", has_conflict=True) is True
        and delib.should_deliberate(iid, "да нет же", conflicts=[{"reason": "negation"}]) is True
        and delib.should_deliberate("тяжело всё", tom_mood="stressed") is True
        and delib.should_deliberate(iid, "грустно", tom={"inferred_mood": "sad"}) is True
        and delib.should_deliberate("почему небо синее?") is True
        and delib.should_deliberate("объясни разницу между TCP и UDP") is True
        and delib.should_deliberate("что выбрать: Rust или Go?") is True
        and delib.should_deliberate("у меня сложная дилемма с переездом") is True
        and delib.should_deliberate(
            "у меня падает asyncio задача при закрытии сокета в питоне на винде",
            mode="technical",
        ) is True
        and delib.should_deliberate("почини баг", mode="technical") is False,
        "System2.should_deliberate: True на конфликтах, стрессе/грусти, глубоких ключевых словах и содержательном technical/learning/emotional",
    )

    # Тумблер agi.system2 = "0" отключает и should_deliberate, и deliberate
    store.set_setting("agi.system2", "0")
    s2_off_gate = delib.should_deliberate("что выбрать: A или B?", has_conflict=True)
    s2_off_run = await delib.deliberate(iid, mind, "что выбрать: A или B?")
    store.set_setting("agi.system2", "1")
    check(
        s2_off_gate is False and s2_off_run is None,
        "System2: уважает тумблер agi.system2",
    )

    # Устойчивость к "{}", битому JSON, отказу модели и исключению (никогда не падает)
    llm.s2_queue.extend(["{}", "not-json-at-all", RuntimeError("timeout 504"), {"synthesis": "As an AI language model I cannot"}])
    r_empty = await delib.deliberate(iid, mind, "объясни, почему так произошло", now=t0)
    r_bad = await delib.deliberate(iid, mind, "объясни, почему так произошло", now=t0 + 1)
    r_err = await delib.deliberate(iid, mind, "объясни, почему так произошло", now=t0 + 2)
    r_ref = await delib.deliberate(iid, mind, "объясни, почему так произошло", now=t0 + 3)
    check(
        r_empty is None and r_bad is None and r_err is None and r_ref is None,
        "System2.deliberate: мягко возвращает None на '{}', битом JSON, сбое LLM и отказе",
    )

    # Успешный вызов (brief-сигнатура) + per-instance cooldown 45с + force=True + Protocol-сигнатура
    llm.s2_queue.append({
        "logic": "Обе опции имеют цену: смена работы даёт рост, но требует переезда.",
        "critic": "Не давить готовым решением и не обесценивать его тревогу.",
        "empathy": "Ему важно проговорить сомнения вслух и почувствовать опору.",
        "synthesis": "Разбери спокойно два ключевых критерия и спроси, чего он боится больше всего.",
        "tone_hint": "спокойно, тепло, без нравоучений",
    })
    s2_res = await delib.deliberate(
        iid, mind, "у меня дилемма: менять ли работу с переездом?",
        situation="вечерний DM", tom_hint="немного тревожится", beliefs_hint="не давать непрошеных советов",
        now=t0 + 10,
    )
    calls_before_cd = len(llm.calls)
    # Повторный вызов через 20с -> должен сработать cooldown (None и 0 новых вызовов LLM)
    s2_cd = await delib.deliberate(iid, mind, "ещё вопрос про переезд", now=t0 + 30)
    calls_after_cd = len(llm.calls)

    # Другой инстанс iid2 НЕ ограничен cooldown'ом первого инстанса (Protocol-сигнатура!)
    llm.s2_queue.append({
        "logic": "Сравним Rust и Go по задачам.",
        "critic": "Не уходить в холивар.",
        "empathy": "Хочет прагматичный ответ.",
        "synthesis": "Коротко разложи компромисс скорости разработки Go и контроля памяти Rust.",
        "tone_hint": "по делу, живо",
    })
    s2_iid2 = await delib.deliberate(
        iid2, mind, "технический вопрос в DM", "сравни Rust и Go для бэкенда",
        tom={"inferred_mood": "neutral"}, beliefs=[{"domain": "tech", "rule": "говорить по делу"}],
        conflicts=[], affect="любопытство", now=t0 + 31,
    )

    # force=True обходит cooldown на iid
    llm.s2_queue.append({
        "logic": "Принудительный разбор.",
        "critic": "Коротко.",
        "empathy": "Бережно.",
        "synthesis": "Уточни главный приоритет прямо сейчас.",
        "tone_hint": "мягко",
    })
    s2_force = await delib.deliberate(iid, mind, "что выбрать?", now=t0 + 32, force=True)

    # Через 46с после t0+32 cooldown снова истёк
    llm.s2_queue.append({
        "logic": "После паузы.",
        "critic": "Ок.",
        "empathy": "Ок.",
        "synthesis": "Поддержи идею взвесить риски на бумаге.",
        "tone_hint": "ровно",
    })
    s2_after_cd = await delib.deliberate(iid, mind, "как думаешь?", now=t0 + 80)

    s2_prompt = delib.render_prompt(s2_res, max_chars=320)
    s2_prompt_short = delib.render_prompt(s2_res, max_chars=90)
    check(
        s2_res is not None
        and set(s2_res.keys()) == {"logic", "critic", "empathy", "synthesis", "tone_hint"}
        and s2_cd is None and calls_before_cd == calls_after_cd
        and s2_iid2 is not None and "Rust" in s2_iid2["synthesis"]
        and s2_force is not None
        and s2_after_cd is not None
        and "ВНУТРЕННИЙ РАЗБОР" in s2_prompt and len(s2_prompt) <= 320
        and 0 < len(s2_prompt_short) <= 90
        and delib.render_prompt(None) == "",
        "System2.deliberate: JSON-разбор, per-instance 45с cooldown, force=True, Protocol-вызов и render_prompt",
    )

    # ------------------------------------------------------------------
    # 3. DeepResearcher + SSRF защита fetch_page_text
    # ------------------------------------------------------------------
    ssrf_bad_urls = [
        "http://localhost/admin",
        "http://127.0.0.1:8080/secret",
        "http://[::1]/secret",
        "http://10.0.0.1/internal",
        "http://172.16.0.5/panel",
        "http://192.168.1.1/router",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/cgnat",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0177.0.0.1/",
        "file:///etc/passwd",
        "ftp://example.com/file.txt",
        "javascript:alert(1)",
        "http://user:pass@example.com/a",
        "http://intranet/secret",
    ]
    spy_client = SpyHttpClient({
        "https://example.com/rlc": SpyHttpResponse(
            "<html><head><title>  Резонанс   RLC  </title>"
            "<style>body{color:red}</style>"
            "<script>alert('xss')</script></head>"
            "<body><h1>Колебательный контур</h1>"
            "<p>Частота резонанса &mdash; ключевая характеристика.</p>"
            "<script>console.log('hidden')</script></body></html>"
        ),
    })

    blocked_ok = True
    for bad_u in ssrf_bad_urls:
        safe, _ = is_safe_public_url(bad_u)
        t_res, b_res = await fetch_page_text(bad_u, client=spy_client)
        if safe or t_res != "" or b_res != "":
            blocked_ok = False
            break

    pub_title, pub_body = await fetch_page_text("https://example.com/rlc", client=spy_client, max_chars=2500)
    trunc_title, trunc_body = html_to_text("<html><title>T</title><body><p>" + "А" * 200 + "</p></body></html>", max_chars=40)
    check(
        blocked_ok
        and spy_client.calls == ["https://example.com/rlc"]
        and pub_title == "Резонанс RLC"
        and "Колебательный контур" in pub_body
        and "alert" not in pub_body and "color:red" not in pub_body and "hidden" not in pub_body
        and trunc_title == "T" and len(trunc_body) <= 40,
        "fetch_page_text: жёсткая SSRF-блокировка localhost/private/file/обфусцированных IP + чистый html.parser",
    )

    # Многошаговое исследование: hop 1 (с пробелом -> продолжает) -> hop 2 (done=True -> ранняя остановка)
    research_events: list[dict] = []
    bus.subscribe("research_done", "res_watcher", lambda ev: research_events.append(ev))

    llm.plan_queue.extend([
        {"queries": ["RLC контур резонанс формула"], "focus": "базовая формула", "stop": False},
        {"queries": ["добротность RLC контура затухание"], "focus": "добротность", "stop": False},
    ])
    llm.synth_queue.extend([
        {
            "summary": "В RLC-контуре резонанс возникает при равенстве индуктивного и ёмкостного сопротивлений.",
            "concepts": [
                {
                    "name": "RLC-контур",
                    "domain": "tech",
                    "summary": "Электрический контур из резистора, катушки и конденсатора.",
                    "gaps": ["как считать добротность Q"],
                }
            ],
            "links": [],
            "claims": [
                {
                    "claim": "Резонансная частота RLC-контура зависит от L и C.",
                    "reliability": 0.9,
                    "evidence": "Википедия: формула Томсона",
                }
            ],
            "gaps_left": ["как считать добротность Q"],
            "done": False,
        },
        {
            "summary": "RLC-контур резонирует на частоте Томсона; добротность Q показывает остроту резонанса и потери в R.",
            "concepts": [
                {
                    "name": "Добротность контура",
                    "domain": "tech",
                    "summary": "Отношение запасённой энергии к потерям за период колебаний.",
                    "gaps": [],
                }
            ],
            "links": [
                {
                    "src": "RLC-контур",
                    "dst": "Добротность контура",
                    "relation": "related",
                    "note": "добротность описывает остроту резонанса контура",
                }
            ],
            "claims": [
                {
                    "claim": "Чем меньше сопротивление R в последовательном RLC-контуре, тем выше добротность Q.",
                    "reliability": 0.88,
                    "evidence": "учебник электротехники",
                }
            ],
            "gaps_left": [],
            "done": True,
        },
    ])

    sess1 = await researcher.investigate(iid, mind, "RLC-контур и резонанс", max_hops=4, now=t0 + 100)
    concepts_after = learning.list_all(iid, limit=20)
    concept_names = {c["name"] for c in concepts_after}
    links_cnt = store.val("SELECT COUNT(*) FROM concept_links WHERE instance_id=?", iid)
    claims_after = epistemic.list_claims(iid, limit=20)
    ws_snap = ws.snapshot(iid, now=t0 + 100)
    check(
        sess1 is not None
        and sess1["status"] == "done"
        and sess1["hops"] == 2
        and sess1["completed"] is not None
        and len(sess1["queries"]) == 2
        and {"RLC-контур", "Добротность контура"}.issubset(concept_names)
        and links_cnt >= 1
        and len(claims_after) >= 2 and all(c["source_kind"] == "verified_search" for c in claims_after)
        and any(it["slot"] == "curiosity" and f"research:{sess1['id']}" == it["key"] for it in ws_snap)
        and len(research_events) == 1 and research_events[0]["payload"]["session_id"] == sess1["id"],
        "DeepResearch: multi-hop (2 из 4 с ранней остановкой), LearningEngine + links + Epistemic(verified_search) + Workspace + EventBus",
    )

    # Фоллбек планировщика при "{}" -> ищет напрямую по [topic] (тест через Protocol-метод run!)
    llm.plan_queue.append("{}")
    llm.synth_queue.append({
        "summary": "Эффект Доплера меняет воспринимаемую частоту волны при движении источника.",
        "concepts": [{"name": "Эффект Доплера", "domain": "science", "summary": "Сдвиг частоты при движении.", "gaps": []}],
        "links": [],
        "claims": [],
        "gaps_left": [],
        "done": True,
    })
    sess2 = await researcher.run(iid, mind, "Эффект Доплера", max_hops=2, now=t0 + 200)
    check(
        sess2 is not None
        and sess2["status"] == "done"
        and sess2["hops"] == 1
        and sess2["queries"] == ["Эффект Доплера"]
        and "Эффект Доплера" in sess2["concepts_created"],
        "DeepResearch: фоллбек планировщика на [topic] при '{}' и Protocol-метод run()",
    )

    # Суточный лимит agi.max_research_day (по умолчанию 2) -> 3-я сессия за сегодня блокируется,
    # force=True обходит, на следующий день снова разрешается!
    store.set_setting("agi.max_research_day", "2")
    sess_blocked = await researcher.investigate(iid, mind, "Заблокированная тема", now=t0 + 300)
    store.set_setting("agi.deep_research", "0")
    sess_toggle_off = await researcher.investigate(iid, mind, "Выключено", now=t0 + 310)
    store.set_setting("agi.deep_research", "1")

    llm.plan_queue.append({"queries": ["forced query"], "stop": False})
    llm.synth_queue.append({"summary": "Принудительная сводка.", "concepts": [], "links": [], "claims": [], "gaps_left": [], "done": True})
    sess_forced = await researcher.investigate(iid, mind, "Срочная тема", now=t0 + 320, force=True)

    # Следующий день — бюджет сбросился
    next_day_t = t0 + 86400.0
    llm.plan_queue.append({"queries": ["завтрашний запрос"], "stop": False})
    llm.synth_queue.append({"summary": "Сводка нового дня.", "concepts": [], "links": [], "claims": [], "gaps_left": [], "done": True})
    sess_next_day = await researcher.investigate(iid, mind, "Тема нового дня", now=next_day_t)
    check(
        sess_blocked is None
        and sess_toggle_off is None
        and sess_forced is not None and sess_forced["status"] == "done"
        and sess_next_day is not None and sess_next_day["status"] == "done",
        "DeepResearch: суточный лимит agi.max_research_day, тумблер agi.deep_research, force=True и сброс на следующий день",
    )

    # Аварийная очистка status='failed' при неожиданном сбое внутри цикла без падения
    class _ExplodingLearning:
        def relevant(self, *a, **kw):
            return []
        def learn_concept(self, *a, **kw):
            raise RuntimeError("db disk full simulation")

    bad_researcher = DeepResearcher(store, clock, learning=_ExplodingLearning(), epistemic=epistemic)
    llm.plan_queue.append({"queries": ["crash query"], "stop": False})
    llm.synth_queue.append({
        "summary": "Тест падения",
        "concepts": [{"name": "Crash", "summary": "boom"}],
        "gaps_left": [],
        "done": True,
    })
    sess_crash = await bad_researcher.investigate(iid, mind, "Аварийная тема", now=next_day_t + 10, force=True)
    failed_rows = researcher.list_sessions(iid, status="failed", limit=10)
    check(
        sess_crash is None
        and len(failed_rows) == 1 and failed_rows[0]["topic"] == "Аварийная тема",
        "DeepResearch: при неожиданном сбое ставит status='failed' и не роняет вызов",
    )

    # Изоляция инстансов + get_session + list_sessions + render_prompt
    r_prompt = researcher.render_prompt(iid, query="RLC добротность", max_chars=260)
    check(
        researcher.get_session(iid, sess1["id"]) is not None
        and researcher.get_session(iid2, sess1["id"]) is None
        and len(researcher.list_sessions(iid2)) == 0
        and len(researcher.list_sessions(iid, 2)) == 2
        and "НЕДАВНИЕ ИССЛЕДОВАНИЯ" in r_prompt and len(r_prompt) <= 260,
        "DeepResearch: get_session / list_sessions / render_prompt и строгая изоляция instance_id",
    )

    # ------------------------------------------------------------------
    # 4. ProspectiveMemory: валидация, математика next_due, detect_rhythms, trigger, render_prompt
    # ------------------------------------------------------------------
    bad_kind_raised = False
    try:
        prospective.add_item(iid, "Что-то", kind="invalid_kind", now=t0)
    except ValueError:
        bad_kind_raised = True

    bad_sched_count = 0
    for bad_s in (
        {"month": 13, "day": 1},
        {"month": 2, "day": 30},
        {"weekdays": [9], "hour_start": 10},
        {"weekdays": [0], "hour_start": 25},
        {"interval_days": -2},
        {"unknown_key": 123},
    ):
        try:
            validate_schedule(bad_s)
        except ValueError:
            bad_sched_count += 1
    check(
        bad_kind_raised and bad_sched_count == 6,
        "ProspectiveMemory: валидирует kind и отклоняет некорректные расписания через ValueError",
    )

    # Проверка математики next_due на еженедельном окне, годовщине (вкл. 29 февраля), интервале и разовом напоминании
    # Сейчас: вторник 2026-11-10 14:00 МСК (weekday=1).
    tue_14 = datetime(2026, 11, 10, 14, 0, tzinfo=TZ)
    tue_14_ts = tue_14.timestamp()

    id_week = prospective.add_item(
        iid, "Вечерний созвон по будням", kind="recurring_plan",
        schedule={"weekdays": [0, 1, 2, 3, 4], "hour_start": 20, "hour_end": 22},
        now=tue_14_ts,
    )
    id_anniv = prospective.add_item(
        iid, "День рождения проекта", kind="anniversary",
        schedule={"month": 11, "day": 11, "hour": 10, "minute": 0, "origin_year": 2024},
        now=tue_14_ts,
    )
    id_int = prospective.add_item(
        iid, "Проверка бэкапов", kind="recurring_plan",
        schedule={"interval_days": 3},
        now=tue_14_ts,
    )
    id_rem = prospective.add_item(
        iid, "Напомнить про врача", kind="reminder",
        schedule={"due_ts": tue_14_ts + 1800.0},
        now=tue_14_ts,
    )

    # 29 февраля в невисокосный 2026 год не падает и даёт 28 февраля 2027 (поскольку фев 2026 прошёл)
    leap_due = compute_next_due({"month": 2, "day": 29, "hour": 10, "minute": 0}, tue_14)
    leap_dt = datetime.fromtimestamp(leap_due, TZ)

    items_map = {it["id"]: it for it in prospective.list_all(iid)}
    due_week_dt = datetime.fromtimestamp(items_map[id_week]["next_due"], TZ)
    due_anniv_dt = datetime.fromtimestamp(items_map[id_anniv]["next_due"], TZ)
    due_int_delta_days = (items_map[id_int]["next_due"] - tue_14_ts) / 86400.0

    check(
        due_week_dt == datetime(2026, 11, 10, 20, 0, tzinfo=TZ)
        and due_anniv_dt == datetime(2026, 11, 11, 10, 0, tzinfo=TZ)
        and abs(due_int_delta_days - 3.0) < 1e-4
        and leap_dt == datetime(2027, 2, 28, 10, 0, tzinfo=TZ),
        "ProspectiveMemory: точный расчёт next_due для weekly, anniversary (+ 29 фев) и interval_days",
    )

    # due_items с window_sec=3600 должен поймать напоминание через 30 мин, но не план в 20:00
    due_now = prospective.due_items(iid, now=tue_14_ts, window_sec=3600)
    due_proto = prospective.due(iid, now=tue_14_ts, limit=5)
    check(
        [d["id"] for d in due_now] == [id_rem]
        and [d["id"] for d in due_proto] == [id_rem],
        "ProspectiveMemory: due_items / due фильтруют по window_sec=3600",
    )

    # mark_triggered:
    # 1) разовое напоминание -> status='done', next_due=None
    trig_rem = prospective.mark_triggered(iid, id_rem, now=tue_14_ts + 1800.0)
    # 2) еженедельный план в 20:05 вторника -> переходит на среду 20:00
    tue_2005 = datetime(2026, 11, 10, 20, 5, tzinfo=TZ).timestamp()
    trig_week = prospective.mark_triggered(iid, id_week, now=tue_2005)
    # 3) годовщина в 09:40 11 ноября (сработала досрочно в окне) -> переходит на 11 ноября 2027!
    wed_0940 = datetime(2026, 11, 11, 9, 40, tzinfo=TZ).timestamp()
    trig_anniv = prospective.mark_triggered(iid, id_anniv, now=wed_0940)
    # 4) интервал 3 дня -> сдвигается ещё на 3 дня
    t_plus_3d = tue_14_ts + 3 * 86400.0
    trig_int = prospective.mark_triggered(iid, id_int, now=t_plus_3d)

    check(
        trig_rem is not None and trig_rem["status"] == "done" and trig_rem["next_due"] is None
        and trig_week is not None and datetime.fromtimestamp(trig_week["next_due"], TZ) == datetime(2026, 11, 11, 20, 0, tzinfo=TZ)
        and trig_anniv is not None and datetime.fromtimestamp(trig_anniv["next_due"], TZ) == datetime(2027, 11, 11, 10, 0, tzinfo=TZ)
        and trig_int is not None and abs((trig_int["next_due"] - t_plus_3d) / 86400.0 - 3.0) < 1e-4,
        "ProspectiveMemory.mark_triggered: переводит weekly/anniversary/interval на следующий цикл и закрывает разовый reminder",
    )

    # render_prompt: показывает годовщину в пределах 48ч и активный прямо сейчас ритм
    id_soon_anniv = prospective.add_item(
        iid, "Годовщина переезда", kind="anniversary",
        schedule={"month": 11, "day": 11, "hour": 12, "minute": 0, "origin_year": 2025},
        now=tue_14_ts,
    )
    id_far_anniv = prospective.add_item(
        iid, "Далёкий праздник", kind="anniversary",
        schedule={"month": 12, "day": 25, "hour": 10, "minute": 0},
        now=tue_14_ts,
    )
    prompt_14 = prospective.render_prompt(iid, now=tue_14_ts, max_chars=240)
    prompt_20 = prospective.render_prompt(iid, now=tue_2005, max_chars=240)
    check(
        "Годовщина переезда" in prompt_14
        and "завтра" in prompt_14
        and "Далёкий праздник" not in prompt_14
        and "Вечерний созвон по будням" not in prompt_14
        and "Вечерний созвон по будням" in prompt_20 and "(сейчас)" in prompt_20
        and len(prompt_14) <= 240 and len(prompt_20) <= 240,
        "ProspectiveMemory.render_prompt: показывает годовщины в пределах 48ч и активные прямо сейчас окна",
    )

    # detect_rhythms (pure-Python zero-LLM):
    # Очистим элементы первого инстанса и засеем историю DM за 30 дней на будние вечера (20:00–22:30)
    # + первое сообщение ровно год назад (2025-05-15).
    for it in prospective.list_all(iid, include_inactive=True, limit=50):
        prospective.delete(iid, it["id"])

    # 1) Первое сообщение 1.5 года назад -> должно создать годовщину 15 мая (origin_year=2025),
    #    но пока < 20 сообщений за 30 дней — активный ритм ещё не выдумывается!
    first_contact_dt = datetime(2025, 5, 15, 19, 30, tzinfo=TZ)
    store.run(
        "INSERT INTO messages(conv_id, platform, chat_ext, ext_id, role, user_id, author, content, ts) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        cid, "telegram", "111", "m0", "user", uid, "Алекс", "Привет, познакомимся!", first_contact_dt.timestamp(),
    )
    detected_few = prospective.detect_rhythms(iid, user_id=uid, now=tue_14_ts)
    check(
        len(detected_few) == 1
        and detected_few[0]["kind"] == "anniversary"
        and detected_few[0]["schedule"]["month"] == 5
        and detected_few[0]["schedule"]["day"] == 15
        and detected_few[0]["schedule"]["origin_year"] == 2025,
        "ProspectiveMemory.detect_rhythms: при <20 сообщениях не придумывает ритм, но находит годовщину знакомства",
    )

    # 2) Засеваем 25 DM-сообщений за последние 21 день: все в будни (Пн–Пт) между 20:00 и 22:30 (0 в рабочие часы 09–18)
    base_day = datetime(2026, 11, 10, 0, 0, tzinfo=TZ)
    msg_idx = 1
    for days_back in range(1, 22):
        d = base_day - timedelta(days=days_back)
        if d.weekday() < 5:
            for hr, mn in ((20, 15), (21, 40)):
                if msg_idx <= 25:
                    ts_m = d.replace(hour=hr, minute=mn).timestamp()
                    store.run(
                        "INSERT INTO messages(conv_id, platform, chat_ext, ext_id, role, user_id, author, content, ts) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        cid, "telegram", "111", f"m{msg_idx}", "user", uid, "Алекс", f"Вечернее сообщение {msg_idx}", ts_m,
                    )
                    msg_idx += 1

    detected = prospective.detect_rhythms(iid, user_id=uid, now=tue_14_ts)
    # Повторный запуск должен быть идемпотентным (upsert, без дубликатов)
    detected_again = prospective.detect_rhythms(iid, user_id=uid, now=tue_14_ts + 60)

    active_rhythm = next((x for x in detected if x["kind"] == "rhythm" and x["schedule"].get("mode") == "active"), None)
    quiet_rhythm = next((x for x in detected if x["kind"] == "rhythm" and x["schedule"].get("mode") == "quiet"), None)
    anniv_item = next((x for x in detected if x["kind"] == "anniversary"), None)

    check(
        active_rhythm is not None
        and active_rhythm["schedule"]["weekdays"] == [0, 1, 2, 3, 4]
        and 19 <= active_rhythm["schedule"]["hour_start"] <= 20
        and quiet_rhythm is not None
        and quiet_rhythm["schedule"]["hour_start"] == 9 and quiet_rhythm["schedule"]["hour_end"] == 18
        and anniv_item is not None and anniv_item["schedule"]["month"] == 5 and anniv_item["schedule"]["day"] == 15
        and len(prospective.list_all(iid)) == len(detected) == len(detected_again) == 3,
        "ProspectiveMemory.detect_rhythms: находит вечерний пик по будням, тихие рабочие часы, годовщину и идемпотентен",
    )

    # Строгая изоляция instance_id + delete + include_inactive + тумблер agi.prospective
    prospective.add_item(
        iid2, "План Киры", kind="recurring_plan",
        schedule={"interval_days": 7}, now=tue_14_ts,
    )
    iid2_items = prospective.list_all(iid2)
    cant_delete_foreign = prospective.delete(iid2, active_rhythm["id"])
    can_delete_own = prospective.delete(iid, quiet_rhythm["id"])

    store.set_setting("agi.prospective", "0")
    off_due = prospective.due_items(iid, now=tue_14_ts)
    off_prompt = prospective.render_prompt(iid, now=tue_14_ts)
    off_detect = prospective.detect_rhythms(iid, now=tue_14_ts)
    store.set_setting("agi.prospective", "1")

    check(
        len(iid2_items) == 1 and iid2_items[0]["title"] == "План Киры"
        and cant_delete_foreign is False
        and can_delete_own is True
        and off_due == [] and off_prompt == "" and off_detect == [],
        "ProspectiveMemory: строгая изоляция instance_id, delete и тумблер agi.prospective",
    )

    # Проверка list_all(include_inactive=True) vs False после закрытия reminder
    rem_done_id = prospective.add_item(
        iid2, "Одноразовая заметка", kind="reminder",
        schedule={"due_ts": tue_14_ts + 60}, now=tue_14_ts,
    )
    prospective.mark_triggered(iid2, rem_done_id, now=tue_14_ts + 60)
    active_only = prospective.list_all(iid2, include_inactive=False)
    with_inactive = prospective.list_all(iid2, include_inactive=True)
    check(
        len(active_only) == 1 and len(with_inactive) == 2
        and any(x["id"] == rem_done_id and x["status"] == "done" for x in with_inactive),
        "ProspectiveMemory: list_all(include_inactive=False/True) корректно разделяет активные и завершённые",
    )

    # FK ON DELETE CASCADE при удалении инстанса iid2 (проверка целостности схемы 007)
    llm.plan_queue.append({"queries": ["q2"], "stop": False})
    llm.synth_queue.append({"summary": "Сводка iid2.", "concepts": [], "links": [], "claims": [], "gaps_left": [], "done": True})
    await researcher.investigate(iid2, mind, "Тема Киры", now=tue_14_ts)
    store.run("DELETE FROM instances WHERE id=?", iid2)
    check(
        store.val("SELECT COUNT(*) FROM cognition_events WHERE instance_id=?", iid2) == 0
        and store.val("SELECT COUNT(*) FROM research_sessions WHERE instance_id=?", iid2) == 0
        and store.val("SELECT COUNT(*) FROM prospective_items WHERE instance_id=?", iid2) == 0,
        "FK ON DELETE CASCADE чисто удаляет cognition_events / research_sessions / prospective_items",
    )

    for task in list(getattr(mind, "tasks", ())):
        if not task.done():
            task.cancel()
    if getattr(mind, "tasks", None):
        await asyncio.gather(*list(mind.tasks), return_exceptions=True)

    store.close()
    passed = sum(ok)
    print(f"\nИтого: {passed}/{len(ok)} проверок пройдено")
    return all(ok)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
