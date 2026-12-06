"""Гибридный поиск по памяти: SQLite FTS5 + векторные эмбеддинги (RRF + min_sim).

Поддерживает два режима векторной ветки:
- API-эмбеддинги через llm.embed() (когда настроена роль embed и включён agi.embeddings);
- детерминированный pure-Python фоллбек local:ngram256 (стемминг Snowball + символьные 3/4-граммы
  + знаковое хеширование blake2b в L2-нормированный array('f')), ловит опечатки и морфологию без сети.
Если SQLite собран без FTS5 — запасной лексический поиск через Python-подстроки.
"""
from __future__ import annotations

from array import array
from collections import OrderedDict
from functools import lru_cache
import hashlib
import logging
import math
import operator
import re
import time

from .cognition.contracts import is_agi_enabled

log = logging.getLogger("recall")

WORD = re.compile(r"[a-zа-яё0-9]+", re.I)
STOP = set("""а без бы был была были было быть в вам вас ваш вот все всё всего вы где да даже для до его ее её если есть
еще ещё же за здесь и из или им их к как ко когда кто ли либо мне меня мы на над не нет ни но ну о об однако он она они
оно от по под при про с со так также такой там те тебе тебя то того тоже той только том ты у уже хотя чего чей чем что
чтобы чье чьё эта эти это этот я ага ок окей щас сейчас просто очень вообще кстати типа короче ладно давай
какой какая какое какие каких который которая которое которые свой своя свое свои мой моя мое мои твой твоя твое твои
наш наша наше наши этого этой этом тот там тут сам сама сами себя себе нас вас них ними будет будут может можно надо
нужно хочу хочешь знаю знаешь думаю помнишь""".split())

TABLES: dict[str, str] = {
    "facts": "text",
    "messages": "content",
    "events": "text",
    "diary": "text",
    "beliefs": "rule",
}
BACKFILL_ORDER: tuple[str, ...] = ("facts", "beliefs", "diary", "events", "messages")

LOCAL_EMBED_MODEL = "local:ngram256"
LOCAL_EMBED_DIM = 256
RRF_K = 60
MIN_SIM_API = 0.32
MIN_SIM_LOCAL = 0.28
W_VEC_API = 1.15
W_VEC_LOCAL = 1.0
MESSAGES_VEC_LIMIT = 1000
OTHER_VEC_LIMIT = 2000
QUERY_CACHE_MAX = 128
VEC_CACHE_MAX = 2000

try:  # русский стеммер Snowball (pip snowballstemmer); без него — грубое обрезание окончаний
    import snowballstemmer
    _RU = snowballstemmer.stemmer("russian")
except ImportError:
    _RU = None


@lru_cache(maxsize=8192)
def _stem_ru(w: str) -> str:
    s = _RU.stemWord(w)
    return s if len(s) >= 2 else w


def stem(w: str) -> str:
    """Основа для поиска по префиксу. Русские слова — Snowball («ужей» → «уж»), латиница — без окончания."""
    if _RU and re.search("[а-я]", w):
        return _stem_ru(w)
    n = len(w)
    return w if n <= 3 else w[:max(3, n - 1 if n <= 4 else n - 2 if n <= 6 else n - 3)]


def query_terms(text: str, limit: int = 12) -> list[str]:
    """Слова → основы для поиска по префиксу: без коротких и служебных слов."""
    out = []
    for w in WORD.findall((text or "").lower().replace("ё", "е")):
        if len(w) < 3 or w in STOP or w.isdigit():
            continue
        st = stem(w)
        if st not in out:
            out.append(st)
    return out[:limit]


def text_hash(text: str) -> str:
    """Стабильный короткий хеш текста для отслеживания изменений в таблице embeddings."""
    return hashlib.blake2b((text or "").strip().encode("utf-8"), digest_size=8).hexdigest()


@lru_cache(maxsize=16384)
def _hash_feature(feat: str, dim: int) -> tuple[int, float]:
    h = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
    idx = int.from_bytes(h[:4], "little") % dim
    sign = 1.0 if (h[4] & 1) else -1.0
    return idx, sign


def l2_normalize(vec) -> array:
    """Привести последовательность чисел к L2-нормированному array('f')."""
    arr = array("f", vec) if not (isinstance(vec, array) and vec.typecode == "f") else array("f", vec)
    norm_sq = sum(map(operator.mul, arr, arr))
    if norm_sq <= 1e-12:
        return array("f", [0.0] * len(arr))
    inv = 1.0 / math.sqrt(norm_sq)
    return array("f", (x * inv for x in arr))


