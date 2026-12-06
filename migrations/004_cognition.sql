-- Слой 1 когнитивной архитектуры («Разум Пур»): рабочая память, поток мыслей, цели,
-- процедурные убеждения, ошибки предсказания, эмбеддинги и кэш веб-поиска.
-- Все внешние ключи оформлены с явными ON DELETE CASCADE / ON DELETE SET NULL под PRAGMA foreign_keys=ON.

CREATE TABLE thoughts (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    conv_id INTEGER,
    kind TEXT NOT NULL DEFAULT 'bg',
    trigger TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    salience REAL NOT NULL DEFAULT 0.5,
    confidence REAL,
    uncertainty TEXT NOT NULL DEFAULT '',
    expectation TEXT NOT NULL DEFAULT '',
    shared INTEGER NOT NULL DEFAULT 0,
    data TEXT NOT NULL DEFAULT '{}',
    ts REAL NOT NULL
);
CREATE INDEX idx_thoughts_inst ON thoughts(instance_id, ts);

CREATE TABLE workspace_items (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    slot TEXT NOT NULL,
    key TEXT NOT NULL,
    content TEXT NOT NULL,
    salience REAL NOT NULL DEFAULT 0.5,
    expires_at REAL,
    updated_ts REAL NOT NULL,
    UNIQUE(instance_id, slot, key)
);
CREATE INDEX idx_ws_inst ON workspace_items(instance_id, salience DESC);

CREATE TABLE goals (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    parent_id INTEGER REFERENCES goals(id) ON DELETE SET NULL,
    domain TEXT NOT NULL DEFAULT 'life',
    title TEXT NOT NULL,
    why TEXT NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 2,
    status TEXT NOT NULL DEFAULT 'active',
    progress REAL NOT NULL DEFAULT 0.0,
    bias_act TEXT NOT NULL DEFAULT '',
    bias_project TEXT NOT NULL DEFAULT '',
    steps TEXT NOT NULL DEFAULT '[]',
    shared INTEGER NOT NULL DEFAULT 0,
    notified_progress REAL NOT NULL DEFAULT 0.0,
    due REAL,
    created REAL NOT NULL,
    updated REAL NOT NULL,
    completed REAL
);
CREATE INDEX idx_goals_inst ON goals(instance_id, status, priority DESC);

CREATE TABLE beliefs (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    domain TEXT NOT NULL DEFAULT 'general',
    about_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    rule TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.6,
    evidence INTEGER NOT NULL DEFAULT 1,
    errors INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    replaced_by INTEGER REFERENCES beliefs(id) ON DELETE SET NULL,
    created REAL NOT NULL,
    updated REAL NOT NULL,
    last_used REAL NOT NULL DEFAULT 0
);
CREATE INDEX idx_beliefs_inst ON beliefs(instance_id, status, domain);

CREATE TABLE prediction_errors (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    domain TEXT NOT NULL,
    expected TEXT NOT NULL,
    actual TEXT NOT NULL,
    surprise REAL NOT NULL DEFAULT 0.5,
    lesson_id INTEGER REFERENCES beliefs(id) ON DELETE SET NULL,
    resolved INTEGER NOT NULL DEFAULT 0,
    ts REAL NOT NULL
);
CREATE INDEX idx_pred_err_inst ON prediction_errors(instance_id, ts);

CREATE TABLE embeddings (
    src_table TEXT NOT NULL,
    src_id INTEGER NOT NULL,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    dim INTEGER NOT NULL,
    vec BLOB NOT NULL,
    text_hash TEXT NOT NULL,
    ts REAL NOT NULL,
    PRIMARY KEY (src_table, src_id, model)
);
CREATE INDEX idx_emb_inst ON embeddings(instance_id, src_table, model);

CREATE TABLE search_cache (
    query_hash TEXT PRIMARY KEY,
    query TEXT NOT NULL,
    result TEXT NOT NULL,
    ts REAL NOT NULL
);
