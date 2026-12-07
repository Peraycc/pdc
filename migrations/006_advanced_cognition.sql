-- Слой расширенных когнитивных возможностей Пур (Wave 1):
-- аффективная память и соматические маркеры, автобиографические главы и динамические интересы,
-- эпистемическая бдительность, автономные творческие мини-проекты,
-- групповой социальный граф и журнал самодиагностики / масштабирования бюджета.
-- Все внешние ключи оформлены с явными ON DELETE CASCADE / ON DELETE SET NULL под PRAGMA foreign_keys=ON.

CREATE TABLE affective_tags (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    target_type TEXT NOT NULL,
    target_key TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    valence REAL NOT NULL DEFAULT 0.0,
    arousal REAL NOT NULL DEFAULT 0.2,
    strength REAL NOT NULL DEFAULT 0.5,
    hits INTEGER NOT NULL DEFAULT 1,
    note TEXT NOT NULL DEFAULT '',
    updated REAL NOT NULL DEFAULT 0,
    UNIQUE(instance_id, target_type, target_key)
);
CREATE INDEX idx_affect_inst ON affective_tags(instance_id, strength DESC);

CREATE TABLE life_chapters (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    period_start REAL,
    period_end REAL,
    themes TEXT NOT NULL DEFAULT '[]',
    growth_notes TEXT NOT NULL DEFAULT '',
    mood_avg REAL NOT NULL DEFAULT 0.0,
    created REAL NOT NULL DEFAULT 0
);
CREATE INDEX idx_chapters_inst ON life_chapters(instance_id, period_end DESC);

CREATE TABLE interests (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    topic TEXT NOT NULL,
    norm_topic TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 0.5,
    origin TEXT NOT NULL DEFAULT 'chat',
    last_engaged REAL NOT NULL DEFAULT 0,
    created REAL NOT NULL DEFAULT 0,
    UNIQUE(instance_id, norm_topic)
);
CREATE INDEX idx_interests_inst ON interests(instance_id, weight DESC);

CREATE TABLE epistemic_claims (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    claim TEXT NOT NULL,
    norm_claim TEXT NOT NULL,
    source_kind TEXT NOT NULL DEFAULT 'user_claim',
    reliability REAL NOT NULL DEFAULT 0.5,
    status TEXT NOT NULL DEFAULT 'unverified',
    conflict_with TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL DEFAULT 0,
    updated REAL NOT NULL DEFAULT 0,
    UNIQUE(instance_id, norm_claim)
);
CREATE INDEX idx_epistemic_inst ON epistemic_claims(instance_id, status, updated DESC);

CREATE TABLE creative_projects (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'note',
    inspiration TEXT NOT NULL DEFAULT '',
    goal_id INTEGER REFERENCES goals(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'active',
    steps TEXT NOT NULL DEFAULT '[]',
    artifact TEXT NOT NULL DEFAULT '',
    shared INTEGER NOT NULL DEFAULT 2,
    created REAL NOT NULL DEFAULT 0,
    updated REAL NOT NULL DEFAULT 0,
    completed REAL
);
CREATE INDEX idx_creative_inst ON creative_projects(instance_id, status, updated DESC);

CREATE TABLE social_edges (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    conv_id INTEGER NOT NULL REFERENCES convs(id) ON DELETE CASCADE,
    user_a INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    user_b INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    relation TEXT NOT NULL DEFAULT 'acquaintance',
    affinity REAL NOT NULL DEFAULT 0.5,
    interactions INTEGER NOT NULL DEFAULT 1,
    notes TEXT NOT NULL DEFAULT '',
    updated REAL NOT NULL DEFAULT 0,
    UNIQUE(instance_id, conv_id, user_a, user_b)
);
CREATE INDEX idx_social_edges_conv ON social_edges(instance_id, conv_id);

CREATE TABLE group_profiles (
    conv_id INTEGER PRIMARY KEY REFERENCES convs(id) ON DELETE CASCADE,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    experts TEXT NOT NULL DEFAULT '{}',
    memes TEXT NOT NULL DEFAULT '[]',
    vibe TEXT NOT NULL DEFAULT '',
    updated REAL NOT NULL DEFAULT 0
);

CREATE TABLE diagnostics_log (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    audit_errors INTEGER NOT NULL DEFAULT 0,
    audit_oddities INTEGER NOT NULL DEFAULT 0,
    llm_calls INTEGER NOT NULL DEFAULT 0,
    llm_fail_rate REAL NOT NULL DEFAULT 0.0,
    avg_mood_v REAL NOT NULL DEFAULT 0.0,
    avg_mood_a REAL NOT NULL DEFAULT 0.3,
    pred_errors INTEGER NOT NULL DEFAULT 0,
    skill_success_rate REAL NOT NULL DEFAULT 0.0,
    budget_scale REAL NOT NULL DEFAULT 1.0,
    problem_models TEXT NOT NULL DEFAULT '[]',
    summary TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL DEFAULT 0,
    UNIQUE(instance_id, day)
);
CREATE INDEX idx_diag_inst ON diagnostics_log(instance_id, ts DESC);