def local_embed(text: str, dim: int = LOCAL_EMBED_DIM) -> array:
    """Pure-Python векторизатор: Snowball-стемминг + символьные 3/4-граммы + знаковый blake2b → L2 array('f')."""
    if dim <= 0:
        return array("f")
    vec = [0.0] * dim
    words = [
        w for w in WORD.findall((text or "").lower().replace("ё", "е"))
        if len(w) >= 2 and w not in STOP and not w.isdigit()
    ]
    if not words:
        return array("f", vec)
    feats: dict[str, float] = {}
    for w in words:
        st = stem(w)
        sk = "s:" + st
        feats[sk] = feats.get(sk, 0.0) + 1.2
        pad = f"<{st}>"
        n = len(pad)
        for i in range(n - 2):
            k = "3:" + pad[i:i + 3]
            feats[k] = feats.get(k, 0.0) + 1.0
        for i in range(n - 3):
            k = "4:" + pad[i:i + 4]
            feats[k] = feats.get(k, 0.0) + 0.85
    for feat, wt in feats.items():
        idx, sign = _hash_feature(feat, dim)
        vec[idx] += sign * wt
    norm_sq = sum(x * x for x in vec)
    if norm_sq <= 1e-12:
        return array("f", [0.0] * dim)
    inv = 1.0 / math.sqrt(norm_sq)
    return array("f", (x * inv for x in vec))


def pack_vec(vec) -> bytes:
    """Упаковать вектор float32 в BLOB для SQLite."""
    if isinstance(vec, array) and vec.typecode == "f":
        return vec.tobytes()
    return array("f", (float(x) for x in vec)).tobytes()


def unpack_vec(blob: bytes | memoryview) -> array:
    """Распаковать BLOB из SQLite обратно в array('f')."""
    a = array("f")
    if blob:
        a.frombytes(blob)
    return a


