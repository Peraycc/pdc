"""Автотесты Wave 2B глубокой когниции PUR:
StyleCalibrator, DocumentIngestor, ObsidianVaultSync, ToolRegistry.

    python tests/test_deep_cognition_b.py
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import sys
import tempfile
import zlib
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
from pur.cognition.calibration import (  # noqa: E402
    DEFAULT_PARAMS,
    PARAM_BOUNDS,
    StyleCalibrator,
    clamp_params,
)
from pur.cognition.contracts import (  # noqa: E402
    DocumentIngestorProto,
    StyleCalibrationProto,
    ToolRegistryProto,
    VaultSyncProto,
)
from pur.cognition.ingestion import (  # noqa: E402
    DocumentIngestor,
    _extract_pdf_text_pure,
    chunk_text,
    extract_html_text,
    extract_pdf_text,
    validate_url,
)
from pur.cognition.tool_registry import ToolRegistry, ToolSpec, parse_rss_xml  # noqa: E402
from pur.cognition.vault import ObsidianVaultSync, parse_frontmatter  # noqa: E402
from pur.store import Store  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")


class StubDeepLLM:
    def __init__(self):
        self.calls: list[tuple[str, list[dict]]] = []
        self.queues: dict[str, list[object]] = {
            "CALIBRATE": [],
            "DOC_INGEST": [],
        }

    def chain(self, role):
        class P:
            name = "stub"
        return [("stub-smart", P())]

    async def chat(self, role, messages, **kw):
        self.calls.append((role, messages))
        sys_txt = messages[0]["content"] if messages else ""
        key = None
        if "[CALIBRATE_STYLE]" in sys_txt:
            key = "CALIBRATE"
        elif "[DOC_INGEST]" in sys_txt:
            key = "DOC_INGEST"
        if key and self.queues[key]:
            item = self.queues[key].pop(0)
            if isinstance(item, Exception):
                raise item
            return item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        return "{}"

    async def close(self):
        pass


class StubEventBus:
    def __init__(self):
        self.events: list[tuple[int, str, dict, str]] = []

    def emit(self, iid, event_type, payload=None, source="", now=None):
        self.events.append((int(iid), str(event_type), dict(payload or {}), str(source)))
        return {"ok": True}


def make_synthetic_pdf(lines: list[str], hex_utf16: str = "") -> bytes:
    """Собрать компактный валидный PDF с FlateDecode-потоком, Tj, TJ и UTF-16BE hex."""
    ops: list[bytes] = [b"BT /F1 12 Tf 72 720 Td"]
    for idx, line in enumerate(lines):
        esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if idx % 2 == 0:
            ops.append(b"(" + esc.encode("utf-8") + b") Tj T*")
        else:
            words = esc.split(" ")
            arr = b" ".join(b"(" + w.encode("utf-8") + b") -200" for w in words)
            ops.append(b"[" + arr + b"] TJ T*")
    if hex_utf16:
        raw_u16 = b"\xfe\xff" + hex_utf16.encode("utf-16-be")
        ops.append(b"<" + raw_u16.hex().encode("ascii") + b"> Tj")
    ops.append(b"ET")
    stream_plain = b"\n".join(ops)
    stream_comp = zlib.compress(stream_plain)
    return (
        b"%PDF-1.4\n"
        b"1 0 obj << /Length " + str(len(stream_comp)).encode("ascii") + b" /Filter /FlateDecode >>\n"
        b"stream\n" + stream_comp + b"\nendstream\nendobj\n%%EOF\n"
    )


def make_env(start_dt=None):
    start_dt = start_dt or datetime(2026, 12, 1, 14, 0, tzinfo=TZ)
    clock = FakeClock(start_dt)
    store = Store(":memory:")
    llm = StubDeepLLM()
    mind, life = build(
        platforms={}, clock=clock, store=store, llm=llm, rng=random.Random(77)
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
    bus = StubEventBus()

    # Второй независимый инстанс для проверки строгой изоляции instance_id.
    uid2 = mind.ident.user_for("telegram", "999", "Марина")
    cid2 = mind.ident.dm_conv(uid2)
    iid2 = mind.ident.instance_for(uid2)
    mind.sim.step(iid2)

    # ------------------------------------------------------------------
    # 0. Protocol-контракты для всех 4 модулей
    # ------------------------------------------------------------------
    cal = StyleCalibrator(store, clock, event_bus=bus)
    ing = DocumentIngestor(store, clock, event_bus=bus)
    vault = ObsidianVaultSync(store, clock)
    tools = ToolRegistry(store, clock, mind=mind, event_bus=bus)

    check(
        isinstance(cal, StyleCalibrationProto)
        and isinstance(ing, DocumentIngestorProto)
        and isinstance(vault, VaultSyncProto)
        and isinstance(tools, ToolRegistryProto),
        "все 4 модуля соответствуют @runtime_checkable Protocol-контрактам из contracts.py",
    )

    # ------------------------------------------------------------------
    # 1. StyleCalibrator
    # ------------------------------------------------------------------
    clamped = clamp_params({
        "verbosity": 5.0,
        "humor": -3.0,
        "analogy_depth": 9.9,
        "curiosity_rate": 0.05,
        "directness": 1.8,
    })
    check(
        clamped["verbosity"] == 1.0
        and clamped["humor"] == 0.0
        and clamped["analogy_depth"] == 1.0
        and clamped["curiosity_rate"] == 0.5
        and clamped["directness"] == 1.0
        and cal.current(iid)["version"] == 0
        and cal.current(iid)["params"] == DEFAULT_PARAMS,
        "StyleCalibrator: clamp_params соблюдает строгие границы, current() даёт DEFAULT_PARAMS до калибровки",
    )

    # Засеем реальные метрики: короткие реплики пользователя, высокий отклик, минус в bond_log, 4 ошибки предсказаний.
    store.run(
        "INSERT INTO bond_log(instance_id, user_id, delta, reason, ts) VALUES(?,?,?,?,?)",
        iid, uid, -3.5, "трение в споре", t0 - 1200,
    )
    msg_pairs = [
        ("assistant", "Привет, как прошёл твой день?", t0 - 3000),
        ("user", "ок норм", t0 - 2900),
        ("assistant", "Что нового на работе?", t0 - 2500),
        ("user", "да всё так же", t0 - 2400),
        ("assistant", "Устаёшь сильно?", t0 - 2000),
        ("user", "угу", t0 - 1900),
        ("assistant", "Ладно, отдыхай тогда", t0 - 1500),
    ]
    for role, content, mts in msg_pairs:
        store.run(
            "INSERT INTO messages(conv_id, platform, chat_ext, ext_id, role, user_id, author, content, ts) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            cid, "telegram", "111", "", role, uid if role == "user" else None,
            "Алекс" if role == "user" else "Пур", content, mts,
        )
    for k in range(4):
        store.run(
            "INSERT INTO prediction_errors(instance_id, domain, expected, actual, surprise, resolved, ts) "
            "VALUES(?,?,?,?,?,?,?)",
            iid, "social", "ждала шутку", "ответил коротко", 0.7, 0, t0 - 600 * (k + 1),
        )

    m = cal.collect_metrics(iid, t0 - 7 * 86400.0, now=t0)
    check(
        m["bond_delta"] == -3.5
        and m["user_msg_count"] == 3
        and m["assistant_msg_count"] == 4
        and 0.0 < m["user_avg_len"] < 20.0
        and abs(m["reply_engagement_ratio"] - 0.75) < 1e-4
        and m["pred_errors_7d"] == 4,
        f"StyleCalibrator.collect_metrics точно считает SQLite-метрики (bond={m['bond_delta']}, avg_len={m['user_avg_len']}, eng={m['reply_engagement_ratio']}, pe={m['pred_errors_7d']})",
    )

    # v1: детерминированная калибровка без LLM (короткий юзер -> verbosity вниз, минус bond -> humor/directness вниз)
    v1 = await cal.calibrate(iid, mind=None, now=t0)
    check(
        v1 is not None
        and v1["version"] == 1
        and v1["active"] == 1
        and v1["params"]["verbosity"] < DEFAULT_PARAMS["verbosity"]
        and v1["params"]["humor"] < DEFAULT_PARAMS["humor"]
        and v1["params"]["directness"] < DEFAULT_PARAMS["directness"]
        and bool(v1["changelog"])
        and all(PARAM_BOUNDS[k][0] <= v1["params"][k] <= PARAM_BOUNDS[k][1] for k in PARAM_BOUNDS),
        f"StyleCalibrator v1 (детерминизм): verbosity={v1['params']['verbosity']}, humor={v1['params']['humor']}, changelog={v1['changelog'][:55]}",
    )

    # Недельный охранник (< 7 дней блокирует при force=False)
    blocked_week = await cal.calibrate(iid, mind=None, now=t0 + 3 * 86400.0, force=False)
    check(blocked_week is None, "StyleCalibrator: недельный охранник (< 7 дней) блокирует лишнюю калибровку")

    # v2: уточнение через smart-LLM с экстремальными числами -> плавный шаг <= 0.15 и строгий кламп!
    t_w2 = t0 + 8 * 86400.0
    llm.queues["CALIBRATE"].append({
        "params": {
            "verbosity": 9.0,
            "humor": 1.0,
            "analogy_depth": 0.9,
            "curiosity_rate": 5.0,
            "directness": 0.0,
        },
        "changelog": "Плавный сдвиг к более живому и образному тону по итогам недели.",
    })
    v2 = await cal.calibrate(iid, mind=mind, now=t_w2)
    check(
        v2 is not None
        and v2["version"] == 2
        and v2["active"] == 1
        and abs(v2["params"]["verbosity"] - v1["params"]["verbosity"]) <= 0.1501
        and abs(v2["params"]["curiosity_rate"] - v1["params"]["curiosity_rate"]) <= 0.1501
        and all(PARAM_BOUNDS[k][0] <= v2["params"][k] <= PARAM_BOUNDS[k][1] for k in PARAM_BOUNDS)
        and "образному" in v2["changelog"],
        f"StyleCalibrator v2 (smart-LLM): шаг ограничен ±0.15, границы соблюдены ({v2['params']})",
    )

    # v3: откат на детерминизм при "{}" и ошибке LLM (force=True)
    llm.queues["CALIBRATE"].append("{}")
    v3 = await cal.calibrate(iid, mind=mind, now=t_w2 + 60.0, force=True)
    llm.queues["CALIBRATE"].append(RuntimeError("upstream 503"))
    v4 = await cal.calibrate(iid, mind=mind, now=t_w2 + 120.0, force=True)
    check(
        v3 is not None and v3["version"] == 3 and "Автокалибровка" in v3["changelog"]
        and v4 is not None and v4["version"] == 4 and "Автокалибровка" in v4["changelog"],
        "StyleCalibrator чисто откатывается на детерминированную калибровку при '{}' и сбое LLM",
    )

    # rollback (предыдущая версия и конкретная to_version=1) + render_prompt
    rb_prev = cal.rollback(iid)
    rb_v1 = cal.rollback(iid, to_version=1)
    active_rows = store.all("SELECT id, version FROM style_calibration WHERE instance_id=? AND active=1", iid)
    hist = cal.history(iid, limit=10)
    cal_prompt = cal.render_prompt(iid, max_chars=200)
    check(
        rb_prev is not None and rb_prev["version"] == 3
        and rb_v1 is not None and rb_v1["version"] == 1
        and len(active_rows) == 1 and active_rows[0]["version"] == 1
        and cal.current(iid)["version"] == 1
        and len(hist) == 4
        and bool(cal_prompt) and len(cal_prompt) <= 200 and "(v1)" in cal_prompt,
        f"StyleCalibrator: rollback() и rollback(to_version=1) держат ровно 1 active, render_prompt={cal_prompt!r}",
    )

    # ------------------------------------------------------------------
    # 2. DocumentIngestor
    # ------------------------------------------------------------------
    chunks = chunk_text(("Абзац текста про физику и схемы. " * 60).strip(), chunk_size=300, overlap=60, max_chunks=5)
    check(
        2 <= len(chunks) <= 5 and all(len(c) <= 320 for c in chunks),
        f"chunk_text делит длинный текст с перекрытием и лимитом max_chunks ({len(chunks)} чанков)",
    )

    html_sample = (
        "<html><head><title>  Квантовый фильтр &amp; оптика  </title>"
        "<style>.x{color:red}</style><script>alert('xss')</script></head>"
        "<body><nav>Меню Навигация</nav>"
        "<article><h1>Резонатор Фабри — Перо</h1><p>Интерференция волн усиливает нужные частоты.</p></article>"
        "</body></html>"
    )
    h_title, h_body = extract_html_text(html_sample)
    check(
        h_title == "Квантовый фильтр & оптика"
        and "Резонатор Фабри — Перо" in h_body
        and "alert" not in h_body
        and "color:red" not in h_body
        and "Навигация" not in h_body,
        f"extract_html_text извлекает title и чистый текст без script/style/nav ({h_title!r})",
    )

    pdf_bytes = make_synthetic_pdf(
        [
            "Конспект по радиоэлектронике (уровень 1)",
            "Фильтр нижних частот ослабляет высокочастотный шум",
            "Formula: f_c = 1 / (2 * pi * R * C)",
        ],
        hex_utf16="Усвоение PDF работает без внешних библиотек",
    )
    pure_pdf_txt = _extract_pdf_text_pure(pdf_bytes)
    full_pdf_txt = extract_pdf_text(pdf_bytes)
    garbage_pdf_txt = extract_pdf_text(b"\x00\xff\xfe\x89PNG\r\n\x1a\nrandom-binary-garbage")
    check(
        "Конспект по радиоэлектронике" in pure_pdf_txt
        and "Фильтр" in pure_pdf_txt
        and "f_c = 1 / (2 * pi * R * C)" in pure_pdf_txt
        and "Усвоение PDF работает" in pure_pdf_txt
        and bool(full_pdf_txt)
        and garbage_pdf_txt == "",
        "pure-Python PDF экстрактор читает FlateDecode/Tj/TJ/UTF-16BE и не падает на бинарном мусоре",
    )

    # SSRF-блокировка
    ssrf_urls = [
        "http://localhost:8080/secret",
        "http://sub.localhost/x",
        "http://127.0.0.1/admin",
        "http://10.0.0.5/internal",
        "http://172.16.1.2/internal",
        "http://192.168.1.1/router",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/loopback",
        "http://[::ffff:127.0.0.1]/mapped",
        "http://2130706433/int-ip",
        "file:///etc/passwd",
        "ftp://example.com/file.txt",
        "javascript:alert(1)",
    ]
    ssrf_failed = [u for u in ssrf_urls if validate_url(u, resolve_dns=False)[0]]
    ok_pub, _ = validate_url("https://example.com/docs/rc-filter.html", resolve_dns=False)
    r_ssrf = await ing.ingest_url(iid, "http://127.0.0.1:8787/api/state", mind=mind, now=t0)
    check(
        not ssrf_failed and ok_pub and r_ssrf["ok"] is False and "ssrf_blocked" in r_ssrf["error"],
        f"DocumentIngestor: SSRF-защита заблокировала {len(ssrf_urls)}/{len(ssrf_urls)} опасных URL и пропустила публичный HTTPS",
    )

    # ingest_text с smart-LLM: SM-2 понятия + epistemic claims + SafeSandbox расчёты + Recall + EventBus + dedup!
    bus.events.clear()
    llm.queues["DOC_INGEST"].append({
        "title": "Закон Ома и делитель напряжения",
        "summary": "Делитель на двух резисторах снижает напряжение пропорционально сопротивлениям.",
        "concepts": [
            {
                "name": "Делитель напряжения",
                "domain": "tech",
                "summary": "Два последовательных резистора дают V_out = V_in * R2 / (R1 + R2).",
                "gaps": ["как влияет сопротивление нагрузки"],
            },
            {
                "name": "Закон Ома",
                "domain": "tech",
                "summary": "Сила тока прямо пропорциональна напряжению и обратно сопротивлению.",
                "gaps": [],
            },
        ],
        "claims": [
            {"claim": "При R1=1000 Ом и R2=1000 Ом делитель уменьшает 12 В ровно вдвое до 6 В.", "reliability": 0.85},
        ],
        "calc_expressions": [
            "12 * 1000 / (1000 + 1000)",
            "round(12 / 470 * 1000, 2)",
            "999 + 1",  # 3-е выражение должно быть отсечено лимитом MAX_CALC_CHECKS=2
        ],
    })
    doc_text = (
        "# Делитель напряжения\n\n"
        "Резистивный делитель напряжения состоит из двух резисторов R1 и R2. "
        "При питании 12 В и равных номиналах по 1 кОм на выходе получается 6 В."
    )
    res_doc = await ing.ingest_text(iid, mind, doc_text, title="Делитель", source_type="text", source_ref="note1", now=t0)
    res_dup = await ing.ingest_text(iid, doc_text, source_type="text", source_ref="note1", mind=mind, now=t0 + 10)

    c_div = store.one("SELECT * FROM concepts WHERE instance_id=? AND name=?", iid, "Делитель напряжения")
    sb_claims = store.all(
        "SELECT * FROM epistemic_claims WHERE instance_id=? AND source_kind='sandbox_calc'", iid
    )
    recall_hits = mind.recall.search("facts", "делитель напряжения резисторов", instance_id=iid)
    check(
        res_doc["ok"] is True and res_doc["dedup"] is False
        and res_dup["ok"] is True and res_dup["dedup"] is True and res_dup["id"] == res_doc["id"]
        and c_div is not None and "V_out" in c_div["summary"]
        and len(res_doc["calc_results"]) == 2
        and res_doc["calc_results"][0]["ok"] is True and res_doc["calc_results"][0]["result"] == "6.0"
        and len(sb_claims) == 2
        and len(recall_hits) >= 1
        and any(ev[1] == "doc_ingested" and ev[0] == iid for ev in bus.events),
        "ingest_text: дедупликация sha256, SM-2 понятия, EpistemicVigilance, <=2 расчёта в SafeSandbox, Recall и EventBus",
    )

    # ingest_bytes для кода (.py) и PDF без LLM (детерминированный фоллбек) + ingest_file с диска
    code_bytes = (
        "def compute_crc16(data: bytes) -> int:\n"
        "    '''Вычисляет контрольную сумму CRC-16/MODBUS (полином 0xA001).'''\n"
        "    crc = 0xFFFF\n"
        "    return crc\n\n"
        "class PacketDecoder:\n"
        "    pass\n"
    ).encode("utf-8")
    res_code = await ing.ingest_bytes(iid, code_bytes, "crc16.py", mind=None, now=t0 + 20)
    res_pdf = await ing.ingest_bytes(iid, pdf_bytes, "radio_notes.pdf", mind=None, now=t0 + 30)

    async def _mock_fetcher(url: str):
        return html_sample.encode("utf-8"), "text/html; charset=utf-8", url

    ing_web = DocumentIngestor(store, clock, event_bus=bus, fetcher=_mock_fetcher)
    res_url = await ing_web.ingest_url(iid, "https://example.com/optics.html", mind=None, now=t0 + 40)

    with tempfile.TemporaryDirectory() as tmp_file_dir:
        sample_md = Path(tmp_file_dir) / "guide.md"
        sample_md.write_text("# Гид по пайке\n\nТемпература припоя ПОС-61 около 190 градусов.\n", encoding="utf-8")
        res_file = await ing.ingest_file(iid, None, str(sample_md), now=t0 + 50)

    docs_all = ing.list_docs(iid, limit=20)
    del_ok = ing.delete(iid, res_file["id"])
    check(
        res_code["ok"] and res_code["source_type"] == "code" and "compute_crc16" in res_code["concepts_extracted"]
        and res_pdf["ok"] and res_pdf["source_type"] == "pdf"
        and res_url["ok"] and res_url["source_type"] == "url" and "оптика" in res_url["title"]
        and res_file["ok"] and len(docs_all) == 5 and del_ok and len(ing.list_docs(iid, limit=20)) == 4,
        "DocumentIngestor: ingest_bytes(.py/.pdf), ingest_url (mock), ingest_file, list_docs и delete работают чисто",
    )

    # ------------------------------------------------------------------
    # 3. ObsidianVaultSync
    # ------------------------------------------------------------------
    # Засеем полную картину знаний: concepts + concept_links, life_chapters, creative_projects, beliefs, diary.
    c1_id = mind.cognition.learning.learn_concept(
        iid, "Резонанс",
        summary="Резкий рост амплитуды при совпадении частот.",
        domain="science",
        gaps=["посчитать добротность Q", "разобрать демпфирование"],
        now=t0,
    )
    c2_id = mind.cognition.learning.learn_concept(
        iid, "Колебательный контур",
        summary="LC-цепочка с собственной частотой f = 1/(2*pi*sqrt(LC)).",
        domain="science",
        now=t0,
    )
    mind.cognition.learning.link_concepts(iid, c1_id, c2_id, relation="requires", note="контур задаёт частоту", now=t0)
    store.run(
        "INSERT INTO life_chapters(instance_id, title, summary, period_start, period_end, themes, growth_notes, mood_avg, created) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        iid, "Неделя радиосхем", "Разбиралась в фильтрах и резонансе.", t0 - 7 * 86400, t0,
        json.dumps(["электроника", "оптика"], ensure_ascii=False), "Стала точнее в расчётах.", 0.4, t0,
    )
    proj_id = mind.cognition.creative.create(
        iid, "Карманный справочник фильтров", kind="note",
        steps=["Собрать формулы", "Написать выводы"], now=t0,
    )
    store.run("UPDATE creative_projects SET artifact=? WHERE id=?", "Первый черновик про RC-фильтры.", proj_id)
    mind.cognition.beliefs.add_or_reinforce(iid, "social", "Короткий тёплый ответ лучше длинной лекции", 0.82, now=t0)
    store.run(
        "INSERT INTO diary(instance_id, conv_id, kind, day, text, ts) VALUES(?,?,?,?,?,?)",
        iid, None, "day", "2026-12-01", "Спокойный день с паяльником и книжками.", t0,
    )
    store.run(
        "INSERT INTO diary(instance_id, conv_id, kind, day, text, ts) VALUES(?,?,?,?,?,?)",
        iid, None, "episode", "2026-12-01", "Итог: лучше понимаю делители и резонанс.", t0 + 10,
    )

    with tempfile.TemporaryDirectory() as vdir:
        vpath = Path(vdir)
        exp1 = vault.export_vault(iid, vpath, now=t0)
        exp2 = vault.export_vault(iid, vpath, now=t0 + 10)

        concept_md_path = vpath / "concepts" / "резонанс.md"
        concept_text = concept_md_path.read_text(encoding="utf-8")
        fm_meta, _ = parse_frontmatter(concept_text)
        chap_files = list((vpath / "chapters").glob("*.md"))
        proj_files = list((vpath / "projects").glob("*.md"))
        beliefs_md = (vpath / "beliefs" / "beliefs.md").read_text(encoding="utf-8")
        diary_md = (vpath / "diary" / "2026-12-01.md").read_text(encoding="utf-8")

        check(
            exp1["ok"] and exp1["exported"] >= 6
            and exp2["exported"] == 0 and exp2["skipped"] == exp1["exported"]
            and fm_meta.get("type") == "concept" and fm_meta.get("id") == c1_id
            and "[[Колебательный контур]]" in concept_text
            and "## Пробелы" in concept_text and "- [ ] посчитать добротность Q" in concept_text
            and len(chap_files) == 1 and len(proj_files) == 1
            and "Короткий тёплый ответ" in beliefs_md
            and "Эпизодический итог" in diary_md,
            f"ObsidianVaultSync.export_vault создаёт frontmatter, [[wikilinks]], все 5 папок и пропускает неизменённое (exp1={exp1['exported']})",
        )

        # Имитируем ручную правку пользователем в Obsidian (concept + project)
        edited_concept = concept_text.replace(
            "Резкий рост амплитуды при совпадении частот.",
            "Резкий рост амплитуды на собственной частоте (правка пользователя в Obsidian).",
        ).replace(
            "- [ ] посчитать добротность Q",
            "- [x] посчитать добротность Q\n- [ ] проверить ширину полосы",
        ) + "\n## Личные заметки\nСохранить эту секцию!\n"
        concept_md_path.write_text(edited_concept, encoding="utf-8", newline="\n")

        proj_md_path = proj_files[0]
        edited_proj = proj_md_path.read_text(encoding="utf-8").replace(
            "Первый черновик про RC-фильтры.",
            "Дополненный вручную артефакт: добавлена таблица номиналов RC.",
        ).replace("- [ ] Собрать формулы", "- [x] Собрать формулы")
        proj_md_path.write_text(edited_proj, encoding="utf-8", newline="\n")

        # export_vault(overwrite=False) НЕ должен затирать ручные правки!
        exp_safe = vault.export_vault(iid, vpath, now=t0 + 20)
        st_before = vault.status(iid, vpath)
        check(
            exp_safe["preserved"] == 2
            and "правка пользователя в Obsidian" in concept_md_path.read_text(encoding="utf-8")
            and st_before["modified_on_disk"] == 2,
            "ObsidianVaultSync.export_vault(overwrite=False) бережно сохраняет ручные правки на диске",
        )

        # Двусторонний sync() сначала импортирует правки в SQLite, не теряет пользовательскую секцию!
        sync_res = vault.sync(iid, vpath, now=t0 + 30)
        sync_noop = vault.sync(iid, vpath, now=t0 + 40)

        c1_db = store.one("SELECT summary, gaps FROM concepts WHERE id=? AND instance_id=?", c1_id, iid)
        c1_gaps = json.loads(c1_db["gaps"])
        p_db = store.one("SELECT artifact, steps FROM creative_projects WHERE id=? AND instance_id=?", proj_id, iid)
        p_steps = json.loads(p_db["steps"])
        disk_after = concept_md_path.read_text(encoding="utf-8")
        check(
            sync_res["ok"] and sync_res["imported"] == 2
            and "правка пользователя в Obsidian" in c1_db["summary"]
            and "посчитать добротность Q" not in c1_gaps
            and "проверить ширину полосы" in c1_gaps
            and "разобрать демпфирование" in c1_gaps
            and "таблица номиналов RC" in p_db["artifact"]
            and p_steps[0]["done"] is True
            and "Сохранить эту секцию!" in disk_after
            and sync_noop["imported"] == 0 and sync_noop["exported"] == 0,
            "ObsidianVaultSync.sync() переносит ручные правки из Obsidian обратно в SQLite, сохраняет заметки и идемпотентен",
        )

        # Защита от path traversal
        traversal_blocked = 0
        for bad_dir in ("../outside", "data/../../etc", str(vpath / ".." / "escape")):
            try:
                vault.export_vault(iid, bad_dir, now=t0)
            except ValueError:
                traversal_blocked += 1
        check(
            traversal_blocked == 3,
            "ObsidianVaultSync блокирует все попытки path traversal ('..') через ValueError",
        )

        # ------------------------------------------------------------------
        # 4. ToolRegistry
        # ------------------------------------------------------------------
        # Регистрация через ToolSpec и через Protocol register(name, handler, ...)
        tools.register(ToolSpec(
            name="echo_rate",
            description="Тестовый инструмент с rate-limit",
            schema={"type": "object", "properties": {"msg": {"type": "string"}}},
            handler=lambda args: f"echo:{args.get('msg', '')}",
            rate_limit_sec=10.0,
            category="test",
        ))
        tools.register(
            "dangerous_op",
            lambda iid, args: {"wiped": args.get("target")},
            description="Операция с подтверждением",
            require_confirm=True,
        )
        tools.register("boom_tool", lambda args: 1 / 0, description="Всегда падает")

        r_ok1 = await tools.execute(iid, "echo_rate", {"msg": "hi"}, now=t0)
        r_rl = await tools.execute(iid, "echo_rate", {"msg": "fast"}, now=t0 + 3.0)
        r_ok2 = await tools.call(iid, "echo_rate", {"msg": "later"}, now=t0 + 12.0)

        r_need_conf = await tools.execute(iid, "dangerous_op", {"target": "cache"}, confirmed=False, now=t0)
        r_confirmed = await tools.execute(iid, "dangerous_op", {"target": "cache"}, confirmed=True, now=t0 + 1)

        r_boom = await tools.execute(iid, "boom_tool", {}, now=t0 + 2)
        boom_entry = next(x for x in tools.list_tools(iid) if x["name"] == "boom_tool")
        echo_entry = next(x for x in tools.list_tools(iid) if x["name"] == "echo_rate")

        check(
            r_ok1["ok"] and r_ok1["result"] == "echo:hi"
            and r_rl["ok"] is False and r_rl.get("rate_limited") is True
            and r_ok2["ok"] and r_ok2["result"] == "echo:later"
            and r_need_conf["ok"] is False and r_need_conf.get("needs_confirm") is True
            and r_confirmed["ok"] is True and r_confirmed["result"] == {"wiped": "cache"}
            and r_boom["ok"] is False and "ZeroDivisionError" in r_boom["error"]
            and boom_entry["calls_count"] == 1 and "ZeroDivisionError" in boom_entry["last_error"]
            and echo_entry["calls_count"] == 2,
            "ToolRegistry: execute/call, rate_limit_sec, require_confirm gate, перехват ошибок и статистика в SQLite",
        )

        # Переключение разрешений set_permission и глобальный рубильник agi.tools
        perm_off = tools.set_permission(iid, "echo_rate", enabled=False, config={"mode": "strict"})
        r_dis = await tools.execute(iid, "echo_rate", {"msg": "x"}, now=t0 + 30)
        tools.set_permission(iid, "echo_rate", enabled=True)
        store.set_setting("agi.tools", "0")
        r_glob_off = await tools.execute(iid, "echo_rate", {"msg": "x"}, now=t0 + 31)
        prompt_off = tools.describe_for_prompt(iid)
        store.set_setting("agi.tools", "1")
        check(
            bool(perm_off) and perm_off["enabled"] is False and perm_off["config"] == {"mode": "strict"}
            and r_dis["ok"] is False and "tool_disabled" in r_dis["error"]
            and r_glob_off["ok"] is False and r_glob_off["error"] == "tools_disabled"
            and prompt_off == "",
            "ToolRegistry: set_permission(enabled=False/config) и тумблер agi.tools=0 корректно блокируют вызовы",
        )

        # RSS/Atom XML парсер + защита от XXE + встроенные инструменты register_builtin_tools
        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <title>Радио Новости</title>
          <item>
            <title>Новый STM32</title>
            <link>https://example.com/stm32</link>
            <description>&lt;p&gt;Вышла свежая линейка микроконтроллеров.&lt;/p&gt;</description>
            <pubDate>Mon, 01 Dec 2026 10:00:00 GMT</pubDate>
          </item>
        </channel></rss>"""
        atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <title>Science Feed</title>
          <entry>
            <title>Quantum Optics</title>
            <link href="https://example.com/qo" rel="alternate"/>
            <summary>Fresh laser resonator results.</summary>
            <updated>2026-12-01T12:00:00Z</updated>
          </entry>
        </feed>"""
        parsed_rss = parse_rss_xml(rss_xml)
        parsed_atom = parse_rss_xml(atom_xml)
        xxe_blocked = False
        try:
            parse_rss_xml('<!DOCTYPE foo [<!ENTITY xxe "boom">]><rss><channel><title>&xxe;</title></channel></rss>')
        except ValueError:
            xxe_blocked = True

        async def _rss_fetcher(url: str):
            return rss_xml.encode("utf-8"), "application/rss+xml", url

        tools.fetcher = _rss_fetcher
        builtins = tools.register_builtin_tools(mind)

        r_calc = await tools.execute(iid, "calc", {"code": "2 + 2 * 10"}, now=t0 + 100)
        r_calc_bad = await tools.execute(iid, "calc", {"code": "import os"}, now=t0 + 100.5)
        r_rem = await tools.execute(iid, "remind", {"title": "Проверить заряд датчика", "in_minutes": 30}, now=t0 + 101)
        r_rss_ok = await tools.execute(iid, "rss_fetch", {"url": "https://example.com/rss.xml", "limit": 5}, now=t0 + 102)
        r_rss_ssrf = await tools.execute(iid, "rss_fetch", {"url": "http://169.254.169.254/rss.xml"}, now=t0 + 120)
        r_vsync = await tools.execute(iid, "vault_sync", {"vault_dir": str(vpath)}, now=t0 + 103)
        rem_row = store.one("SELECT * FROM prospective_items WHERE instance_id=? AND kind='reminder'", iid)
        tools_prompt = tools.describe_for_prompt(iid, max_chars=350)
        tools_prompt_proto = tools.render_prompt(iid, max_chars=240)
        unreg_ok = tools.unregister("boom_tool")

        check(
            set(builtins) == {"calc", "fact_check", "research", "ingest_url", "rss_fetch", "vault_sync", "remind"}
            and parsed_rss["feed_title"] == "Радио Новости" and parsed_rss["items"][0]["title"] == "Новый STM32"
            and "микроконтроллеров" in parsed_rss["items"][0]["summary"]
            and parsed_atom["feed_title"] == "Science Feed" and parsed_atom["items"][0]["link"] == "https://example.com/qo"
            and xxe_blocked
            and r_calc["ok"] and r_calc["result"]["ok"] and r_calc["result"]["result"] == "22"
            and r_calc_bad["ok"] is False and "import" in r_calc_bad["error"]
            and r_rem["ok"] and rem_row is not None and rem_row["title"] == "Проверить заряд датчика"
            and r_rss_ok["ok"] and r_rss_ok["result"]["count"] == 1
            and r_rss_ssrf["ok"] is False and "ssrf_blocked" in r_rss_ssrf["error"]
            and r_vsync["ok"] and r_vsync["result"]["ok"] is True
            and unreg_ok and all(x["name"] != "boom_tool" for x in tools.list_tools(iid))
            and len(tools_prompt) <= 350 and "ДОСТУПНЫЕ ИНСТРУМЕНТЫ:" in tools_prompt
            and len(tools_prompt_proto) <= 240,
            "ToolRegistry: все 7 встроенных инструментов, RSS/Atom XML парсер, защита от XXE/SSRF и describe_for_prompt",
        )

        # ------------------------------------------------------------------
        # 5. Строгая изоляция по instance_id во всех 4 модулях
        # ------------------------------------------------------------------
        # 5.1 StyleCalibrator: iid2 не видит версий iid
        cal_iid2_before = cal.current(iid2)
        rb_iid2_none = cal.rollback(iid2, to_version=1)

        # 5.2 DocumentIngestor: iid2 может независимо усвоить тот же текст и не может удалить док iid
        res_doc_iid2 = await ing.ingest_text(iid2, doc_text, title="Делитель Марины", mind=None, now=t0 + 200)
        del_cross = ing.delete(iid2, res_doc["id"])

        # 5.3 ObsidianVaultSync: iid2 НЕ импортирует файлы iid из той же папки vpath!
        imp_cross = vault.import_vault(iid2, vpath, now=t0 + 210)
        c_iid2_after = store.all("SELECT * FROM concepts WHERE instance_id=?", iid2)

        # 5.4 ToolRegistry: запрет инструмента для iid не влияет на iid2
        tools.set_permission(iid, "calc", enabled=False)
        r_calc_iid1 = await tools.execute(iid, "calc", {"code": "3 * 7"}, now=t0 + 220)
        r_calc_iid2 = await tools.execute(iid2, "calc", {"code": "3 * 7"}, now=t0 + 220)

        check(
            cal_iid2_before["version"] == 0 and rb_iid2_none is None and len(cal.history(iid2)) == 0
            and res_doc_iid2["ok"] and res_doc_iid2["dedup"] is False and del_cross is False
            and imp_cross["imported"] == 0
            and all(c["name"] != "Резонанс" for c in c_iid2_after)
            and r_calc_iid1["ok"] is False and r_calc_iid2["ok"] is True and r_calc_iid2["result"]["result"] == "21",
            "строгая изоляция instance_id подтверждена для StyleCalibrator, DocumentIngestor, ObsidianVaultSync и ToolRegistry",
        )

    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
