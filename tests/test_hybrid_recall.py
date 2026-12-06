"""Гибридная семантическая память (FTS5 + векторы RRF + min_sim), рефлексия уроков и ночная консолидация. Без сети.

    python tests/test_hybrid_recall.py
"""
from array import array
import asyncio
from datetime import datetime
import json
import math
import os
from pathlib import Path
import random
import sys
import time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.update(OWNER_TG="111", TG_ALLOWED_IDS="111", TG_ADMIN_IDS="111", FAST_MODE="0", LLM_API_KEY="x")

from pur.app import build  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.cognition.contracts import RecallProto  # noqa: E402
from pur.recall import (  # noqa: E402
    LOCAL_EMBED_MODEL,
    Recall,
    cosine_sim,
    local_embed,
    pack_vec,
    query_terms,
    text_hash,
    unpack_vec,
)
from pur.store import Store  # noqa: E402
from test_core import FakeLLM, FakePlatform, NoSearch, msg, settle  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")


def at(d, h, m=0):
    return datetime(2026, 11, d, h, m, tzinfo=TZ).timestamp()


class MockApiEmbedLLM:
    """Мок API-эмбеддера для проверки чистых синонимов (0 общих корней), префиксов e5 и кэша."""

    def __init__(self, model="multilingual-e5-small", prov_name="ollama", fail_mode=None):
        self.model = model
        self.prov_name = prov_name
        self.fail_mode = fail_mode  # None | "none" | "raise" | "404"
        self.no_embed = set()
        self.calls: list[list[str]] = []

    def chain(self, role):
        if role != "embed":
            return []
        return [(self.model, SimpleNamespace(name=self.prov_name))]

    @staticmethod
    def _vec_for(raw_text: str) -> list[float]:
        low = raw_text.lower()
        # 4-мерное семантическое пространство с чистыми синонимами без общих корней:
        # [0] коты/питомцы, [1] дождь/осадки, [2] шахматы/дебюты, [3] шум/прочее
        if any(w in low for w in ("мурлык", "питомец", "кот", "пушист")):
            return [0.98, 0.05, 0.05, 0.0]
        if any(w in low for w in ("осадк", "ливен", "гроз", "зонт")):
            return [0.05, 0.98, 0.05, 0.0]
        if any(w in low for w in ("дебют", "ферз", "вилка", "эндшпил")):
            return [0.0, 0.05, 0.99, 0.0]
        if "он да" in low:  # запрос из одних стоп-слов для проверки, что нет раннего выхода до вектора
            return [0.97, 0.05, 0.05, 0.0]
        # слабый шум (cos к [0.98, 0.05, 0.05, 0] ≈ 0.19 < 0.32 min_sim!)
        return [0.18, 0.10, 0.0, 0.97]

    async def embed(self, texts: list[str], role: str = "embed"):
        self.calls.append(list(texts))
        if self.fail_mode == "none":
            return None
        if self.fail_mode == "raise":
            raise RuntimeError("HTTP 404: /embeddings not found")
        if self.fail_mode == "404":
            self.no_embed.add((self.prov_name, self.model))
            return None
        model_id = f"{self.model}@{self.prov_name}" if self.prov_name != "main" else self.model
        return model_id, [self._vec_for(t) for t in texts]


class StubBeliefs:
    def __init__(self, store):
        self.store = store
        self.added = []
        self.contradicted = []

    def add_or_reinforce(self, iid, domain, rule, confidence=0.6, about_user_id=None, now=None):
        self.added.append((iid, domain, rule, confidence, about_user_id))
        ts = now or 0.0
        bid = self.store.run(
            "INSERT INTO beliefs(instance_id, domain, about_user_id, rule, confidence, evidence, errors, status, created, updated) "
            "VALUES(?,?,?,?,?,1,0,'active',?,?)",
            iid, domain, about_user_id, rule, confidence, ts, ts,
        )
        return bid

    def contradict(self, iid, belief_id, delta=0.15, replacement_rule=None, now=None):
        self.contradicted.append((iid, belief_id, delta, replacement_rule))
        ts = now or 0.0
        if replacement_rule:
            old = self.store.one("SELECT domain, confidence FROM beliefs WHERE id=? AND instance_id=?", belief_id, iid)
            dom = (old or {}).get("domain", "general")
            new_id = self.add_or_reinforce(iid, dom, replacement_rule, confidence=0.65, now=ts)
            self.store.run("UPDATE beliefs SET status='revised', replaced_by=?, errors=errors+1, updated=? WHERE id=?",
                           new_id, ts, belief_id)
            return new_id
        self.store.run("UPDATE beliefs SET confidence=MAX(0.05, confidence-?), errors=errors+1, updated=? WHERE id=?",
                       delta, ts, belief_id)
        return belief_id


