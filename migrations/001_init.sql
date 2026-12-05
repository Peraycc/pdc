-- TG Core v2: начальная схема. Одна база на персонажа (data/<мир>.db).

-- люди: один человек может писать с нескольких платформ (accounts)
CREATE TABLE users(
    id INTEGER PRIMARY KEY,
    name TEXT,
    is_owner INTEGER DEFAULT 0,
    created REAL
);
CREATE TABLE accounts(
    platform TEXT,            -- telegram | discord
    ext_id TEXT,              -- id на платформе
    user_id INTEGER,
    display TEXT,
    PRIMARY KEY(platform, ext_id)
);
CREATE TABLE link_codes(code TEXT PRIMARY KEY, user_id INTEGER, expires REAL);

-- инстанс = копия её жизни для одного пользователя
CREATE TABLE instances(
    id INTEGER PRIMARY KEY,
    owner_id INTEGER UNIQUE,
    state TEXT DEFAULT '{}',  -- её состояние: настроение, заряд, место, занятие (M2)
    created REAL
);

-- разговор: личка с человеком (общая для всех его платформ) или группа/канал
CREATE TABLE convs(
    id INTEGER PRIMARY KEY,
    instance_id INTEGER,
    kind TEXT,                -- dm | group
    user_id INTEGER,          -- для dm
    title TEXT,
    state TEXT DEFAULT '{}',
    created REAL
);
-- конкретный чат на платформе, привязанный к разговору
CREATE TABLE chats(
    platform TEXT,
    ext_id TEXT,
    conv_id INTEGER,
    kind TEXT,
    title TEXT,
    enabled INTEGER DEFAULT 0,  -- группа/канал: 1 — она тут «живёт» и может вмешаться сама
    PRIMARY KEY(platform, ext_id)
);

CREATE TABLE messages(
    id INTEGER PRIMARY KEY,
    conv_id INTEGER,
    platform TEXT,
    chat_ext TEXT,
    ext_id TEXT,              -- id сообщения на платформе (для reply и реакций)
    role TEXT,                -- user | assistant
    user_id INTEGER,
    author TEXT,
    content TEXT,
    ts REAL
);
CREATE INDEX idx_messages_conv ON messages(conv_id, id);

-- память
CREATE TABLE facts(
    id INTEGER PRIMARY KEY,
    instance_id INTEGER,
    about INTEGER,            -- user_id или NULL (мир)
    text TEXT,
    source TEXT,
    ts REAL,
    replaced_by INTEGER
);
CREATE TABLE people(
    instance_id INTEGER, user_id INTEGER, scope TEXT, text TEXT, ts REAL,
    PRIMARY KEY(instance_id, user_id, scope)
);
CREATE TABLE relations(
    instance_id INTEGER, user_id INTEGER,
    bond REAL, nickname TEXT, data TEXT DEFAULT '{}',
    PRIMARY KEY(instance_id, user_id)
);
CREATE TABLE bond_log(
    id INTEGER PRIMARY KEY, instance_id INTEGER, user_id INTEGER,
    delta REAL, reason TEXT, ts REAL
);
CREATE TABLE diary(
    id INTEGER PRIMARY KEY, instance_id INTEGER, conv_id INTEGER,
    kind TEXT, day TEXT, text TEXT, ts REAL
);

-- журнал жизни — единственный источник правды о её жизни
CREATE TABLE events(
    id INTEGER PRIMARY KEY,
    instance_id INTEGER,
    ts REAL,
    kind TEXT,
    place TEXT,
    text TEXT,
    data TEXT DEFAULT '{}',
    significance INTEGER DEFAULT 1,
    source TEXT,              -- sim | chat | game | news | import
    told INTEGER DEFAULT 0
);
CREATE INDEX idx_events_inst ON events(instance_id, ts);

-- обещания, «отвечу позже», петли
CREATE TABLE tasks(
    id INTEGER PRIMARY KEY,
    instance_id INTEGER,
    conv_id INTEGER,
    due REAL,
    kind TEXT,                -- promise | later | loop
    text TEXT,
    data TEXT DEFAULT '{}',
    status TEXT DEFAULT 'open',
    created REAL
);
CREATE INDEX idx_tasks_due ON tasks(status, due);

-- служебное
CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE llm_calls(
    id INTEGER PRIMARY KEY, ts REAL, role TEXT, model TEXT, provider TEXT,
    ok INTEGER, latency REAL, ptok INTEGER, ctok INTEGER, err TEXT
);
CREATE TABLE legacy(key TEXT PRIMARY KEY, data TEXT);
