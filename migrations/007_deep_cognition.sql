-- Слой глубоких когнитивных возможностей Пур (Wave 1):
-- шина когнитивных событий, многошаговое глубокое исследование, проспективная память и ритмы,
-- самокалибровка стиля с откатом, усвоение документов/кода/URL/PDF,
-- двусторонняя синхронизация Markdown/Obsidian-хранилища и реестр разрешений инструментов.
-- Все внешние ключи оформлены с явными ON DELETE CASCADE / ON DELETE SET NULL под PRAGMA foreign_keys=ON.

CREATE TABLE cognition_events (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '{}',
    handled_by TEXT NOT NULL DEFAULT '[]',
    ts REAL NOT NULL DEFAULT 0
);
CREATE INDEX idx_cog_events_inst ON cognition_events(instance_id, ts DESC);

CREATE TABLE research_sessions (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    topic TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    hops INTEGER NOT NULL DEFAULT 0,
    queries TEXT NOT NULL DEFAULT '[]',
    sources TEXT NOT NULL DEFAULT '[]',
    summary TEXT NOT NULL DEFAULT '',
    gaps_left TEXT NOT NULL DEFAULT '[]',
    concepts_created TEXT NOT NULL DEFAULT '[]',
    created REAL NOT NULL DEFAULT 0,
    updated REAL NOT NULL DEFAULT 0,
    completed REAL
);
CREATE INDEX idx_research_inst ON research_sessions(instance_id, created DESC);

CREATE TABLE prospective_items (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    kind TEXT NOT NULL DEFAULT 'rhythm',
    title TEXT NOT NULL,
    norm_title TEXT NOT NULL,
    schedule TEXT NOT NULL DEFAULT '{}',
    confidence REAL NOT NULL DEFAULT 0.6,
    last_triggered REAL NOT NULL DEFAULT 0,
    next_due REAL,
    status TEXT NOT NULL DEFAULT 'active',
    source TEXT NOT NULL DEFAULT 'auto',
    created REAL NOT NULL DEFAULT 0,
    updated REAL NOT NULL DEFAULT 0,
    UNIQUE(instance_id, kind, norm_title)
);
CREATE INDEX idx_prospective_inst ON prospective_items(instance_id, status, next_due);

CREATE TABLE style_calibration (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    version INTEGER NOT NULL DEFAULT 1,
    params TEXT NOT NULL DEFAULT '{}',
    metrics TEXT NOT NULL DEFAULT '{}',
    changelog TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created REAL NOT NULL DEFAULT 0
);
CREATE INDEX idx_cal_inst ON style_calibration(instance_id, active, id DESC);

CREATE TABLE ingested_docs (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    source_type TEXT NOT NULL,
    source_ref TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    chunks_count INTEGER NOT NULL DEFAULT 0,
    concepts_extracted TEXT NOT NULL DEFAULT '[]',
    ts REAL NOT NULL DEFAULT 0,
    UNIQUE(instance_id, content_hash)
);
CREATE INDEX idx_docs_inst ON ingested_docs(instance_id, ts DESC);

CREATE TABLE vault_sync_state (
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    rel_path TEXT NOT NULL,
    entity_type TEXT NOT NULL DEFAULT '',
    entity_id INTEGER,
    content_hash TEXT NOT NULL DEFAULT '',
    synced_ts REAL NOT NULL DEFAULT 0,
    PRIMARY KEY(instance_id, rel_path)
);

CREATE TABLE tool_permissions (
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    tool_name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    require_confirm INTEGER NOT NULL DEFAULT 0,
    calls_count INTEGER NOT NULL DEFAULT 0,
    last_called REAL NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    config TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY(instance_id, tool_name)
);
