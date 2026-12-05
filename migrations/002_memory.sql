-- M3: память v2 — вид и важность фактов, открытые петли (его дела, о которых она помнит).
-- Полнотекстовый поиск (FTS5) создаётся кодом (pur/recall.py): если SQLite без FTS5 — работает поиск LIKE.

ALTER TABLE facts ADD COLUMN kind TEXT DEFAULT 'fact';     -- fact | like | dislike | person | work | plan | self | shared
ALTER TABLE facts ADD COLUMN importance INTEGER DEFAULT 2; -- 1…5: 4–5 — помнит всегда
ALTER TABLE facts ADD COLUMN used REAL DEFAULT 0;          -- когда последний раз попадал в промпт

CREATE TABLE loops(
    id INTEGER PRIMARY KEY,
    instance_id INTEGER,
    conv_id INTEGER,
    user_id INTEGER,
    text TEXT,              -- его дело: «завтра к врачу»
    ask TEXT,               -- о чём спросить потом: «как прошло у врача»
    due REAL,               -- когда спросить
    status TEXT DEFAULT 'open',   -- open | asked | closed | expired
    created REAL,
    closed REAL,
    note TEXT
);
CREATE INDEX idx_loops ON loops(status, due);
