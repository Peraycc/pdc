"""LearningEngine: активное самообучение Пур, SM-2 интервальное повторение и граф понятий.

Реализует:
- честную математику SM-2 (`sm2_update`) + плавное эббингаузовское затухание (`effective_mastery`)
  при просрочке повторения сверх `interval_h`: `exp(-overdue / (2.5 * interval_h))`, кламп `[0.05, 0.99]`;
- усвоение понятий (`learn_concept`) и фиксацию исправлений от собеседника (`record_correction`)
  с ускоренной перепроверкой и обновлением понимания;
- направленный семантический/причинно-следственный/аналогийный граф (`concept_links`) без петель;
- автономные учебные сессии (`study_step`) через `smart`-LLM с активным припоминанием,
  закрытием пробелов (с опциональным `mind.search.find` в рамках `agi.max_search_day`),
  связыванием понятий, регистрацией гипотез и записью в рабочую память и `thoughts(kind='study')`.
"""
from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Sequence
from typing import Any

from .. import prompts
from ..memory import is_refusal
from ..repeats import content as content_stems, norm as norm_text, words as text_words
from ..textutil import parse_json
from .contracts import get_mind_config, is_agi_enabled

log = logging.getLogger("cognition.learning")

MASTERY_MIN = 0.05
MASTERY_MAX = 0.99
EASE_MIN = 1.3
EASE_MAX = 3.0
INTERVAL_MIN_H = 2.0
INTERVAL_MAX_H = 4320.0  # 180 дней
MAX_GAPS = 8
SEARCH_STATE_KEY = "cognition_search"
DOMAIN_RE = re.compile(r"[^a-z0-9_-]")
VALID_RELATIONS = frozenset({"requires", "analogous", "causes", "contradicts", "part_of", "related"})

_FALLBACK_STUDY_SYS = (
    "[STUDY_STEP] Ты модуль активного самообучения, интервального повторения (SM-2) и графа понятий "
    "цифрового персонажа. Возвращай строго валидный JSON-объект по схеме, без комментариев."
)

_FALLBACK_STUDY = """[STUDY_STEP] Сессия самообучения персонажа {name}.
Режим: {mode}
Тема: {topic}
Текущее понимание: {current_summary}
Открытые пробелы: {gaps}
Найденный контекст: {search_context}
Известные понятия: {known_concepts}

Верни строго один JSON-объект:
{{"summary": "...", "closed_gaps": [], "new_gaps": [], "recall_quality": 4, "links": [], "hypothesis": {{"statement": "", "prediction": ""}}, "workspace_note": ""}}"""


def clamp_mastery(val: Any, default: float = 0.2) -> float:
    try:
        if isinstance(val, bool) or val is None:
            raise ValueError("invalid mastery")
        return max(MASTERY_MIN, min(MASTERY_MAX, float(val)))
    except (TypeError, ValueError):
        return default


def _clean_domain(domain: str | None) -> str:
    d = DOMAIN_RE.sub("", str(domain or "general").strip().lower())[:32]
    return d or "general"


def _clean_name(name: str | None) -> str:
    return " ".join(str(name or "").split()).strip()[:120]


def _norm_name(name: str | None) -> str:
    n = norm_text(name or "")
    if n:
        return n[:120]
    return " ".join(str(name or "").strip().lower().split())[:120]


def _fuzzy_key(s: str | None) -> str:
    return re.sub(r"([а-яa-z])\1+", r"\1", _norm_name(s))


def _clean_text(text: str | None, limit: int = 800) -> str:
    return " ".join(str(text or "").split()).strip()[:limit]


