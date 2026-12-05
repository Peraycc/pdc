"""Поиск по памяти: факты, старая переписка, журнал жизни.

SQLite FTS5 (без внешних сервисов): слова запроса обрезаются до основы и ищутся по префиксу —
«играешь» найдёт «играть», «игры». Ранжирование — bm25 плюс важность и свежесть.
Если SQLite собран без FTS5 — запасной поиск LIKE (хуже, но работает).
"""
import logging
import re

log = logging.getLogger("recall")
WORD = re.compile(r"[a-zа-яё0-9]+", re.I)
STOP = set("""а без бы был была были было быть в вам вас ваш вот все всё всего вы где да даже для до его ее её если есть
еще ещё же за здесь и из или им их к как ко когда кто ли либо мне меня мы на над не нет ни но ну о об однако он она они
оно от по под при про с со так также такой там те тебе тебя то того тоже той только том ты у уже хотя чего чей чем что
чтобы чье чьё эта эти это этот я ага ок окей щас сейчас просто очень вообще кстати типа короче ладно давай
какой какая какое какие каких который которая которое которые свой своя свое свои мой моя мое мои твой твоя твое твои
наш наша наше наши этого этой этом тот там тут сам сама сами себя себе нас вас них ними будет будут может можно надо
нужно хочу хочешь знаю знаешь думаю помнишь""".split())
TABLES = {"facts": "text", "messages": "content", "events": "text"}


try:  # русский стеммер Snowball (pip snowballstemmer); без него — грубое обрезание окончаний
    import snowballstemmer
    _RU = snowballstemmer.stemmer("russian")
except ImportError:
    _RU = None


def stem(w):
    """Основа для поиска по префиксу. Русские слова — Snowball («ужей» → «уж»), латиница — без окончания."""
    if _RU and re.search("[а-я]", w):
        s = _RU.stemWord(w)
        return s if len(s) >= 2 else w
    n = len(w)
    return w if n <= 3 else w[:max(3, n - 1 if n <= 4 else n - 2 if n <= 6 else n - 3)]


def query_terms(text, limit=12):
    """Слова → основы для поиска по префиксу: без коротких и служебных слов."""
    out = []
    for w in WORD.findall((text or "").lower().replace("ё", "е")):
        if len(w) < 3 or w in STOP or w.isdigit():
            continue
        st = stem(w)
        if st not in out:
            out.append(st)
    return out[:limit]


class Recall:
    def __init__(self, store):
        self.store = store
        self.fts = self.ensure_fts()

    def ensure_fts(self):
        db = self.store.db
        try:
            for table, col in TABLES.items():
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

    def search(self, table, text, where="", args=(), limit=10):
        """Строки таблицы, подходящие к тексту, лучшие первыми. where — доп. условие на t.*"""
        terms = query_terms(text)
        if not terms:
            return []
        col = TABLES[table]
        cond = f" AND ({where})" if where else ""
        if self.fts:
            q = " OR ".join(f'"{t}"*' for t in terms)
            try:
                return self.store.all(
                    f"SELECT t.*, bm25({table}_fts) AS rank FROM {table}_fts JOIN {table} t ON t.id={table}_fts.rowid "
                    f"WHERE {table}_fts MATCH ?{cond} ORDER BY rank LIMIT ?", q, *args, limit)
            except Exception as e:
                log.warning("поиск %s: %s", table, e)
        # без FTS5: перебор последних строк в Python (lower() в SQLite не понимает кириллицу)
        rows = self.store.all(f"SELECT t.* FROM {table} t WHERE 1=1{cond} ORDER BY t.id DESC LIMIT 3000", *args)
        out = []
        for r in rows:
            low = (r[col] or "").lower().replace("ё", "е")
            hits = sum(1 for x in terms if x in low)
            if hits:
                r["rank"] = -hits
                out.append(r)
        return sorted(out, key=lambda r: r["rank"])[:limit]

    # ---------- для промпта ----------
    def facts(self, iid, about, query, limit=30, kinds=None, core_min=4):
        """Важные (всегда) + относящиеся к теме + свежие. about=None — без отбора по человеку."""
        base = "instance_id=? AND replaced_by IS NULL"
        args = [iid]
        if about is not None:
            base += " AND about=?"
            args.append(about)
        if kinds:
            base += f" AND kind IN ({','.join('?' * len(kinds))})"
            args += list(kinds)
        core = self.store.all(f"SELECT * FROM facts WHERE {base} AND importance>=? ORDER BY importance DESC, id DESC LIMIT ?",
                              *args, core_min, limit // 2)
        rel = self.search("facts", query, base.replace("instance_id", "t.instance_id").replace("replaced_by", "t.replaced_by")
                          .replace("about=", "t.about=").replace("kind IN", "t.kind IN"), args, limit=limit // 2)
        fresh = self.store.all(f"SELECT * FROM facts WHERE {base} ORDER BY id DESC LIMIT 8", *args)
        out, seen = [], set()
        for f in core + rel + fresh:
            if f["id"] not in seen and len(out) < limit:
                seen.add(f["id"])
                out.append(f)
        return out

    def old_messages(self, cid, query, before_ts, limit=3):
        """Старые реплики разговора (раньше того, что она и так видит), подходящие к теме."""
        rows = self.search("messages", query, "t.conv_id=? AND t.ts<?", (cid, before_ts), limit=limit * 2)
        return [r for r in rows if len(r["content"] or "") > 12][:limit]

    def old_events(self, iid, query, before_ts, limit=3):
        return self.search("events", query, "t.instance_id=? AND t.ts<?", (iid, before_ts), limit=limit)