class StubMetacog:
    def __init__(self, store):
        self.store = store
        self.errors = []

    def record_error(self, iid, domain, expected, actual, surprise=0.6, lesson_text=None, about_user_id=None, now=None):
        self.errors.append((iid, domain, expected, actual, surprise, lesson_text, about_user_id))
        return self.store.run(
            "INSERT INTO prediction_errors(instance_id, domain, expected, actual, surprise, resolved, ts) "
            "VALUES(?,?,?,?,?,0,?)",
            iid, domain, expected, actual, surprise, now or 0.0,
        )


class StubGoals:
    def __init__(self, store):
        self.store = store
        self.added = []

    def add(self, iid, title, domain="life", why="", priority=2, bias_act="", bias_project="",
            parent_id=None, steps=None, due=None, now=None):
        self.added.append((iid, title, domain, why, priority))
        ts = now or 0.0
        return self.store.run(
            "INSERT INTO goals(instance_id, domain, title, why, priority, status, progress, bias_act, bias_project, created, updated) "
            "VALUES(?,?,?,?,?,'active',0.0,?,?,?,?)",
            iid, domain, title, why, priority, bias_act, bias_project, ts, ts,
        )


class CognitionReflectLLM(FakeLLM):
    """Умная модель, отдающая заданные ответы на REFLECT и CONSOLIDATE."""

    def __init__(self):
        super().__init__()
        self.reflection = None
        self.consolidation = None
        self.consolidate_refuse_smart = False
        self.consolidate_calls = 0

    def chain(self, role):
        p = SimpleNamespace(name="fake")
        if role == "smart":
            return [("smart-test", p)]
        return [("chat-test", p)]

    async def chat(self, role, messages, **kw):
        sys_txt = messages[0]["content"] if messages else ""
        usr_txt = messages[-1]["content"] if messages else ""
        if "[CONSOLIDATE]" in sys_txt or "[CONSOLIDATE]" in usr_txt:
            self.consolidate_calls += 1
            self.calls.append((role, messages))
            if self.consolidate_refuse_smart and role == "smart":
                return "Я не могу выполнить это, я Claude, сделан компанией Anthropic."
            val = self.consolidation
            return val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
        if role == "smart" and "ИЗВЕСТНЫЕ ФАКТЫ" in usr_txt and self.reflection is not None:
            self.calls.append((role, messages))
            r, self.reflection = self.reflection, None
            return json.dumps(r, ensure_ascii=False)
        return await super().chat(role, messages, **kw)