def cosine_sim(a, b) -> float:
    """Косинусное сходство двух векторов (pure stdlib, безопасно к ненормированным и нулевым векторам)."""
    if not a or not b or len(a) != len(b):
        return 0.0
    na = sum(map(operator.mul, a, a))
    nb = sum(map(operator.mul, b, b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    dot = sum(map(operator.mul, a, b))
    return max(-1.0, min(1.0, dot / math.sqrt(na * nb)))


def _dot_unit(a: array, b: array) -> float:
    """Быстрое скалярное произведение двух уже L2-нормированных array('f')."""
    if not a or len(a) != len(b):
        return 0.0
    return sum(map(operator.mul, a, b))


def _is_e5_model(model: str) -> bool:
    return "e5" in (model or "").lower()


def _lru_put(cache: OrderedDict, key, value, max_size: int):
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > max_size:
        cache.popitem(last=False)


class Recall:
    def __init__(self, store, llm=None, clock=None):
        self.store = store
        self.llm = llm
        self.clock = clock
        self._q_cache: OrderedDict[tuple[str, str, str], tuple[str, array]] = OrderedDict()
        self._vec_cache: OrderedDict[tuple[str, int, str, str], array] = OrderedDict()
        self._resolved_api_models: dict[str, str] = {}
        self.fts = self.ensure_fts()

    def _now(self) -> float:
        return float(self.clock.time()) if self.clock is not None else time.time()

    def _has_table(self, name: str) -> bool:
        return bool(self.store.val("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", name))

    def _has_fts(self, table: str) -> bool:
        return bool(self.fts and self.store.val("SELECT 1 FROM sqlite_master WHERE name=?", f"{table}_fts"))

    def ensure_fts(self) -> bool:
        db = self.store.db
        try:
            for table, col in TABLES.items():
                if not self._has_table(table):
                    continue
                ft = f"{table}_fts"
                exists = db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (ft,)).fetchone()
                if exists:
                    continue
                db.executescript(f"""
                    CREATE VIRTUAL TABLE {ft} USING fts5({col}, content='{table}', content_rowid='id',
                        tokenize='unicode61 remove_diacritics 2');
                    CREATE TRIGGER {table}_fts_ai AFTER INSERT ON {table} BEGIN
                        INSERT INTO {ft}(rowid, {col}) VALUES (new.id, new.{col});
                    END;
                    CREATE TRIGGER {table}_fts_ad AFTER DELETE ON {table} BEGIN
                        INSERT INTO {ft}({ft}, rowid, {col}) VALUES ('delete', old.id, old.{col});
                    END;
                    CREATE TRIGGER {table}_fts_au AFTER UPDATE OF {col} ON {table} BEGIN
                        INSERT INTO {ft}({ft}, rowid, {col}) VALUES ('delete', old.id, old.{col});
                        INSERT INTO {ft}(rowid, {col}) VALUES (new.id, new.{col});
                    END;
                    INSERT INTO {ft}({ft}) VALUES ('rebuild');
                """)
                log.info("поиск по памяти: индекс %s построен", ft)
            return True
        except Exception as e:
            log.warning("FTS5 недоступен (%s) — поиск по памяти через LIKE", e)
            return False

    # ---------- режим эмбеддингов ----------
    def _embeddings_enabled(self) -> bool:
        return is_agi_enabled(self.store, "agi.embeddings")

    def _api_embed_info(self) -> tuple[str, str, bool] | None:
        """Вернуть (raw_model_id, resolved_model_id, is_e5) если API-эмбеддер настроен и включён."""
        if not self._embeddings_enabled():
            return None
        llm = self.llm
        if llm is None or not callable(getattr(llm, "embed", None)) or not callable(getattr(llm, "chain", None)):
            return None
        try:
            chain = llm.chain("embed") or []
        except Exception:
            return None
        if not chain:
            return None
        no_embed = getattr(llm, "no_embed", set()) or set()
        for entry in chain:
            if not isinstance(entry, (tuple, list)) or len(entry) < 2:
                continue
            model, prov = entry[0], entry[1]
            prov_name = getattr(prov, "name", str(prov)) or "main"
            if (prov_name, model) in no_embed:
                continue
            raw_id = f"{model}@{prov_name}" if prov_name != "main" else str(model)
            resolved = self._resolved_api_models.get(raw_id, raw_id)
            return raw_id, resolved, _is_e5_model(model)
        return None

    async def embed_query(self, text: str) -> tuple[str, array] | None:
        """Получить (model_id, L2-вектор) для запроса: API llm.embed() или local:ngram256 (None если выключено)."""
        q = (text or "").strip()
        if not q or not self._embeddings_enabled():
            return None
        api = self._api_embed_info()
        if api is not None:
            raw_id, target_model, is_e5 = api
            ckey = ("api", target_model, q)
            cached = self._q_cache.get(ckey)
            if cached is not None:
                self._q_cache.move_to_end(ckey)
                return cached
            inp = f"query: {q}" if is_e5 and not q.lower().startswith("query: ") else q
            try:
                res = await self.llm.embed([inp])
            except Exception as e:
                log.warning("embed_query: ошибка API (%s) — фоллбек на %s", str(e)[:160], LOCAL_EMBED_MODEL)
                res = None
            if (isinstance(res, (tuple, list)) and len(res) == 2
                    and isinstance(res[0], str) and res[0]
                    and isinstance(res[1], list) and len(res[1]) >= 1 and res[1][0]):
                actual_model, vecs = res[0], res[1]
                try:
                    raw = [float(x) for x in vecs[0]]
                    if all(math.isfinite(x) for x in raw):
                        arr = l2_normalize(raw)
                        if sum(map(operator.mul, arr, arr)) > 1e-12:
                            self._resolved_api_models[raw_id] = actual_model
                            out = (actual_model, arr)
                            _lru_put(self._q_cache, ("api", actual_model, q), out, QUERY_CACHE_MAX)
                            return out
                except (TypeError, ValueError):
                    pass
        # локальный pure-Python фоллбек
        ckey = ("local", LOCAL_EMBED_MODEL, q)
        cached = self._q_cache.get(ckey)
        if cached is not None:
            self._q_cache.move_to_end(ckey)
            return cached
        arr = local_embed(q)
        out = (LOCAL_EMBED_MODEL, arr)
        _lru_put(self._q_cache, ckey, out, QUERY_CACHE_MAX)
        return out

    # ---------- модуляция и вспомогательные функции ----------
    def _importance_mult(self, table: str, row: dict) -> float:
        if table == "facts":
            imp = max(1.0, min(5.0, float(row.get("importance") or 2)))
            return 0.85 + 0.08 * imp          # [0.93 .. 1.25]
        if table == "events":
            sig = max(1.0, min(5.0, float(row.get("significance") or 1)))
            return 0.88 + 0.07 * sig          # [0.95 .. 1.23]
        if table == "beliefs":
            conf = max(0.0, min(1.0, float(row.get("confidence") if row.get("confidence") is not None else 0.6)))
            return 0.75 + 0.50 * conf         # [0.75 .. 1.25]
        if table == "thoughts":
            sal = max(0.0, min(1.0, float(row.get("salience") if row.get("salience") is not None else 0.5)))
            return 0.80 + 0.40 * sal          # [0.80 .. 1.20]
        return 1.0                            # messages / diary

    def _recency_mult(self, row: dict, now: float) -> float:
        ts = row.get("updated") or row.get("ts") or row.get("created") or 0
        try:
            ts_f = float(ts)
        except (TypeError, ValueError):
            return 1.0
        if ts_f <= 0:
            return 1.0
        age_days = max(0.0, (now - ts_f) / 86400.0)
        return 0.90 + 0.15 / (1.0 + age_days / 30.0)   # (0.90 .. 1.05]

    def _get_cached_vec(self, table: str, row_id: int, model: str, h: str, blob, text: str, allow_local: bool) -> array | None:
        ckey = (table, row_id, model, h)
        cached = self._vec_cache.get(ckey)
        if cached is not None:
            self._vec_cache.move_to_end(ckey)
            return cached
        arr = None
        if blob is not None:
            raw = unpack_vec(blob)
            if raw:
                arr = l2_normalize(raw)
        if arr is None and allow_local:
            arr = local_embed(text)
        if arr is not None:
            _lru_put(self._vec_cache, ckey, arr, VEC_CACHE_MAX)
        return arr

    # ---------- гибридный поиск (синхронный) ----------
    def search(self, table: str, text: str, where: str = "", args=(), limit: int = 12,
               q_vec: tuple[str, array] | None = None, instance_id: int | None = None) -> list[dict]:
        """Гибридный поиск (FTS5/LIKE + векторы с RRF и порогом min_sim). where — условие на t.*."""
        if table not in TABLES:
            raise KeyError(f"unknown recall table: {table!r}")
        q_text = (text or "").strip()
        if not q_text or limit <= 0 or not self._has_table(table):
            return []

        col = TABLES[table]
        cond_parts: list[str] = []
        cond_args: list = []
        join_sql = ""
        if where:
            cond_parts.append(f"({where})")
            cond_args.extend(args or ())
        if instance_id is not None:
            if table == "messages":
                join_sql = " JOIN convs c ON c.id = t.conv_id"
                cond_parts.append("c.instance_id=?")
            else:
                cond_parts.append("t.instance_id=?")
            cond_args.append(instance_id)
        cond = (" AND " + " AND ".join(cond_parts)) if cond_parts else ""

        cand_limit = max(limit * 3, 24)
        rows_by_id: dict[int, dict] = {}
        fts_ranks: dict[int, int] = {}
        fts_scores: dict[int, float] = {}

        # 1. Лексическая ветка (FTS5 или LIKE-фоллбек)
        terms = query_terms(q_text)
        if terms:
            fts_hits: list[dict] = []
            used_fts = False
            if self._has_fts(table):
                q = " OR ".join(f'"{t}"*' for t in terms)
                try:
                    fts_hits = self.store.all(
                        f"SELECT t.*, bm25({table}_fts) AS _bm25 "
                        f"FROM {table}_fts JOIN {table} t ON t.id={table}_fts.rowid{join_sql} "
                        f"WHERE {table}_fts MATCH ?{cond} ORDER BY _bm25 ASC LIMIT ?",
                        q, *cond_args, cand_limit,
                    )
                    used_fts = True
                except Exception as e:
                    log.warning("поиск %s: %s", table, e)
            if not used_fts:
                raw_rows = self.store.all(
                    f"SELECT t.* FROM {table} t{join_sql} WHERE 1=1{cond} ORDER BY t.id DESC LIMIT 3000",
                    *cond_args,
                )
                scored_like = []
                for r in raw_rows:
                    low = (r.get(col) or "").lower().replace("ё", "е")
                    hits = sum(1 for x in terms if x in low)
                    if hits:
                        r["_bm25"] = -float(hits)
                        scored_like.append(r)
                scored_like.sort(key=lambda r: (r["_bm25"], -r["id"]))
                fts_hits = scored_like[:cand_limit]

            for idx, r in enumerate(fts_hits, 1):
                bm = float(r.pop("_bm25", 0.0) or 0.0)
                rid = r["id"]
                rows_by_id[rid] = r
                fts_ranks[rid] = idx
                # bm25 в SQLite отрицательный (чем меньше, тем релевантнее); переводим в > 0
                fts_scores[rid] = round(max(0.0, -bm) if bm <= 0 else 1.0 / (1.0 + bm), 4)

        # 2. Векторная ветка
        q_model: str | None = None
        q_arr: array | None = None
        if q_vec is not None:
            q_model = str(q_vec[0])
            q_arr = l2_normalize(q_vec[1])
        elif self._embeddings_enabled():
            q_model = LOCAL_EMBED_MODEL
            ckey = ("local", LOCAL_EMBED_MODEL, q_text)
            cached_q = self._q_cache.get(ckey)
            if cached_q is not None:
                self._q_cache.move_to_end(ckey)
                q_arr = cached_q[1]
            else:
                q_arr = local_embed(q_text)
                _lru_put(self._q_cache, ckey, (LOCAL_EMBED_MODEL, q_arr), QUERY_CACHE_MAX)

        vec_ranks: dict[int, int] = {}
        vec_scores: dict[int, float] = {}
        if q_model and q_arr and sum(map(operator.mul, q_arr, q_arr)) > 1e-12:
            is_local = q_model == LOCAL_EMBED_MODEL
            min_sim = MIN_SIM_LOCAL if is_local else MIN_SIM_API
            scan_limit = MESSAGES_VEC_LIMIT if table == "messages" else OTHER_VEC_LIMIT
            has_emb_table = self._has_table("embeddings")

            cand_rows: list[dict] = []
            if is_local:
                if has_emb_table:
                    cand_rows = self.store.all(
                        f"SELECT t.*, e.vec AS _evec, e.text_hash AS _ehash "
                        f"FROM {table} t{join_sql} "
                        f"LEFT JOIN embeddings e ON e.src_table=? AND e.src_id=t.id AND e.model=? "
                        f"WHERE 1=1{cond} ORDER BY t.id DESC LIMIT ?",
                        table, q_model, *cond_args, scan_limit,
                    )
                else:
                    cand_rows = self.store.all(
                        f"SELECT t.* FROM {table} t{join_sql} WHERE 1=1{cond} ORDER BY t.id DESC LIMIT ?",
                        *cond_args, scan_limit,
                    )
            elif has_emb_table:
                cand_rows = self.store.all(
                    f"SELECT t.*, e.vec AS _evec, e.text_hash AS _ehash "
                    f"FROM {table} t{join_sql} "
                    f"JOIN embeddings e ON e.src_table=? AND e.src_id=t.id AND e.model=? "
                    f"WHERE 1=1{cond} ORDER BY t.id DESC LIMIT ?",
                    table, q_model, *cond_args, scan_limit,
                )

            q_dim = len(q_arr)
            scored_vec: list[tuple[float, int, dict]] = []
            for r in cand_rows:
                eblob = r.pop("_evec", None)
                ehash = r.pop("_ehash", None)
                txt = r.get(col) or ""
                if not txt.strip():
                    continue
                h = text_hash(txt)
                valid_blob = eblob if (eblob is not None and ehash == h) else None
                if not is_local and valid_blob is None:
                    continue
                v = self._get_cached_vec(table, r["id"], q_model, h, valid_blob, txt, allow_local=is_local)
                if v is None or len(v) != q_dim:
                    continue
                sim = _dot_unit(q_arr, v)
                if sim > 0.0:
                    vec_scores[r["id"]] = round(sim, 4)
                    if sim >= min_sim:
                        scored_vec.append((sim, r["id"], r))

            scored_vec.sort(key=lambda item: (-item[0], -item[1]))
            for idx, (_, rid, r) in enumerate(scored_vec[:cand_limit], 1):
                vec_ranks[rid] = idx
                rows_by_id.setdefault(rid, r)

        # 3. Объединение через RRF + модуляция важностью и свежестью
        if not rows_by_id:
            return []
        now = self._now()
        w_vec_base = W_VEC_LOCAL if (q_model == LOCAL_EMBED_MODEL or q_model is None) else W_VEC_API
        fused: list[tuple[float, int, dict]] = []
        for rid, row in rows_by_id.items():
            rf = fts_ranks.get(rid)
            rv = vec_ranks.get(rid)
            if rf is None and rv is None:
                continue
            sim = vec_scores.get(rid, 0.0)
            term_fts = (1.0 / (RRF_K + rf)) if rf is not None else 0.0
            if rv is not None:
                w_eff = w_vec_base * (0.5 + 0.7 * max(0.0, sim))
                term_vec = w_eff / (RRF_K + rv)
            else:
                term_vec = 0.0
            score = (term_fts + term_vec) * self._importance_mult(table, row) * self._recency_mult(row, now)
            out_row = dict(row)
            out_row["score"] = round(score, 6)
            out_row["fts_score"] = fts_scores.get(rid, 0.0)
            out_row["vec_score"] = sim
            out_row["via"] = "fts+vec" if (rf is not None and rv is not None) else ("fts" if rf is not None else "vec")
            out_row["rank"] = -score
            fused.append((score, rid, out_row))

        fused.sort(key=lambda item: (-item[0], -item[1]))
        return [item[2] for item in fused[:limit]]

    # ---------- фоновая индексация и диагностика ----------
    def _eligible_sql(self, table: str) -> tuple[str, str, int]:
        """(FROM+WHERE часть с одним плейсхолдером iid, колонка текста, лимит сканирования)."""
        col = TABLES[table]
        if table == "facts":
            return (
                "FROM facts t WHERE t.instance_id=? AND t.replaced_by IS NULL AND TRIM(COALESCE(t.text, ''))!=''",
                col, 5000,
            )
        if table == "beliefs":
            return (
                "FROM beliefs t WHERE t.instance_id=? AND t.status='active' AND t.replaced_by IS NULL "
                "AND TRIM(COALESCE(t.rule, ''))!=''",
                col, 5000,
            )
        if table == "messages":
            return (
                "FROM messages t JOIN convs c ON c.id=t.conv_id "
                "WHERE c.instance_id=? AND TRIM(COALESCE(t.content, ''))!=''",
                col, MESSAGES_VEC_LIMIT,
            )
        return (
            f"FROM {table} t WHERE t.instance_id=? AND TRIM(COALESCE(t.{col}, ''))!=''",
            col, 5000,
        )

    def _prune_orphans(self, iid: int) -> int:
        if not self._has_table("embeddings"):
            return 0
        db = self.store.db
        removed = 0
        for table in TABLES:
            if not self._has_table(table):
                continue
            if table == "messages":
                cur = db.execute(
                    "DELETE FROM embeddings WHERE instance_id=? AND src_table='messages' "
                    "AND NOT EXISTS (SELECT 1 FROM messages m JOIN convs c ON c.id=m.conv_id "
                    "WHERE m.id=embeddings.src_id AND c.instance_id=embeddings.instance_id)",
                    (iid,),
                )
            elif table == "facts":
                cur = db.execute(
                    "DELETE FROM embeddings WHERE instance_id=? AND src_table='facts' "
                    "AND NOT EXISTS (SELECT 1 FROM facts t WHERE t.id=embeddings.src_id "
                    "AND t.instance_id=embeddings.instance_id AND t.replaced_by IS NULL)",
                    (iid,),
                )
            elif table == "beliefs":
                cur = db.execute(
                    "DELETE FROM embeddings WHERE instance_id=? AND src_table='beliefs' "
                    "AND NOT EXISTS (SELECT 1 FROM beliefs t WHERE t.id=embeddings.src_id "
                    "AND t.instance_id=embeddings.instance_id AND t.status='active' AND t.replaced_by IS NULL)",
                    (iid,),
                )
            else:
                cur = db.execute(
                    f"DELETE FROM embeddings WHERE instance_id=? AND src_table=? "
                    f"AND NOT EXISTS (SELECT 1 FROM {table} t WHERE t.id=embeddings.src_id "
                    f"AND t.instance_id=embeddings.instance_id)",
                    (iid, table),
                )
            removed += max(0, cur.rowcount or 0)
        return removed

    def _collect_pending(self, iid: int, model: str, limit: int) -> list[tuple[str, int, str, str]]:
        pending: list[tuple[str, int, str, str]] = []
        for table in BACKFILL_ORDER:
            if len(pending) >= limit:
                break
            if not self._has_table(table):
                continue
            from_where, col, scan_lim = self._eligible_sql(table)
            # подзапрос с LEFT JOIN embeddings, чтобы сразу видеть отсутствующие и устаревшие text_hash
            if table == "messages":
                rows = self.store.all(
                    "SELECT t.id, t.content AS _txt, e.text_hash AS _ehash "
                    "FROM messages t JOIN convs c ON c.id=t.conv_id "
                    "LEFT JOIN embeddings e ON e.src_table='messages' AND e.src_id=t.id AND e.model=? "
                    "WHERE c.instance_id=? AND TRIM(COALESCE(t.content, ''))!='' "
                    "ORDER BY t.id DESC LIMIT ?",
                    model, iid, scan_lim,
                )
            else:
                where_part = from_where.split(" WHERE ", 1)[1]
                rows = self.store.all(
                    f"SELECT t.id, t.{col} AS _txt, e.text_hash AS _ehash "
                    f"FROM {table} t "
                    f"LEFT JOIN embeddings e ON e.src_table=? AND e.src_id=t.id AND e.model=? "
                    f"WHERE {where_part} ORDER BY t.id DESC LIMIT ?",
                    table, model, iid, scan_lim,
                )
            for r in rows:
                txt = (r["_txt"] or "").strip()
                if not txt:
                    continue
                h = text_hash(txt)
                if r["_ehash"] != h:
                    pending.append((table, r["id"], txt, h))
                    if len(pending) >= limit:
                        break
        return pending

    def _upsert_embeddings(self, iid: int, model: str, items: list[tuple[str, int, str, str]], vecs: list[array]) -> int:
        now = self._now()
        db = self.store.db
        with self.store._lock:
            own_tx = not db.in_transaction
            if own_tx:
                db.execute("BEGIN IMMEDIATE")
            try:
                for (tbl, sid, _, h), arr in zip(items, vecs):
                    blob = pack_vec(arr)
                    db.execute(
                        "INSERT OR REPLACE INTO embeddings(src_table, src_id, instance_id, model, dim, vec, text_hash, ts) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (tbl, sid, iid, model, len(arr), blob, h, now),
                    )
                    _lru_put(self._vec_cache, (tbl, sid, model, h), arr, VEC_CACHE_MAX)
                if own_tx:
                    db.execute("COMMIT")
            except Exception:
                if own_tx and db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        return len(items)

    async def backfill(self, iid: int, limit: int = 25) -> int:
        """Доиндексировать новые/изменённые записи и подчистить осиротевшие строки embeddings."""
        if limit <= 0 or not self._embeddings_enabled() or not self._has_table("embeddings"):
            return 0
        self._prune_orphans(iid)

        api = self._api_embed_info()
        if api is not None:
            raw_id, target_model, is_e5 = api
            pending = self._collect_pending(iid, target_model, limit)
            if not pending:
                return 0
            inp_texts = [
                f"passage: {txt}" if is_e5 and not txt.lower().startswith("passage: ") else txt
                for _, _, txt, _ in pending
            ]
            res = None
            try:
                res = await self.llm.embed(inp_texts)
            except Exception as e:
                log.warning("backfill: ошибка API (%s) — фоллбек на %s", str(e)[:160], LOCAL_EMBED_MODEL)
            if (isinstance(res, (tuple, list)) and len(res) == 2
                    and isinstance(res[0], str) and res[0]
                    and isinstance(res[1], list) and len(res[1]) == len(pending)):
                actual_model, raw_vecs = res[0], res[1]
                norm_vecs: list[array] = []
                valid = True
                for rv in raw_vecs:
                    try:
                        floats = [float(x) for x in rv]
                        if not floats or not all(math.isfinite(x) for x in floats):
                            valid = False
                            break
                        norm_vecs.append(l2_normalize(floats))
                    except (TypeError, ValueError):
                        valid = False
                        break
                if valid:
                    self._resolved_api_models[raw_id] = actual_model
                    return self._upsert_embeddings(iid, actual_model, pending, norm_vecs)
            # API вернул None / ошибку → graceful fallback на local:ngram256
            log.info("backfill: API недоступен, индексирую через %s", LOCAL_EMBED_MODEL)

        pending_local = self._collect_pending(iid, LOCAL_EMBED_MODEL, limit)
        if not pending_local:
            return 0
        local_vecs = [local_embed(txt) for _, _, txt, _ in pending_local]
        return self._upsert_embeddings(iid, LOCAL_EMBED_MODEL, pending_local, local_vecs)

    def diagnostics(self, iid: int) -> dict:
        """Сводка состояния гибридного поиска для Пульта и /recall."""
        emb_on = self._embeddings_enabled()
        api = self._api_embed_info() if emb_on else None
        if not emb_on:
            mode, embed_model = "fts_only", ""
        elif api is not None:
            mode, embed_model = "hybrid_api", api[1]
        else:
            mode, embed_model = "hybrid_local", LOCAL_EMBED_MODEL

        has_emb = self._has_table("embeddings")
        by_table: dict[str, dict[str, int]] = {}
        vec_indexed = 0
        vec_total = 0
        for table in TABLES:
            if not self._has_table(table):
                by_table[table] = {"indexed": 0, "total": 0}
                continue
            from_where, _, scan_lim = self._eligible_sql(table)
            if table == "messages":
                total = int(self.store.val(
                    "SELECT COUNT(*) FROM (SELECT t.id FROM messages t JOIN convs c ON c.id=t.conv_id "
                    "WHERE c.instance_id=? AND TRIM(COALESCE(t.content, ''))!='' ORDER BY t.id DESC LIMIT ?)",
                    iid, scan_lim,
                ) or 0)
                indexed = int(self.store.val(
                    "SELECT COUNT(*) FROM (SELECT t.id FROM messages t JOIN convs c ON c.id=t.conv_id "
                    "WHERE c.instance_id=? AND TRIM(COALESCE(t.content, ''))!='' ORDER BY t.id DESC LIMIT ?) s "
                    "JOIN embeddings e ON e.src_table='messages' AND e.src_id=s.id AND e.instance_id=? AND e.model=?",
                    iid, scan_lim, iid, embed_model,
                ) or 0) if (has_emb and embed_model) else 0
            else:
                where_part = from_where.split(" WHERE ", 1)[1]
                total = int(self.store.val(f"SELECT COUNT(*) FROM {table} t WHERE {where_part}", iid) or 0)
                indexed = int(self.store.val(
                    f"SELECT COUNT(*) FROM {table} t "
                    f"JOIN embeddings e ON e.src_table=? AND e.src_id=t.id AND e.instance_id=? AND e.model=? "
                    f"WHERE {where_part}",
                    table, iid, embed_model, iid,
                ) or 0) if (has_emb and embed_model) else 0
            by_table[table] = {"indexed": indexed, "total": total}
            vec_indexed += indexed
            vec_total += total

        return {
            "mode": mode,
            "embed_model": embed_model,
            "vec_indexed": vec_indexed,
            "vec_total": vec_total,
            "by_table": by_table,
            "fts_enabled": bool(self.fts),
        }

    # ---------- специализированные запросы ----------
    def facts(self, iid: int, about, query: str, limit: int = 30, kinds=None, core_min: int = 4, q_vec=None) -> list[dict]:
        """Важные (всегда) + относящиеся к теме + свежие. about=None — без отбора по человеку."""
        base = "instance_id=? AND replaced_by IS NULL"
        args: list = [iid]
        if about is not None:
            base += " AND about=?"
            args.append(about)
        if kinds:
            base += f" AND kind IN ({','.join('?' * len(kinds))})"
            args += list(kinds)
        core = self.store.all(
            f"SELECT * FROM facts WHERE {base} AND importance>=? ORDER BY importance DESC, id DESC LIMIT ?",
            *args, core_min, limit // 2,
        )
        where_t = (
            base.replace("instance_id", "t.instance_id")
                .replace("replaced_by", "t.replaced_by")
                .replace("about=", "t.about=")
                .replace("kind IN", "t.kind IN")
        )
        rel = self.search("facts", query, where_t, args, limit=limit // 2, q_vec=q_vec)
        fresh = self.store.all(f"SELECT * FROM facts WHERE {base} ORDER BY id DESC LIMIT 8", *args)
        out, seen = [], set()
        for f in core + rel + fresh:
            if f["id"] not in seen and len(out) < limit:
                seen.add(f["id"])
                out.append(f)
        return out

    def old_messages(self, cid: int, query: str, before_ts: float, limit: int = 3, q_vec=None) -> list[dict]:
        """Старые реплики разговора (раньше того, что она и так видит), подходящие к теме."""
        rows = self.search("messages", query, "t.conv_id=? AND t.ts<?", (cid, before_ts), limit=limit * 2, q_vec=q_vec)
        return [r for r in rows if len(r["content"] or "") > 12][:limit]

    def old_events(self, iid: int, query: str, before_ts: float, limit: int = 3, q_vec=None) -> list[dict]:
        return self.search("events", query, "t.instance_id=? AND t.ts<?", (iid, before_ts), limit=limit, q_vec=q_vec)

    def beliefs(self, iid: int, query: str, domain: str | None = None, limit: int = 8, q_vec=None) -> list[dict]:
        """Гибридный поиск по активным процедурным убеждениям (beliefs.rule)."""
        if not self._has_table("beliefs"):
            return []
        where = "t.instance_id=? AND t.status='active' AND t.replaced_by IS NULL"
        args: list = [iid]
        if domain:
            if isinstance(domain, (list, tuple, set)):
                doms = [str(d) for d in domain if d]
                if doms:
                    where += f" AND t.domain IN ({','.join('?' * len(doms))})"
                    args.extend(doms)
            else:
                where += " AND t.domain=?"
                args.append(str(domain))
        return self.search("beliefs", query, where, args, limit=limit, q_vec=q_vec)

    def _search_thoughts(self, iid: int, query: str, limit: int = 8) -> list[dict]:
        q_text = (query or "").strip()
        if not q_text or limit <= 0 or not self._has_table("thoughts"):
            return []
        rows = self.store.all("SELECT * FROM thoughts WHERE instance_id=? ORDER BY id DESC LIMIT 300", iid)
        if not rows:
            return []
        terms = query_terms(q_text)
        fts_scored: list[tuple[int, int, dict]] = []
        if terms:
            for r in rows:
                low = (r.get("text") or "").lower().replace("ё", "е")
                hits = sum(1 for x in terms if x in low)
                if hits:
                    fts_scored.append((hits, r["id"], r))
            fts_scored.sort(key=lambda x: (-x[0], -x[1]))

        rows_by_id: dict[int, dict] = {}
        fts_ranks: dict[int, int] = {}
        fts_scores: dict[int, float] = {}
        for idx, (hits, rid, r) in enumerate(fts_scored[:max(limit * 3, 24)], 1):
            rows_by_id[rid] = r
            fts_ranks[rid] = idx
            fts_scores[rid] = float(hits)

        vec_ranks: dict[int, int] = {}
        vec_scores: dict[int, float] = {}
        if self._embeddings_enabled():
            q_arr = local_embed(q_text)
            if sum(map(operator.mul, q_arr, q_arr)) > 1e-12:
                scored_vec: list[tuple[float, int, dict]] = []
                for r in rows:
                    txt = (r.get("text") or "").strip()
                    if not txt:
                        continue
                    h = text_hash(txt)
                    v = self._get_cached_vec("thoughts", r["id"], LOCAL_EMBED_MODEL, h, None, txt, allow_local=True)
                    if v is None:
                        continue
                    sim = _dot_unit(q_arr, v)
                    if sim > 0.0:
                        vec_scores[r["id"]] = round(sim, 4)
                        if sim >= MIN_SIM_LOCAL:
                            scored_vec.append((sim, r["id"], r))
                scored_vec.sort(key=lambda x: (-x[0], -x[1]))
                for idx, (_, rid, r) in enumerate(scored_vec[:max(limit * 3, 24)], 1):
                    vec_ranks[rid] = idx
                    rows_by_id.setdefault(rid, r)

        if not rows_by_id:
            return []
        now = self._now()
        fused: list[tuple[float, int, dict]] = []
        for rid, row in rows_by_id.items():
            rf = fts_ranks.get(rid)
            rv = vec_ranks.get(rid)
            if rf is None and rv is None:
                continue
            sim = vec_scores.get(rid, 0.0)
            term_fts = (1.0 / (RRF_K + rf)) if rf is not None else 0.0
            term_vec = (W_VEC_LOCAL * (0.5 + 0.7 * max(0.0, sim)) / (RRF_K + rv)) if rv is not None else 0.0
            score = (term_fts + term_vec) * self._importance_mult("thoughts", row) * self._recency_mult(row, now)
            out_row = dict(row)
            out_row["score"] = round(score, 6)
            out_row["fts_score"] = fts_scores.get(rid, 0.0)
            out_row["vec_score"] = sim
            out_row["via"] = "fts+vec" if (rf is not None and rv is not None) else ("fts" if rf is not None else "vec")
            out_row["rank"] = -score
            fused.append((score, rid, out_row))
        fused.sort(key=lambda x: (-x[0], -x[1]))
        return [x[2] for x in fused[:limit]]

    def search_explained(self, iid: int, query: str, limit: int = 8, q_vec=None) -> dict:
        """Развёрнутый гибридный поиск по всем слоям памяти с диагностикой и оценками."""
        q_text = (query or "").strip()
        diag = self.diagnostics(iid)
        if not q_text:
            return {
                "facts": [], "messages": [], "events": [], "diary": [],
                "beliefs": [], "thoughts": [], "diagnostics": diag,
            }
        eff_q_vec = q_vec
        if eff_q_vec is None and self._embeddings_enabled():
            eff_q_vec = (LOCAL_EMBED_MODEL, local_embed(q_text))
        return {
            "facts": self.search("facts", q_text, "t.instance_id=? AND t.replaced_by IS NULL", (iid,),
                                 limit=limit, q_vec=eff_q_vec),
            "messages": self.search("messages", q_text, "", (), limit=limit, q_vec=eff_q_vec, instance_id=iid),
            "events": self.search("events", q_text, "t.instance_id=?", (iid,), limit=limit, q_vec=eff_q_vec),
            "diary": self.search("diary", q_text, "t.instance_id=?", (iid,), limit=limit, q_vec=eff_q_vec),
            "beliefs": self.beliefs(iid, q_text, limit=limit, q_vec=eff_q_vec),
            "thoughts": self._search_thoughts(iid, q_text, limit=limit),
            "diagnostics": diag,
        }