def _parse_gaps(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                items = parsed if isinstance(parsed, list) else [s]
            except ValueError:
                items = [s]
        else:
            items = [s]
    elif isinstance(raw, Sequence):
        items = list(raw)
    else:
        return []

    out: list[str] = []
    seen: set[str] = set()
    for it in items:
        g = _clean_text(str(it or ""), 180)
        if not g:
            continue
        ng = _norm_name(g)
        if ng and ng not in seen:
            seen.add(ng)
            out.append(g)
        if len(out) >= MAX_GAPS:
            break
    return out


def _merge_gaps(existing: Sequence[str], added: Sequence[str], closed: Sequence[str] = ()) -> list[str]:
    closed_norms = [_norm_name(c) for c in closed if _norm_name(c)]
    out: list[str] = []
    seen: set[str] = set()

    def _is_closed(g: str) -> bool:
        ng = _norm_name(g)
        if not ng:
            return True
        for cn in closed_norms:
            if ng == cn or (len(cn) >= 6 and (cn in ng or ng in cn)):
                return True
        return False

    for g in existing:
        clean = _clean_text(g, 180)
        ng = _norm_name(clean)
        if clean and ng and ng not in seen and not _is_closed(clean):
            seen.add(ng)
            out.append(clean)
    for g in added:
        clean = _clean_text(g, 180)
        ng = _norm_name(clean)
        if clean and ng and ng not in seen and not _is_closed(clean):
            seen.add(ng)
            out.append(clean)
        if len(out) >= MAX_GAPS:
            break
    return out[:MAX_GAPS]


def sm2_update(
    mastery: float,
    ease: float,
    interval_h: float,
    reps: int,
    lapses: int,
    quality: int,
) -> tuple[float, float, float, int, int]:
    """Чистая функция шага SM-2 (quality в 0..5).

    Возвращает `(mastery, ease, interval_h, reps, lapses)`.
    """
    m = clamp_mastery(mastery)
    try:
        ef = max(EASE_MIN, min(EASE_MAX, float(ease)))
    except (TypeError, ValueError):
        ef = 2.5
    try:
        ih = max(INTERVAL_MIN_H, min(INTERVAL_MAX_H, float(interval_h)))
    except (TypeError, ValueError):
        ih = 24.0
    r = max(0, int(reps or 0))
    lap = max(0, int(lapses or 0))
    q = max(0, min(5, int(quality)))

    # Классическое обновление коэффициента лёгкости SM-2.
    new_ease = max(EASE_MIN, min(EASE_MAX, ef + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))))

    if q < 3:
        new_reps = 0
        new_lapses = lap + 1
        new_interval_h = 6.0 if q == 2 else (4.0 if q == 1 else 2.0)
        drop = 0.08 + (2 - q) * 0.06
        new_mastery = clamp_mastery(m - drop)
    else:
        new_reps = r + 1
        new_lapses = lap
        if new_reps == 1:
            new_interval_h = 24.0
        elif new_reps == 2:
            new_interval_h = 144.0
        else:
            new_interval_h = max(24.0, ih) * new_ease
        if q == 3:
            new_interval_h = max(12.0, new_interval_h * 0.85)
        new_interval_h = max(INTERVAL_MIN_H, min(INTERVAL_MAX_H, new_interval_h))
        gain_rate = 0.14 if q == 3 else (0.24 if q == 4 else 0.34)
        new_mastery = clamp_mastery(m + (1.0 - m) * gain_rate)

    return (
        round(new_mastery, 4),
        round(new_ease, 4),
        round(new_interval_h, 2),
        new_reps,
        new_lapses,
    )


def effective_mastery(row: dict[str, Any], now: float | None = None) -> float:
    """Живой уровень владения понятием с эббингаузовским затуханием при просрочке повторения."""
    base = clamp_mastery(row.get("mastery", 0.2))
    if now is None:
        return round(base, 4)
    t = float(now)
    try:
        interval_h = max(1.0, float(row.get("interval_h") or 24.0))
    except (TypeError, ValueError):
        interval_h = 24.0

    nr = row.get("next_review")
    if nr is not None:
        overdue_h = max(0.0, (t - float(nr)) / 3600.0)
    else:
        anchor = float(row.get("last_studied") or row.get("updated") or row.get("created") or t)
        overdue_h = max(0.0, (t - anchor) / 3600.0 - interval_h)

    if overdue_h <= 0.0:
        return round(base, 4)
    decayed = base * math.exp(-overdue_h / (2.5 * interval_h))
    return round(clamp_mastery(decayed), 4)


def _mastery_label(eff: float) -> str:
    if eff >= 0.72:
        return "уверенно"
    if eff >= 0.40:
        return "базово"
    return "поверхностно"


def _merge_summary(old: str, new: str, replace: bool = False) -> str:
    old_c = _clean_text(old, 800)
    new_c = _clean_text(new, 800)
    if not new_c:
        return old_c
    if replace or not old_c:
        return new_c
    n_old = _norm_name(old_c)
    n_new = _norm_name(new_c)
    if n_new == n_old or (len(n_new) >= 8 and n_new in n_old):
        return old_c
    if len(n_old) >= 8 and n_old in n_new:
        return new_c
    return _clean_text(f"{old_c} {new_c}", 800)


