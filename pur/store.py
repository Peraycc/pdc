"""Хранилище: SQLite в режиме WAL, миграции — пронумерованные SQL-скрипты из migrations/."""
import json
import logging
import sqlite3
import threading
from pathlib import Path

log = logging.getLogger("store")
MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"
STATE_TABLES = ("instances", "convs")


class Store:
    def __init__(self, path, migrations=MIGRATIONS):
        path = Path(path)
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=30.0, isolation_level=None)  # автокоммит
        self.db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.migrate(migrations)

    def migrate(self, folder):
        self.db.execute("CREATE TABLE IF NOT EXISTS schema_version(n INTEGER)")
        row = self.db.execute("SELECT MAX(n) FROM schema_version").fetchone()
        current = row[0] or 0
        for f in sorted(Path(folder).glob("[0-9][0-9][0-9]_*.sql")):
            n = int(f.name[:3])
            if n <= current:
                continue
            log.info("миграция %s", f.name)
            self.db.executescript("BEGIN;" + f.read_text(encoding="utf-8")
                                  + f";INSERT INTO schema_version VALUES({n});COMMIT;")

    # --- запросы ---
    def all(self, sql, *args):
        return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql, *args):
        r = self.db.execute(sql, args).fetchone()
        return dict(r) if r else None

    def val(self, sql, *args):
        r = self.db.execute(sql, args).fetchone()
        return r[0] if r else None

    def run(self, sql, *args) -> int:
        return self.db.execute(sql, args).lastrowid

    # --- JSON-состояние в колонке state ---
    def get_state(self, table, row_id) -> dict:
        if table not in STATE_TABLES:
            raise ValueError(f"invalid state table: {table}")
        raw = self.val(f"SELECT state FROM {table} WHERE id=?", row_id)
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            return {}

    def set_state(self, table, row_id, data):
        if table not in STATE_TABLES:
            raise ValueError(f"invalid state table: {table}")
        self.run(f"UPDATE {table} SET state=? WHERE id=?", json.dumps(data, ensure_ascii=False), row_id)

    def patch_state(self, table, row_id, **kw):
        if table not in STATE_TABLES:
            raise ValueError(f"invalid state table: {table}")
        with self._lock:
            own_tx = not self.db.in_transaction
            if own_tx:
                self.db.execute("BEGIN IMMEDIATE")
            try:
                st = self.get_state(table, row_id)
                st.update(kw)
                self.set_state(table, row_id, st)
                if own_tx:
                    self.db.execute("COMMIT")
            except Exception:
                if own_tx and self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise
            return st

    # --- настройки (меняются командами, переживают перезапуск) ---
    def setting(self, key, default=None):
        v = self.val("SELECT value FROM settings WHERE key=?", key)
        return default if v in (None, "") else v

    def set_setting(self, key, value):
        if value in (None, ""):
            self.run("DELETE FROM settings WHERE key=?", key)
        else:
            self.run("INSERT OR REPLACE INTO settings(key, value) VALUES(?,?)", key, str(value))

    def close(self):
        self.db.close()