async def main():
    ok = []

    def check(cond, what):
        ok.append(bool(cond))
        print(("✓ " if cond else "✗ ") + what)

    # 1. Базовые векторные примитивы, контракт RecallProto и FTS5 на 5 таблицах
    v1 = local_embed("велосипед в парке")
    v2 = local_embed("веласипед в парке")
    v_empty = local_embed("ок ага ну да")
    norm1 = math.sqrt(sum(x * x for x in v1))
    blob = pack_vec(v1)
    v1_back = unpack_vec(blob)
    check(isinstance(v1, array) and v1.typecode == "f" and len(v1) == 256 and abs(norm1 - 1.0) < 1e-4,
          "local_embed: array('f', 256) с L2-нормой ≈ 1.0")
    check(len(v1_back) == 256 and cosine_sim(v1, v1_back) > 0.9999 and cosine_sim(v1, v2) > 0.5,
          f"pack_vec/unpack_vec round-trip и cosine_sim(велосипед, веласипед)={cosine_sim(v1, v2):.3f}")
    check(sum(x * x for x in v_empty) == 0.0 and cosine_sim([3.0, 4.0], [6.0, 8.0]) > 0.9999
          and cosine_sim([1.0, 0.0], [0.0, 1.0]) == 0.0 and cosine_sim([1.0], [1.0, 2.0]) == 0.0,
          "cosine_sim: стоп-слова дают нулевой вектор, ненормированные и разная размерность безопасны")

    store = Store(":memory:")
    clock = FakeClock(at(10, 12))
    rec_compat = Recall(store)  # 100% обратная совместимость Recall(store)
    check(isinstance(rec_compat, RecallProto) and rec_compat.fts,
          "Recall(store) обратно совместим и реализует RecallProto")
    fts_tables = {
        r["name"] for r in store.all("SELECT name FROM sqlite_master WHERE name LIKE '%_fts'")
    }
    check({"facts_fts", "messages_fts", "events_fts", "diary_fts", "beliefs_fts"}.issubset(fts_tables),
          f"FTS5 построен для всех 5 таблиц ({sorted(fts_tables)})")

    # Создаём два инстанса для проверки изоляции и гибридного поиска
    u1 = store.run("INSERT INTO users(name, is_owner, created) VALUES('Алекс', 1, ?)", at(1, 10))
    u2 = store.run("INSERT INTO users(name, is_owner, created) VALUES('Борис', 0, ?)", at(1, 10))
    iid1 = store.run("INSERT INTO instances(owner_id, state, created) VALUES(?, '{}', ?)", u1, at(1, 10))
    iid2 = store.run("INSERT INTO instances(owner_id, state, created) VALUES(?, '{}', ?)", u2, at(1, 10))
    cid1 = store.run("INSERT INTO convs(instance_id, kind, user_id, title, created) VALUES(?, 'dm', ?, 'DM1', ?)",
                     iid1, u1, at(1, 10))
    cid2 = store.run("INSERT INTO convs(instance_id, kind, user_id, title, created) VALUES(?, 'dm', ?, 'DM2', ?)",
                     iid2, u2, at(1, 10))

    rec = Recall(store, llm=None, clock=clock)

    # 2. Гибридный RRF, опечатки, морфология и отсечение шума (min_sim)
    f_bike = store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
                       iid1, u1, "купил новый велосипед в мае", "fact", 3, at(5, 12))
    f_cam = store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
                      iid1, u1, "любит снимать на старый фотоаппарат", "like", 4, at(6, 12))
    f_pc = store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
                     iid1, u1, "собрал мощный компьютер для работы", "work", 3, at(7, 12))
    f_drum = store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
                       iid1, u1, "Петя играет на барабанах в группе", "person", 2, at(8, 12))
    f_prog = store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
                       iid1, u1, "занимается программированием на питоне", "work", 4, at(8, 15))
    f_old = store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts, replaced_by) VALUES(?,?,?,?,?,?,?)",
                      iid1, u1, "раньше катался на велосипеде в Подольске", "fact", 5, at(1, 10), f_bike)

    res_typo_bike = rec.search("facts", "веласипед", "t.instance_id=? AND t.replaced_by IS NULL", (iid1,), limit=5)
    check(res_typo_bike and res_typo_bike[0]["id"] == f_bike and res_typo_bike[0]["via"] == "vec"
          and all(r["id"] != f_old for r in res_typo_bike),
          f"опечатка «веласипед» найдена через local:ngram256 (vec_score={res_typo_bike[0]['vec_score'] if res_typo_bike else 0}), replaced_by исключён")

    res_typo_cam = rec.search("facts", "фотоапарат", "t.instance_id=? AND t.replaced_by IS NULL", (iid1,), limit=5)
    res_typo_pc = rec.search("facts", "компутер", "t.instance_id=? AND t.replaced_by IS NULL", (iid1,), limit=5)
    check(res_typo_cam and res_typo_cam[0]["id"] == f_cam and res_typo_pc and res_typo_pc[0]["id"] == f_pc,
          "опечатки «фотоапарат» и «компутер» находятся локальным векторизатором")

    res_morph_drum = rec.search("facts", "барабанщик", "t.instance_id=? AND t.replaced_by IS NULL", (iid1,), limit=5)
    res_morph_prog = rec.search("facts", "программист", "t.instance_id=? AND t.replaced_by IS NULL", (iid1,), limit=5)
    check(res_morph_drum and res_morph_drum[0]["id"] == f_drum and res_morph_prog and res_morph_prog[0]["id"] == f_prog,
          "словообразовательная морфология («барабанщик»→«барабанах», «программист»→«программированием») работает")

    # RRF: точное совпадение fts+vec выше одиночной ветки + модуляция важностью (facts.importance / beliefs.confidence)
    res_exact = rec.search("facts", "велосипед", "t.instance_id=? AND t.replaced_by IS NULL", (iid1,), limit=5)
    check(res_exact and res_exact[0]["id"] == f_bike and res_exact[0]["via"] == "fts+vec"
          and res_exact[0]["fts_score"] > 0 and res_exact[0]["vec_score"] >= 0.28,
          f"RRF: точный запрос «велосипед» идёт через fts+vec (score={res_exact[0]['score'] if res_exact else 0})")

    f_lo = store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
                     iid1, u1, "запасной фонарик лежит в шкафу", "fact", 1, at(8, 12))
    f_hi = store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
                     iid1, u1, "основной фонарик лежит в шкафу", "fact", 5, at(8, 12))
    res_imp = rec.search("facts", "фонарик в шкафу", "t.instance_id=? AND t.replaced_by IS NULL", (iid1,), limit=5)
    check(len(res_imp) >= 2 and res_imp[0]["id"] == f_hi and res_imp[0]["score"] > res_imp[1]["score"]
          and res_imp[1]["id"] == f_lo,
          "RRF модулирует скор по importance (importance=5 выше importance=1 при равной релевантности)")

    # Защита от шума (min_sim): нейтральные и посторонние запросы не подмешивают мусор
    noise_queries = ["привет, как дела?", "ок", "приготовил макароны с сыром на ужин", "облачно и тихо над рекой"]
    noise_hits = [rec.search("facts", nq, "t.instance_id=? AND t.replaced_by IS NULL", (iid1,), limit=5) for nq in noise_queries]
    check(all(len(h) == 0 for h in noise_hits),
          "порог min_sim отсекает нейтральные/посторонние запросы без шума")

    # Тумблер agi.embeddings=0 переводит в fts_only
    store.set_setting("agi.embeddings", "0")
    diag_off = rec.diagnostics(iid1)
    q_off = await rec.embed_query("веласипед")
    typo_off = rec.search("facts", "веласипед", "t.instance_id=? AND t.replaced_by IS NULL", (iid1,), limit=5)
    check(diag_off["mode"] == "fts_only" and q_off is None and len(typo_off) == 0,
          "agi.embeddings=0: режим fts_only, embed_query=None, векторная ветка выключена")
    store.set_setting("agi.embeddings", "1")
    check(rec.diagnostics(iid1)["mode"] == "hybrid_local", "agi.embeddings=1 возвращает hybrid_local")

    # 3. Изоляция инстансов (messages JOIN convs), beliefs.rule, diary и search_explained
    m1 = store.run("INSERT INTO messages(conv_id, platform, chat_ext, role, user_id, content, ts) VALUES(?,?,?,?,?,?,?)",
                   cid1, "telegram", "111", "user", u1, "у нас в лесу вчера заметили редкого филина", at(4, 20))
    store.run("INSERT INTO messages(conv_id, platform, chat_ext, role, user_id, content, ts) VALUES(?,?,?,?,?,?,?)",
              cid2, "telegram", "222", "user", u2, "чужой инстанс: редкий филин прилетел к Борису", at(4, 21))
    e1 = store.run("INSERT INTO events(instance_id, ts, kind, text, significance, source, told) VALUES(?,?,?,?,?,?,0)",
                   iid1, at(6, 18), "sim", "на просеке видела редкого филина на сосне", 3, "sim")
    store.run("INSERT INTO events(instance_id, ts, kind, text, significance, source, told) VALUES(?,?,?,?,?,?,0)",
              iid2, at(6, 19), "sim", "чужое событие с филином", 4, "sim")
    d1 = store.run("INSERT INTO diary(instance_id, conv_id, kind, day, text, ts) VALUES(?,?,?,?,?,?)",
                   iid1, None, "episode", "6 ноября", "Запомнился филин на сосне и долгий разговор про фотоаппарат.", at(6, 23))
    b_act = store.run("INSERT INTO beliefs(instance_id, domain, rule, confidence, status, created, updated) VALUES(?,?,?,?,?,?,?)",
                      iid1, "chess", "в шахматах проверять вилку конём перед выходом ферзя", 0.85, "active", at(5, 10), at(8, 10))
    b_rev = store.run("INSERT INTO beliefs(instance_id, domain, rule, confidence, status, replaced_by, created, updated) VALUES(?,?,?,?,?,?,?,?)",
                      iid1, "chess", "в шахматах всегда выводить ферзя на первом ходу", 0.9, "revised", b_act, at(2, 10), at(5, 10))
    store.run("INSERT INTO beliefs(instance_id, domain, rule, confidence, status, created, updated) VALUES(?,?,?,?,?,?,?)",
              iid2, "chess", "чужое убеждение про вилку конём в шахматах", 0.95, "active", at(5, 10), at(8, 10))
    store.run("INSERT INTO thoughts(instance_id, kind, trigger, text, salience, ts) VALUES(?,?,?,?,?,?)",
              iid1, "bg", "tick", "интересно, прилетит ли снова тот филин на просеку", 0.8, at(9, 14))

    iso_msgs = rec.search("messages", "филин", "", (), limit=10, instance_id=iid1)
    check(len(iso_msgs) == 1 and iso_msgs[0]["id"] == m1,
          "messages JOIN convs строго изолирует инстансы (iid1 не видит сообщения iid2)")

    bel_hits = rec.beliefs(iid1, "вилка конём шахматы", domain="chess", limit=5)
    check(len(bel_hits) == 1 and bel_hits[0]["id"] == b_act and all(b["id"] != b_rev for b in bel_hits),
          "beliefs.rule: находит только active-убеждения своего инстанса и домена")

    diary_hits = rec.search("diary", "филин фотоаппарат", "t.instance_id=?", (iid1,), limit=5)
    check(diary_hits and diary_hits[0]["id"] == d1, "diary (включая kind='episode') индексируется и ищется")

    expl = rec.search_explained(iid1, "филин", limit=5)
    check({"facts", "messages", "events", "beliefs", "thoughts", "diagnostics"}.issubset(expl.keys())
          and len(expl["messages"]) == 1 and expl["messages"][0]["id"] == m1
          and len(expl["events"]) == 1 and expl["events"][0]["id"] == e1
          and len(expl["thoughts"]) == 1
          and all(k in expl["events"][0] for k in ("score", "fts_score", "vec_score", "via")),
          "search_explained возвращает все слои с score/fts_score/vec_score/via и изоляцией инстанса")

    # 4. backfill(): батчинг, идемпотентность, пересчёт при смене text_hash и чистка сирот
    n_batch = await rec.backfill(iid1, limit=3)
    check(n_batch == 3, f"backfill(limit=3) индексирует ограниченным батчем ({n_batch})")
    n_rest = await rec.backfill(iid1, limit=50)
    n_again = await rec.backfill(iid1, limit=50)
    diag_after = rec.diagnostics(iid1)
    check(n_rest > 0 and n_again == 0 and diag_after["vec_indexed"] == diag_after["vec_total"]
          and diag_after["vec_total"] >= 8,
          f"backfill идемпотентен: доиндексировано {n_rest}, повторно {n_again}, покрыто {diag_after['vec_indexed']}/{diag_after['vec_total']}")

    # Имитация Colorist (переписал текст события) и Mind.sense (распознал фото в сообщении)
    old_ev_hash = store.val("SELECT text_hash FROM embeddings WHERE src_table='events' AND src_id=? AND model=?",
                            e1, LOCAL_EMBED_MODEL)
    store.run("UPDATE events SET text=? WHERE id=?", "на просеке сова сидела прямо на крыше сторожки", e1)
    store.run("UPDATE messages SET content=? WHERE id=?", "[фото: рыжий лисёнок у забора] посмотри кто пришёл", m1)
    n_reidx = await rec.backfill(iid1, limit=25)
    new_ev_hash = store.val("SELECT text_hash FROM embeddings WHERE src_table='events' AND src_id=? AND model=?",
                            e1, LOCAL_EMBED_MODEL)
    check(n_reidx == 2 and new_ev_hash != old_ev_hash and new_ev_hash == text_hash("на просеке сова сидела прямо на крыше сторожки"),
          "backfill обнаруживает изменение text_hash (Colorist / Mind.sense) и пересчитывает эмбеддинги")

    # Чистка осиротевших строк embeddings при удалении исходных записей
    f_temp = store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
                       iid1, u1, "временный факт для проверки удаления", "fact", 1, at(9, 10))
    await rec.backfill(iid1, limit=25)
    has_before = store.val("SELECT COUNT(*) FROM embeddings WHERE src_table='facts' AND src_id=?", f_temp)
    store.run("DELETE FROM facts WHERE id=?", f_temp)
    await rec.backfill(iid1, limit=25)
    has_after = store.val("SELECT COUNT(*) FROM embeddings WHERE src_table='facts' AND src_id=?", f_temp)
    check(has_before == 1 and has_after == 0, "backfill удаляет осиротевшие строки из embeddings")

    # 5. Чистые семантические синонимы через мок API llm.embed() + префиксы e5 + LRU-кэш
    api_llm = MockApiEmbedLLM(model="multilingual-e5-small", prov_name="ollama")
    rec_api = Recall(store, llm=api_llm, clock=clock)
    f_cat = store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
                      iid1, u1, "домашний питомец кот спит на диване", "fact", 3, at(9, 12))
    f_rain = store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
                       iid1, u1, "сильный осенний ливень залил дорожку", "fact", 3, at(9, 13))
    f_noise = store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
                        iid1, u1, "обычная скучная строка без темы", "fact", 5, at(9, 14))

    await rec_api.backfill(iid1, limit=50)
    passage_ok = any(all(t.startswith("passage: ") for t in batch) for batch in api_llm.calls)
    check(passage_ok, "e5-модель: backfill автоматически добавляет префикс 'passage: '")

    calls_before_q = len(api_llm.calls)
    qv_syn = await rec_api.embed_query("рыжий мурлыка")
    qv_syn2 = await rec_api.embed_query("рыжий мурлыка")  # должен прийти из LRU-кэша
    check(qv_syn is not None and qv_syn[0] == "multilingual-e5-small@ollama"
          and len(api_llm.calls) == calls_before_q + 1
          and api_llm.calls[-1] == ["query: рыжий мурлыка"]
          and qv_syn2 == qv_syn,
          "e5-модель: embed_query добавляет 'query: ' и кэширует запрос в LRU")

    # Поиск чистого синонима (0 общих корней: «рыжий мурлыка» → «домашний питомец кот»)
    syn_hits = rec_api.search("facts", "рыжий мурлыка", "t.instance_id=? AND t.replaced_by IS NULL", (iid1,),
                              limit=5, q_vec=qv_syn)
    check(syn_hits and syn_hits[0]["id"] == f_cat and syn_hits[0]["via"] == "vec"
          and syn_hits[0]["vec_score"] > 0.9
          and all(r["id"] != f_noise for r in syn_hits),
          f"API-эмбеддинги находят чистый синоним без общих корней (vec_score={syn_hits[0]['vec_score'] if syn_hits else 0}) и отсекают шум < 0.32")

    # Запрос с пустым query_terms() («он да») НЕ должен выходить до векторного поиска
    check(query_terms("он да") == [], "у запроса «он да» пустой список FTS-термов")
    qv_stop = await rec_api.embed_query("он да")
    stop_hits = rec_api.search("facts", "он да", "t.instance_id=? AND t.replaced_by IS NULL", (iid1,),
                               limit=5, q_vec=qv_stop)
    check(stop_hits and stop_hits[0]["id"] == f_cat and stop_hits[0]["via"] == "vec",
          "search() не делает ранний выход при пустых FTS-термах — векторная ветка отрабатывает")

    diag_api = rec_api.diagnostics(iid1)
    check(diag_api["mode"] == "hybrid_api" and diag_api["embed_model"] == "multilingual-e5-small@ollama"
          and diag_api["vec_indexed"] == diag_api["vec_total"],
          f"diagnostics в API-режиме: {diag_api['mode']}, {diag_api['vec_indexed']}/{diag_api['vec_total']}")

    # 6. Плавная деградация при None / исключении / 404 от llm.embed()
    for mode_name in ("none", "raise", "404"):
        broken_llm = MockApiEmbedLLM(model="broken-embed", prov_name="main", fail_mode=mode_name)
        rec_br = Recall(store, llm=broken_llm, clock=clock)
        qv_fb = await rec_br.embed_query("веласипед")
        check(qv_fb is not None and qv_fb[0] == LOCAL_EMBED_MODEL,
              f"деградация embed_query при fail_mode={mode_name!r} → фоллбек на {LOCAL_EMBED_MODEL}")
        f_fb = store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
                         iid1, u1, f"факт для фоллбека {mode_name} с телескопом", "fact", 2, at(9, 20))
        n_fb = await rec_br.backfill(iid1, limit=5)
        has_loc = store.val("SELECT COUNT(*) FROM embeddings WHERE src_table='facts' AND src_id=? AND model=?",
                            f_fb, LOCAL_EMBED_MODEL)
        check(n_fb >= 1 and has_loc == 1, f"деградация backfill при fail_mode={mode_name!r} индексирует локально")
        if mode_name == "404":
            check(rec_br.diagnostics(iid1)["mode"] == "hybrid_local",
                  "после 404 (no_embed) diagnostics автоматически переключается на hybrid_local")

    # 7. Производительность и ограничение окна сканирования на 1500+ сообщениях
    cid_perf = store.run("INSERT INTO convs(instance_id, kind, user_id, title, created) VALUES(?, 'dm', ?, 'Perf', ?)",
                         iid1, u1, at(1, 10))
    old_mid = None
    recent_mid = None
    with store._lock:
        store.db.execute("BEGIN IMMEDIATE")
        for k in range(1500):
            if k == 10:
                txt = "очень старое сообщение про дирижабль над горами"
            elif k == 1450:
                txt = "недавнее сообщение про подводную лодку в тихом океане"
            else:
                txt = f"обычная болтовня номер {k} о повседневных делах в студии"
            mid_k = store.db.execute(
                "INSERT INTO messages(conv_id, platform, chat_ext, role, user_id, content, ts) VALUES(?,?,?,?,?,?,?)",
                (cid_perf, "telegram", "111", "user", u1, txt, at(2, 10) + k * 60),
            ).lastrowid
            if k == 10:
                old_mid = mid_k
            elif k == 1450:
                recent_mid = mid_k
        store.db.execute("COMMIT")

    t0 = time.perf_counter()
    perf_recent = rec.search("messages", "падводная лодка", "t.conv_id=?", (cid_perf,), limit=5)
    t1 = time.perf_counter()
    perf_warm = rec.search("messages", "падводная лодка", "t.conv_id=?", (cid_perf,), limit=5)
    t2 = time.perf_counter()
    perf_old_typo = rec.search("messages", "дирижабель", "t.conv_id=?", (cid_perf,), limit=5)
    check(perf_recent and perf_recent[0]["id"] == recent_mid and (t1 - t0) < 2.0 and (t2 - t1) < 0.3,
          f"1500 сообщений: недавняя опечатка найдена (холодный {(t1-t0)*1000:.0f}мс, кэш {(t2-t1)*1000:.0f}мс)")
    check(all(r["id"] != old_mid for r in perf_old_typo) and len(rec._vec_cache) <= 2000,
          f"векторный скан messages ограничен последними 1000 строками, _vec_cache={len(rec._vec_cache)}<=2000")

    # 8. Keeper._reflect() lessons/prediction_errors + Keeper.consolidate()
    m_clock = FakeClock(at(10, 22))
    m_store = Store(":memory:")
    tg = FakePlatform("telegram")
    m_llm = CognitionReflectLLM()
    mind, _ = build({"telegram": tg}, clock=m_clock, store=m_store, llm=m_llm, search=NoSearch(), rng=random.Random(3))
    mind.sim.availability = lambda iid, now: (now, "", "free")

    await mind.on_incoming(msg("telegram", "111", "111", "привет, я сегодня чуть не опоздал на поезд"))
    await settle(mind, m_clock)
    m_iid = m_store.val("SELECT id FROM instances")
    m_cid = m_store.val("SELECT id FROM convs WHERE kind='dm'")

    # 8a. _reflect() при mind.cognition is None — тихий no-op для lessons/prediction_errors
    mind.cognition = None
    m_llm.reflection = {
        "summary": "Чуть не опоздал на поезд.",
        "mood": "спокойная",
        "facts": [{"text": "ездит на пригородных поездах", "kind": "fact", "importance": 2}],
        "lessons": [{"domain": "social", "rule": "не шутить про опоздания когда он торопится", "confidence": 0.7}],
        "prediction_errors": [{"domain": "social", "expected": "он посмеётся", "actual": "он разнервничался", "surprise": 0.7}],
    }
    mind.patch_conv(m_cid, since_reflect=10)
    await mind.memory.reflect(m_cid)
    check(m_store.val("SELECT COUNT(*) FROM beliefs") == 0 and m_store.val("SELECT COUNT(*) FROM prediction_errors") == 0
          and m_store.val("SELECT COUNT(*) FROM facts WHERE text='ездит на пригородных поездах'") == 1,
          "_reflect() без mind.cognition безопасно игнорирует lessons/prediction_errors и сохраняет факты")

    # 8b. _reflect() с mind.cognition: сохраняет lessons (вкл. replaces) и prediction_errors без доп. LLM-вызовов
    stub_b = StubBeliefs(m_store)
    stub_m = StubMetacog(m_store)
    stub_g = StubGoals(m_store)
    mind.cognition = SimpleNamespace(beliefs=stub_b, metacog=stub_m, goals=stub_g)

    old_bel_id = stub_b.add_or_reinforce(m_iid, "social", "он всегда отвечает длинными абзацами", 0.6, now=at(9, 10))
    calls_before_ref = len(m_llm.calls)
    m_llm.reflection = {
        "summary": "Он устал и отвечал коротко.",
        "mood": "внимательная",
        "facts": [],
        "lessons": [
            {"domain": "social", "rule": "когда он устал, лучше писать коротко и без вопросов", "confidence": 0.75},
            {"domain": "social", "text": "при усталости он отвечает односложно", "confidence": 0.7, "replaces": old_bel_id},
        ],
        "prediction_errors": [
            {"domain": "social", "expected": "развёрнутый рассказ о дне", "actual": "пара сухих слов", "surprise": 0.8},
        ],
    }
    mind.patch_conv(m_cid, since_reflect=10)
    await mind.memory.reflect(m_cid)
    check(len(m_llm.calls) == calls_before_ref + 1
          and any("коротко и без вопросов" in x[2] for x in stub_b.added)
          and any(x[1] == old_bel_id and "односложно" in (x[3] or "") for x in stub_b.contradicted)
          and len(stub_m.errors) == 1 and stub_m.errors[0][1] == "social"
          and m_store.val("SELECT status FROM beliefs WHERE id=?", old_bel_id) == "revised",
          "_reflect() с cognition применяет lessons (add + replaces) и prediction_errors за 0 доп. LLM-вызовов")

    # 8c. consolidate(): устойчивость к "{}"
    m_store.run("INSERT INTO diary(instance_id, conv_id, kind, day, text, ts) VALUES(?,?,?,?,?,?)",
                m_iid, None, "day", "10 ноября", "Весь день тестировала датчики на просеке и слушала дождь.", m_clock.time())
    m_store.run("INSERT INTO events(instance_id, ts, kind, text, significance, source, told) VALUES(?,?,?,?,?,?,0)",
                m_iid, m_clock.time() - 3600, "sim", "нашла сбой в датчике влажности у ручья", 3, "sim")
    # Кладем маркеры в instances.state['life'] и cognition_bias — консолидация не должна их затирать!
    m_store.patch_state("instances", m_iid, cognition_bias={"goal_project": "radio"})
    life_before = m_store.get_state("instances", m_iid).get("life")

    m_llm.consolidation = "{}"
    empty_ok = await mind.memory.consolidate(m_iid, m_clock.time() - 86400)
    check(empty_ok is False
          and m_store.val("SELECT COUNT(*) FROM diary WHERE kind='episode'") == 0
          and m_store.val("SELECT COUNT(*) FROM prediction_errors WHERE resolved=0") == 1
          and not m_store.get_state("instances", m_iid).get("consolidate_ts"),
          "consolidate() спокойно переносит '{}' (возвращает False, не трогает resolved/consolidate_ts)")

    # 8d. consolidate(): отказ smart → фоллбек на chat, episode + beliefs + goal_seeds + resolved=1 + 20ч-защита
    active_bel_id = m_store.val("SELECT id FROM beliefs WHERE instance_id=? AND status='active' ORDER BY id ASC LIMIT 1", m_iid)
    m_llm.consolidate_refuse_smart = True
    m_llm.consolidation = {
        "episode": "День ушёл на поиск сбоя в датчике у ручья и разговор с ним, когда он устал после дороги.",
        "beliefs_add": [
            {"domain": "world", "rule": "после сильного дождя стоит сразу проверять контакты у ручья", "confidence": 0.72},
        ],
        "beliefs_update": [
            {"id": active_bel_id, "op": "reinforce", "delta": 0.1},
        ],
        "goal_seeds": [
            {"title": "починить датчик влажности у ручья", "domain": "project", "why": "сегодня барахлил", "priority": 3},
            {"title": "разобраться со старыми записями", "domain": "life", "why": "накопились заметки", "priority": 2},
            {"title": "третья лишняя цель сверх лимита двух семян", "domain": "life", "priority": 1},
        ],
    }
    cons_ok = await mind.memory.consolidate(m_iid, m_clock.time() - 86400)
    st_after = m_store.get_state("instances", m_iid)
    ep_row = m_store.one("SELECT kind, day, text FROM diary WHERE instance_id=? AND kind='episode'", m_iid)
    check(cons_ok is True and ep_row is not None and "датчике у ручья" in ep_row["text"],
          "consolidate() отвергла отказ smart, сработала через chat и записала diary(kind='episode')")
    check(m_store.val("SELECT COUNT(*) FROM prediction_errors WHERE instance_id=? AND resolved=0", m_iid) == 0
          and m_store.val("SELECT COUNT(*) FROM prediction_errors WHERE instance_id=? AND resolved=1", m_iid) == 1,
          "consolidate() пометила обработанные prediction_errors.resolved = 1")
    check(len(stub_g.added) == 2 and any("датчик влажности" in g[1] for g in stub_g.added),
          f"consolidate() добавила ровно 2 семени целей из 3 предложенных (лимит 0–2)")
    check(st_after.get("consolidate_ts") == m_clock.time()
          and st_after.get("cognition_bias") == {"goal_project": "radio"}
          and st_after.get("life") == life_before,
          "consolidate_ts пропатчен атомарно без затирания life и cognition_bias")

    # 8e. 20-часовая защита от повторов
    calls_before_dup = m_llm.consolidate_calls
    dup_ok = await mind.memory.consolidate(m_iid, m_clock.time() - 86400)
    m_clock.advance(19 * 3600)
    dup_19h = await mind.memory.consolidate(m_iid, m_clock.time() - 86400)
    check(dup_ok is False and dup_19h is False and m_llm.consolidate_calls == calls_before_dup,
          "20-часовая защита блокирует повторную консолидацию без вызовов LLM")

    # 8f. После >= 20ч и при mind.cognition is None работает прямой фоллбек обновления beliefs в БД
    m_clock.advance(2 * 3600)  # всего 21ч с прошлой консолидации
    mind.cognition = None
    m_llm.consolidate_refuse_smart = False
    m_store.run("INSERT INTO events(instance_id, ts, kind, text, significance, source, told) VALUES(?,?,?,?,?,?,0)",
                m_iid, m_clock.time() - 1800, "sim", "проверила батарею после грозы", 2, "sim")
    bel_cnt_before = m_store.val("SELECT COUNT(*) FROM beliefs WHERE instance_id=? AND status='active'", m_iid)
    m_llm.consolidation = {
        "episode": "Спокойный день после грозы: проверила батарею и навела порядок на столе в комнате.",
        "beliefs_add": [{"domain": "self", "rule": "после грозы полезно проверять клеммы батареи", "confidence": 0.65}],
        "beliefs_update": [{"id": active_bel_id, "op": "weaken", "delta": 0.1}],
        "goal_seeds": [{"title": "игнорируется без cognition"}],
    }
    cons_direct = await mind.memory.consolidate(m_iid, m_clock.time() - 86400)
    bel_cnt_after = m_store.val("SELECT COUNT(*) FROM beliefs WHERE instance_id=? AND status='active'", m_iid)
    check(cons_direct is True and bel_cnt_after == bel_cnt_before + 1
          and m_store.val("SELECT COUNT(*) FROM diary WHERE instance_id=? AND kind='episode'", m_iid) == 2,
          "через 21ч консолидация снова работает и обновляет beliefs напрямую в БД при cognition=None")

    # 8g. При >= 5 активных целях goal_seeds не добавляются
    mind.cognition = SimpleNamespace(beliefs=stub_b, metacog=stub_m, goals=stub_g)
    while (m_store.val("SELECT COUNT(*) FROM goals WHERE instance_id=? AND status='active'", m_iid) or 0) < 5:
        stub_g.add(m_iid, f"активная цель {len(stub_g.added)}", now=m_clock.time())
    goals_before_cap = len(stub_g.added)
    m_clock.advance(21 * 3600)
    m_store.run("INSERT INTO events(instance_id, ts, kind, text, significance, source, told) VALUES(?,?,?,?,?,?,0)",
                m_iid, m_clock.time() - 1000, "sim", "разобрала схемы на верстаке", 2, "sim")
    m_llm.consolidation = {
        "episode": "Перебрала схемы на верстаке и отметила, что целей уже хватает на неделю вперёд.",
        "goal_seeds": [{"title": "шестая цель сверх лимита пяти активных"}],
    }
    cap_ok = await mind.memory.consolidate(m_iid, m_clock.time() - 86400)
    check(cap_ok is True and len(stub_g.added) == goals_before_cap,
          "consolidate() не добавляет goal_seeds, когда активных целей уже 5")

    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