class LearningEngine:
    def __init__(
        self,
        store: Any,
        clock: Any,
        workspace: Any = None,
        reasoning: Any = None,
    ):
        self.store = store
        self.clock = clock
        self.workspace = workspace
        self.reasoning = reasoning

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def _enrich(self, row: dict[str, Any], t: float) -> dict[str, Any]:
        d = dict(row)
        d["gaps"] = _parse_gaps(d.get("gaps"))
        d["effective_mastery"] = effective_mastery(d, t)
        return d

    def _resolve_concept_id(self, iid: int, name_or_id: str | int) -> int | None:
        if isinstance(name_or_id, bool) or name_or_id is None:
            return None
        if isinstance(name_or_id, int):
            rid = self.store.val(
                "SELECT id FROM concepts WHERE id=? AND instance_id=?",
                name_or_id, iid,
            )
            return int(rid) if rid else None
        s = str(name_or_id).strip()
        if not s:
            return None
        if s.isdigit():
            rid = self.store.val(
                "SELECT id FROM concepts WHERE id=? AND instance_id=?",
                int(s), iid,
            )
            if rid:
                return int(rid)
        nn = _norm_name(s)
        if not nn:
            return None
        rid = self.store.val(
            "SELECT id FROM concepts WHERE instance_id=? AND norm_name=?",
            iid, nn,
        )
        if rid:
            return int(rid)
        fk = _fuzzy_key(s)
        if len(fk) >= 5:
            rows = self.store.all(
                "SELECT id, norm_name FROM concepts WHERE instance_id=? ORDER BY id ASC LIMIT 500",
                iid,
            )
            for row in rows:
                if _fuzzy_key(row.get("norm_name")) == fk:
                    return int(row["id"])
        return None

    def learn_concept(
        self,
        iid: int,
        name: str,
        summary: str = "",
        domain: str = "general",
        gaps: Sequence[str] | str | None = None,
        source: str = "chat",
        quality: int | None = None,
        delta_mastery: float | None = None,
        now: float | None = None,
    ) -> int:
        clean_name = _clean_name(name)
        nn = _norm_name(clean_name)
        if not clean_name or not nn:
            return 0
        t = self._now(now)
        dom = _clean_domain(domain)
        clean_sum = _clean_text(summary, 800)
        new_gaps = _parse_gaps(gaps)
        src = str(source or "chat").strip().lower()[:32] or "chat"

        existing = self.store.one(
            "SELECT * FROM concepts WHERE instance_id=? AND norm_name=?",
            iid, nn,
        )
        if existing is None:
            fk = _fuzzy_key(clean_name)
            if len(fk) >= 5:
                for cand in self.store.all(
                    "SELECT * FROM concepts WHERE instance_id=? ORDER BY id ASC LIMIT 500",
                    iid,
                ):
                    if _fuzzy_key(cand.get("norm_name")) == fk:
                        existing = cand
                        break
        if existing is None:
            mastery = 0.25 if clean_sum else 0.20
            ease = 2.5
            interval_h = 24.0
            reps = 0
            lapses = 0
            last_studied = 0.0
            if delta_mastery is not None:
                mastery = clamp_mastery(mastery + float(delta_mastery))
            if quality is not None:
                mastery, ease, interval_h, reps, lapses = sm2_update(
                    mastery, ease, interval_h, reps, lapses, int(quality)
                )
                last_studied = t
            next_review = t + interval_h * 3600.0
            cid = self.store.run(
                "INSERT INTO concepts("
                "instance_id, name, norm_name, domain, summary, gaps, mastery, ease, interval_h, "
                "reps, lapses, next_review, source, created, updated, last_studied"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                iid, clean_name, nn, dom, clean_sum, json.dumps(new_gaps, ensure_ascii=False),
                mastery, ease, interval_h, reps, lapses, next_review, src, t, t, last_studied,
            )
            return int(cid)

        old_gaps = _parse_gaps(existing.get("gaps"))
        merged_gaps = _merge_gaps(old_gaps, new_gaps)
        merged_sum = _merge_summary(existing.get("summary") or "", clean_sum, replace=(src == "study"))
        final_dom = dom if (existing.get("domain") == "general" and dom != "general") else existing["domain"]

        mastery = clamp_mastery(existing["mastery"])
        ease = float(existing["ease"] or 2.5)
        interval_h = float(existing["interval_h"] or 24.0)
        reps = int(existing["reps"] or 0)
        lapses = int(existing["lapses"] or 0)
        next_review = existing["next_review"]
        last_studied = float(existing["last_studied"] or 0.0)

        if delta_mastery is not None:
            mastery = clamp_mastery(mastery + float(delta_mastery))
        if quality is not None:
            mastery, ease, interval_h, reps, lapses = sm2_update(
                mastery, ease, interval_h, reps, lapses, int(quality)
            )
            last_studied = t
            next_review = t + interval_h * 3600.0
        elif clean_sum and delta_mastery is None:
            mastery = clamp_mastery(mastery + 0.04)
            if next_review is None:
                next_review = t + interval_h * 3600.0

        self.store.run(
            "UPDATE concepts SET domain=?, summary=?, gaps=?, mastery=?, ease=?, interval_h=?, "
            "reps=?, lapses=?, next_review=?, updated=?, last_studied=? "
            "WHERE id=? AND instance_id=?",
            final_dom, merged_sum, json.dumps(merged_gaps, ensure_ascii=False),
            mastery, ease, interval_h, reps, lapses, next_review, t, last_studied,
            existing["id"], iid,
        )
        return int(existing["id"])

    def record_correction(
        self,
        iid: int,
        name: str,
        misconception: str,
        correction: str,
        now: float | None = None,
    ) -> int:
        """Зафиксировать исправление от собеседника: сбой SM-2 (lapse), новое понимание и быстрый повтор."""
        clean_name = _clean_name(name)
        nn = _norm_name(clean_name)
        if not clean_name or not nn:
            return 0
        t = self._now(now)
        clean_corr = _clean_text(correction, 650)
        clean_misc = _clean_text(misconception, 200)
        if not clean_corr:
            return 0

        existing = self.store.one(
            "SELECT * FROM concepts WHERE instance_id=? AND norm_name=?",
            iid, nn,
        )
        if existing is None:
            fk = _fuzzy_key(clean_name)
            if len(fk) >= 5:
                for cand in self.store.all(
                    "SELECT * FROM concepts WHERE instance_id=? ORDER BY id ASC LIMIT 500",
                    iid,
                ):
                    if _fuzzy_key(cand.get("norm_name")) == fk:
                        existing = cand
                        break
        if existing is None:
            cid = self.learn_concept(iid, clean_name, summary=clean_corr, source="correction", now=t)
            existing = self.store.one("SELECT * FROM concepts WHERE id=? AND instance_id=?", cid, iid)
            if existing is None:
                return 0

        mastery, ease, interval_h, reps, lapses = sm2_update(
            float(existing["mastery"]),
            float(existing["ease"] or 2.5),
            float(existing["interval_h"] or 24.0),
            int(existing["reps"] or 0),
            int(existing["lapses"] or 0),
            quality=1,
        )
        next_review = t + interval_h * 3600.0
        new_summary = (
            _clean_text(f"{clean_corr} (ранее ошибалась: {clean_misc})", 800)
            if clean_misc else clean_corr
        )

        self.store.run(
            "UPDATE concepts SET summary=?, mastery=?, ease=?, interval_h=?, "
            "reps=?, lapses=?, next_review=?, updated=?, last_studied=? "
            "WHERE id=? AND instance_id=?",
            new_summary,
            mastery, ease, interval_h, reps, lapses, next_review, t, t,
            existing["id"], iid,
        )
        return int(existing["id"])

    def link_concepts(
        self,
        iid: int,
        src_name_or_id: str | int,
        dst_name_or_id: str | int,
        relation: str = "related",
        note: str = "",
        strength: float = 0.6,
        now: float | None = None,
    ) -> int | None:
        src_id = self._resolve_concept_id(iid, src_name_or_id)
        dst_id = self._resolve_concept_id(iid, dst_name_or_id)
        if not src_id or not dst_id or src_id == dst_id:
            return None
        rel = str(relation or "related").strip().lower()
        if rel not in VALID_RELATIONS:
            rel = "related"
        try:
            str_val = max(0.05, min(1.0, float(strength)))
        except (TypeError, ValueError):
            str_val = 0.6
        clean_note = _clean_text(note, 220)
        t = self._now(now)

        existing = self.store.one(
            "SELECT id, note, strength FROM concept_links "
            "WHERE instance_id=? AND src_id=? AND dst_id=? AND relation=?",
            iid, src_id, dst_id, rel,
        )
        if existing is not None:
            new_strength = min(1.0, max(float(existing["strength"] or 0.6), str_val))
            new_note = clean_note or existing["note"]
            self.store.run(
                "UPDATE concept_links SET note=?, strength=? WHERE id=? AND instance_id=?",
                new_note, new_strength, existing["id"], iid,
            )
            return int(existing["id"])

        lid = self.store.run(
            "INSERT INTO concept_links(instance_id, src_id, dst_id, relation, note, strength, created) "
            "VALUES(?,?,?,?,?,?,?)",
            iid, src_id, dst_id, rel, clean_note, str_val, t,
        )
        return int(lid)

    def _neighbors(self, iid: int, concept_id: int, limit: int = 5) -> list[dict[str, Any]]:
        rows = self.store.all(
            "SELECT l.relation, l.note, l.strength, "
            "CASE WHEN l.src_id=? THEN c2.id ELSE c1.id END AS other_id, "
            "CASE WHEN l.src_id=? THEN c2.name ELSE c1.name END AS other_name, "
            "CASE WHEN l.src_id=? THEN c2.domain ELSE c1.domain END AS other_domain "
            "FROM concept_links l "
            "JOIN concepts c1 ON c1.id=l.src_id "
            "JOIN concepts c2 ON c2.id=l.dst_id "
            "WHERE l.instance_id=? AND (l.src_id=? OR l.dst_id=?) "
            "ORDER BY l.strength DESC, l.id DESC LIMIT ?",
            concept_id, concept_id, concept_id, iid, concept_id, concept_id, limit,
        )
        return [
            {
                "id": int(r["other_id"]),
                "name": r["other_name"],
                "domain": r["other_domain"],
                "relation": r["relation"],
                "note": r["note"],
                "strength": round(float(r["strength"] or 0.6), 3),
            }
            for r in rows
        ]

    def due_for_review(self, iid: int, now: float | None = None, limit: int = 5) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        t = self._now(now)
        rows = self.store.all(
            "SELECT * FROM concepts WHERE instance_id=? AND next_review IS NOT NULL AND next_review<=? "
            "ORDER BY next_review ASC, mastery ASC, id ASC LIMIT ?",
            iid, t, lim,
        )
        return [self._enrich(r, t) for r in rows]

    def with_gaps(self, iid: int, limit: int = 5, now: float | None = None) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        t = self._now(now)
        rows = self.store.all(
            "SELECT * FROM concepts WHERE instance_id=? AND gaps != '[]' AND gaps != '' "
            "ORDER BY mastery ASC, updated DESC, id DESC LIMIT ?",
            iid, lim * 3,
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            item = self._enrich(r, t)
            if item["gaps"]:
                out.append(item)
                if len(out) >= lim:
                    break
        return out

    def relevant(
        self,
        iid: int,
        query: str,
        limit: int = 4,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        q_norm = _norm_name(query)
        q_stems = set(content_stems(query or ""))
        q_words = set(text_words(query or ""))
        if not q_norm and not q_stems and not q_words:
            return []
        t = self._now(now)
        rows = self.store.all("SELECT * FROM concepts WHERE instance_id=?", iid)
        scored: list[tuple[float, float, dict[str, Any]]] = []
        for r in rows:
            item = self._enrich(r, t)
            name_norm = r["norm_name"] or _norm_name(r["name"])
            name_stems = set(content_stems(r["name"]))
            body_text = f"{r['name']} {r['summary']} {' '.join(item['gaps'])}"
            body_stems = set(content_stems(body_text))
            body_words = set(text_words(body_text))

            score = 0.0
            if name_norm and (name_norm == q_norm or name_norm in q_norm or (len(q_norm) >= 4 and q_norm in name_norm)):
                score += 3.0
            if q_stems and name_stems:
                overlap_n = len(q_stems & name_stems)
                if overlap_n:
                    score += 1.5 * overlap_n / max(1, len(name_stems))
            if q_stems and body_stems:
                overlap_b = len(q_stems & body_stems)
                if overlap_b:
                    score += overlap_b / max(1, len(q_stems))
            if q_words and body_words:
                overlap_w = len(q_words & body_words)
                if overlap_w:
                    score += 0.3 * overlap_w / max(1, len(q_words))

            if score > 0.0:
                scored.append((score, item["effective_mastery"], item))

        scored.sort(key=lambda x: (-x[0], -x[1], -int(x[2]["id"])))
        out: list[dict[str, Any]] = []
        for sc, _, item in scored[:lim]:
            item["relevance"] = round(sc, 3)
            item["neighbors"] = self._neighbors(iid, int(item["id"]), limit=4)
            out.append(item)
        return out

    def render_prompt(
        self,
        iid: int,
        query: str,
        now: float | None = None,
        max_chars: int = 420,
    ) -> str:
        budget = max(0, int(max_chars))
        if budget < 40:
            return ""
        items = self.relevant(iid, query, limit=4, now=now)
        if not items:
            return ""
        header = "ЧТО ТЫ ЗНАЕШЬ ПО ТЕМЕ (честно держи уровень, пробелы не выдумывай):"
        lines = [header]
        used = len(header)
        for c in items:
            lbl = _mastery_label(c["effective_mastery"])
            parts = [f"- {c['name']} ({lbl})"]
            if c.get("summary"):
                parts[0] += f": {c['summary'][:100]}"
            if c.get("gaps"):
                parts.append(f"[пробел: {c['gaps'][0][:65]}]")
            elif c.get("neighbors"):
                nb = c["neighbors"][0]
                parts.append(f"[связь: {nb['name']}]")
            line = " ".join(parts)
            add = 1 + len(line)
            if used + add <= budget:
                lines.append(line)
                used += add
            else:
                avail = budget - used - 1
                if avail >= 28 and len(lines) == 1:
                    lines.append(line[: avail - 1].rstrip() + "…")
                break
        if len(lines) <= 1:
            return ""
        text = "\n".join(lines)
        if len(text) > budget:
            text = text[: budget - 1].rstrip() + "…"
        return text

    def study_count_today(self, iid: int, now: float | None = None) -> int:
        t = self._now(now)
        day_start = self.clock.local(t).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        return int(
            self.store.val(
                "SELECT COUNT(*) FROM thoughts WHERE instance_id=? AND kind='study' AND ts>=?",
                iid, day_start,
            ) or 0
        )

    def _search_count_today(self, iid: int, t: float) -> int:
        day = self.clock.local(t).strftime("%Y-%m-%d")
        st = self.store.get_state("instances", iid) or {}
        rec = st.get(SEARCH_STATE_KEY) or {}
        if isinstance(rec, dict) and rec.get("day") == day:
            return int(rec.get("count") or 0)
        return 0

    def _bump_search_count(self, iid: int, t: float) -> int:
        day = self.clock.local(t).strftime("%Y-%m-%d")
        cur = self._search_count_today(iid, t) + 1
        if self.store.val("SELECT id FROM instances WHERE id=?", iid):
            self.store.patch_state("instances", iid, **{SEARCH_STATE_KEY: {"day": day, "count": cur}})
        return cur

    def _can_search(self, iid: int, mind: Any, t: float) -> bool:
        if getattr(mind, "search", None) is None:
            return False
        cfg = get_mind_config(self.store)
        if cfg["agi.max_search_day"] <= 0:
            return False
        if self._search_count_today(iid, t) >= cfg["agi.max_search_day"]:
            return False
        sim = getattr(mind, "sim", None)
        if sim is not None:
            if getattr(getattr(sim, "weather", None), "offline", False):
                return False
            try:
                st = sim.get(iid)
                place = sim.place_at(st, t)
                if sim.signal(place) not in ("wifi", "4g"):
                    return False
            except Exception:
                return False
        return True

    def _pick_curiosity_topic(self, iid: int, t: float) -> tuple[str, str] | None:
        existing_norms = {
            r["norm_name"] for r in self.store.all("SELECT norm_name FROM concepts WHERE instance_id=?", iid)
        }
        goal_rows = self.store.all(
            "SELECT title, domain FROM goals WHERE instance_id=? AND status='active' "
            "AND domain IN ('curiosity', 'project', 'mc', 'chess', 'tricky') "
            "ORDER BY priority DESC, updated DESC LIMIT 5",
            iid,
        )
        for g in goal_rows:
            title = _clean_name(g["title"])
            if title and _norm_name(title) not in existing_norms:
                return title, _clean_domain(g["domain"])
        ev_rows = self.store.all(
            "SELECT text, kind FROM events WHERE instance_id=? AND ts>? "
            "ORDER BY significance DESC, ts DESC LIMIT 8",
            iid, t - 72 * 3600.0,
        )
        for e in ev_rows:
            txt = _clean_name(e["text"])
            if len(txt) >= 6 and _norm_name(txt) not in existing_norms:
                return txt[:80], "general"
        return None

    async def study_step(
        self,
        iid: int,
        mind: Any,
        now: float | None = None,
        topic: str | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        t = self._now(now)
        if not force:
            if not is_agi_enabled(self.store, "agi.learning"):
                return None
            cfg = get_mind_config(self.store)
            if cfg["agi.max_study_day"] <= 0:
                return None
            if self.study_count_today(iid, t) >= cfg["agi.max_study_day"]:
                return None

        llm = getattr(mind, "llm", None)
        if llm is None:
            return None

        concept_row: dict[str, Any] | None = None
        target_name = ""
        target_domain = "general"
        mode = "explore"

        if topic and str(topic).strip():
            target_name = _clean_name(topic)
            nn = _norm_name(target_name)
            row = self.store.one(
                "SELECT * FROM concepts WHERE instance_id=? AND norm_name=?",
                iid, nn,
            )
            if row is not None:
                concept_row = self._enrich(row, t)
                target_name = concept_row["name"]
                target_domain = concept_row["domain"]
                if concept_row["gaps"]:
                    mode = "gap_fill"
                elif concept_row.get("next_review") is not None and float(concept_row["next_review"]) <= t:
                    mode = "review"
                else:
                    mode = "deepen"
            else:
                mode = "explore"
        else:
            due = self.due_for_review(iid, now=t, limit=1)
            if due:
                concept_row = due[0]
                target_name = concept_row["name"]
                target_domain = concept_row["domain"]
                mode = "review"
            else:
                gapped = self.with_gaps(iid, limit=1, now=t)
                if gapped:
                    concept_row = gapped[0]
                    target_name = concept_row["name"]
                    target_domain = concept_row["domain"]
                    mode = "gap_fill"
                else:
                    picked = self._pick_curiosity_topic(iid, t)
                    if picked is None:
                        return None
                    target_name, target_domain = picked
                    mode = "explore"

        if not target_name:
            return None

        existing_gaps = list(concept_row["gaps"]) if concept_row else []
        current_summary = (concept_row["summary"] if concept_row else "") or "(пока нет — новая тема)"
        gaps_txt = "\n".join(f"- {g}" for g in existing_gaps) or "(нет открытых пробелов)"

        search_context = "(не искала)"
        search_used = False
        need_search = (mode in ("gap_fill", "explore") or bool(existing_gaps))
        if need_search and self._can_search(iid, mind, t):
            q = f"{target_name} {existing_gaps[0]}"[:120] if existing_gaps else target_name[:120]
            try:
                found = await mind.search.find(q)
            except Exception as e:
                log.warning("поиск при самообучении «%s» не удался: %s", q, str(e)[:120])
                found = ""
            self._bump_search_count(iid, t)
            search_used = True
            if found:
                search_context = str(found).strip()[:1200]

        known_rows = self.store.all(
            "SELECT id, name, domain, mastery FROM concepts WHERE instance_id=? "
            "ORDER BY mastery DESC, updated DESC LIMIT 15",
            iid,
        )
        known_txt = "\n".join(
            f"- {r['name']} ({r['domain']})"
            for r in known_rows
            if concept_row is None or r["id"] != concept_row["id"]
        ) or "(пока нет)"

        char = getattr(mind, "char", None)
        char_name = char.name if char is not None else "Пур"
        sys_prompt = getattr(prompts, "STUDY_SYS", _FALLBACK_STUDY_SYS)
        user_tpl = getattr(prompts, "STUDY", _FALLBACK_STUDY)
        user_prompt = user_tpl.format(
            name=char_name,
            mode=mode,
            topic=target_name,
            current_summary=current_summary,
            gaps=gaps_txt,
            search_context=search_context,
            known_concepts=known_txt,
        )

        try:
            raw = await llm.chat(
                "smart",
                [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_prompt}],
                max_tokens=700,
                temperature=0.4,
                json_mode=True,
            )
        except Exception as e:
            log.warning("учебная сессия #%s («%s») не удалась: %s", iid, target_name, str(e)[:160])
            return None

        data = parse_json(raw)
        if not isinstance(data, dict) or not data:
            return None

        new_summary = _clean_text(data.get("summary") or "", 800)
        if new_summary and is_refusal(new_summary):
            return None
        closed_gaps = _parse_gaps(data.get("closed_gaps"))
        new_gaps = _parse_gaps(data.get("new_gaps"))
        ws_note = _clean_text(data.get("workspace_note") or "", 180)
        if ws_note and is_refusal(ws_note):
            ws_note = ""
        raw_links = data.get("links") if isinstance(data.get("links"), list) else []
        raw_hyp = data.get("hypothesis") if isinstance(data.get("hypothesis"), dict) else None

        if not (new_summary or closed_gaps or new_gaps or ws_note or raw_links):
            return None

        raw_q = data.get("recall_quality")
        try:
            if isinstance(raw_q, bool) or raw_q is None:
                raise ValueError("missing quality")
            quality = max(0, min(5, int(round(float(raw_q)))))
        except (TypeError, ValueError):
            quality = 4 if (search_used or new_summary) else 3

        # Создаём или обновляем понятие с реальным SM-2 и аккуратным закрытием пробелов.
        if concept_row is None:
            cid = self.learn_concept(
                iid, target_name, summary=new_summary, domain=target_domain,
                gaps=new_gaps, source="study", quality=quality, now=t,
            )
            final_gaps = new_gaps
            closed_count = 0
        else:
            cid = int(concept_row["id"])
            final_gaps = _merge_gaps(existing_gaps, new_gaps, closed=closed_gaps)
            closed_count = max(0, len(existing_gaps) - len([g for g in existing_gaps if g in final_gaps]))
            mastery, ease, interval_h, reps, lapses = sm2_update(
                float(concept_row["mastery"]),
                float(concept_row["ease"] or 2.5),
                float(concept_row["interval_h"] or 24.0),
                int(concept_row["reps"] or 0),
                int(concept_row["lapses"] or 0),
                quality=quality,
            )
            merged_sum = _merge_summary(concept_row.get("summary") or "", new_summary, replace=bool(new_summary))
            next_review = t + interval_h * 3600.0
            self.store.run(
                "UPDATE concepts SET summary=?, gaps=?, mastery=?, ease=?, interval_h=?, "
                "reps=?, lapses=?, next_review=?, updated=?, last_studied=? "
                "WHERE id=? AND instance_id=?",
                merged_sum, json.dumps(final_gaps, ensure_ascii=False),
                mastery, ease, interval_h, reps, lapses, next_review, t, t, cid, iid,
            )

        links_added = 0
        for item in raw_links[:5]:
            if not isinstance(item, dict):
                continue
            to_ref = item.get("to")
            if not to_ref:
                continue
            lid = self.link_concepts(
                iid, cid, str(to_ref),
                relation=str(item.get("relation") or "related"),
                note=str(item.get("note") or ""),
                strength=0.65,
                now=t,
            )
            if lid:
                links_added += 1

        hyp_id: int | None = None
        if raw_hyp is not None:
            stmt = _clean_text(raw_hyp.get("statement") or "", 300)
            pred = _clean_text(raw_hyp.get("prediction") or "", 240)
            if len(stmt) >= 6 and not is_refusal(stmt):
                cog = getattr(mind, "cognition", None)
                reas = self.reasoning or getattr(cog, "reasoning", None)
                if reas is None:
                    from .reasoning import ReasoningEngine
                    reas = ReasoningEngine(self.store, self.clock)
                hyp_id = reas.propose(
                    iid, target_domain, stmt, prediction=pred,
                    confidence=0.5, concept_id=cid, now=t,
                ) or None

        final_ws_note = ws_note or _clean_text(f"разобрала тему «{target_name}»", 180)
        ws = self.workspace or getattr(getattr(mind, "cognition", None), "workspace", None)
        if ws is not None:
            ws.put(
                iid, "study", f"concept:{cid}", final_ws_note,
                salience=0.62, ttl_sec=10 * 3600.0, now=t,
            )

        thought_text = _clean_text(ws_note or new_summary or f"повторила тему «{target_name}»", 400)
        extra = {
            "concept_id": cid,
            "topic": target_name,
            "mode": mode,
            "quality": quality,
            "searched": search_used,
            "closed_gaps": closed_count,
            "links_added": links_added,
            "hypothesis_id": hyp_id,
        }
        tid = self.store.run(
            "INSERT INTO thoughts("
            "instance_id, conv_id, kind, trigger, text, salience, confidence, uncertainty, expectation, "
            "shared, data, ts"
            ") VALUES(?,?,?,?,?,?,NULL,'','',2,?,?)",
            iid, None, "study", mode, thought_text, 0.58,
            json.dumps(extra, ensure_ascii=False), t,
        )

        updated = self.store.one("SELECT * FROM concepts WHERE id=? AND instance_id=?", cid, iid)
        return {
            "concept_id": cid,
            "name": target_name,
            "mode": mode,
            "quality": quality,
            "mastery": float(updated["mastery"]) if updated else 0.2,
            "next_review": updated["next_review"] if updated else None,
            "closed_gaps": closed_count,
            "open_gaps": final_gaps,
            "links_added": links_added,
            "hypothesis_id": hyp_id,
            "searched": search_used,
            "thought_id": int(tid),
            "workspace_note": final_ws_note,
        }

    def list_all(self, iid: int, limit: int = 40, now: float | None = None) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        t = self._now(now)
        rows = self.store.all(
            "SELECT * FROM concepts WHERE instance_id=? ORDER BY mastery DESC, updated DESC, id DESC LIMIT ?",
            iid, lim,
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            item = self._enrich(r, t)
            item["neighbors"] = self._neighbors(iid, int(item["id"]), limit=5)
            out.append(item)
        return out

    def delete(self, iid: int, concept_id: int) -> bool:
        cur = self.store.db.execute(
            "DELETE FROM concepts WHERE id=? AND instance_id=?",
            (concept_id, iid),
        )
        return cur.rowcount > 0

    def stats(self, iid: int, now: float | None = None) -> dict[str, Any]:
        t = self._now(now)
        rows = self.store.all("SELECT * FROM concepts WHERE instance_id=?", iid)
        total = len(rows)
        due = 0
        gapped = 0
        mastery_sum = 0.0
        for r in rows:
            eff = effective_mastery(r, t)
            mastery_sum += eff
            if r.get("next_review") is not None and float(r["next_review"]) <= t:
                due += 1
            if _parse_gaps(r.get("gaps")):
                gapped += 1
        links = int(self.store.val("SELECT COUNT(*) FROM concept_links WHERE instance_id=?", iid) or 0)
        return {
            "total": total,
            "due": due,
            "with_gaps": gapped,
            "avg_mastery": round(mastery_sum / total, 4) if total else 0.0,
            "links": links,
            "studied_today": self.study_count_today(iid, t),
        }
