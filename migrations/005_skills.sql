-- Слой когнитивных навыков и самообучения Пур:
-- граф понятий с интервальным повторением SM-2, библиотека процедурных навыков (playbooks),
-- модель психического состояния собеседника (Theory of Mind) и проверка гипотез.
-- Все внешние ключи оформлены с явными ON DELETE CASCADE / ON DELETE SET NULL под PRAGMA foreign_keys=ON.

CREATE TABLE concepts (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    norm_name TEXT NOT NULL,
    domain TEXT NOT NULL DEFAULT 'general',
    summary TEXT NOT NULL DEFAULT '',
    gaps TEXT NOT NULL DEFAULT '[]',
    mastery REAL NOT NULL DEFAULT 0.2,
    ease REAL NOT NULL DEFAULT 2.5,
    interval_h REAL NOT NULL DEFAULT 24.0,
    reps INTEGER NOT NULL DEFAULT 0,
    lapses INTEGER NOT NULL DEFAULT 0,
    next_review REAL,
    source TEXT NOT NULL DEFAULT 'chat',
    created REAL NOT NULL,
    updated REAL NOT NULL,
    last_studied REAL NOT NULL DEFAULT 0,
    UNIQUE(instance_id, norm_name)
);
CREATE INDEX idx_concepts_inst ON concepts(instance_id, next_review);
CREATE INDEX idx_concepts_mastery ON concepts(instance_id, mastery DESC);

CREATE TABLE concept_links (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    src_id INTEGER NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    dst_id INTEGER NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    relation TEXT NOT NULL DEFAULT 'related',
    note TEXT NOT NULL DEFAULT '',
    strength REAL NOT NULL DEFAULT 0.6,
    created REAL NOT NULL,
    UNIQUE(instance_id, src_id, dst_id, relation)
);
CREATE INDEX idx_concept_links_inst ON concept_links(instance_id, src_id, dst_id);

CREATE TABLE skills (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    domain TEXT NOT NULL DEFAULT 'general',
    name TEXT NOT NULL,
    norm_name TEXT NOT NULL,
    trigger_text TEXT NOT NULL DEFAULT '',
    steps TEXT NOT NULL DEFAULT '[]',
    success_count INTEGER NOT NULL DEFAULT 0,
    fail_count INTEGER NOT NULL DEFAULT 0,
    mastery REAL NOT NULL DEFAULT 0.33,
    version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active',
    parent_skill_id INTEGER REFERENCES skills(id) ON DELETE SET NULL,
    created REAL NOT NULL,
    updated REAL NOT NULL,
    last_used REAL NOT NULL DEFAULT 0,
    UNIQUE(instance_id, domain, norm_name, version)
);
CREATE INDEX idx_skills_inst ON skills(instance_id, status, domain);

CREATE TABLE mental_models (
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    inferred_mood TEXT NOT NULL DEFAULT 'neutral',
    mood_confidence REAL NOT NULL DEFAULT 0.3,
    mood_ts REAL NOT NULL DEFAULT 0,
    comm_style TEXT NOT NULL DEFAULT '{}',
    current_needs TEXT NOT NULL DEFAULT '',
    shared_context TEXT NOT NULL DEFAULT '[]',
    trust_notes TEXT NOT NULL DEFAULT '',
    updated REAL NOT NULL,
    PRIMARY KEY(instance_id, user_id)
);

CREATE TABLE hypotheses (
    id INTEGER PRIMARY KEY,
    instance_id INTEGER NOT NULL REFERENCES instances(id) ON DELETE CASCADE,
    domain TEXT NOT NULL DEFAULT 'general',
    statement TEXT NOT NULL,
    prediction TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.5,
    status TEXT NOT NULL DEFAULT 'open',
    evidence_for INTEGER NOT NULL DEFAULT 0,
    evidence_against INTEGER NOT NULL DEFAULT 0,
    concept_id INTEGER REFERENCES concepts(id) ON DELETE SET NULL,
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE INDEX idx_hyp_inst ON hypotheses(instance_id, status, updated DESC);
