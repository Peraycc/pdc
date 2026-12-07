"""AffectiveMemory: аффективная память и соматические маркеры Пур.

Хранит эмоциональные отклики (valence, arousal, strength, hits) в таблице `affective_tags`
по темам, понятиям, фактам, событиям, людям и местам:
- `tag`: валидирует `target_type`, ограничивает `valence` [-1..1] и `arousal` [0..1],
  плавно смешивает повторные упоминания через EMA и подтягивает `strength` к 1.0;
- `react_to_text`: находит совпадения по нормализованным подстрокам и основам Snowball
  (с порогом `strength >= 0.45`) и при переданном `sim` мягко сдвигает только `st["mood"]`
  в жёстких рамках (`dv in [-0.18, +0.18]`, `da in [-0.10, +0.15]`), не затрагивая сон/заряд/дела;
- `decay`: плавное недельное затухание нетронутых > 7 дней тегов к полу 0.10 и очистка шума.
"""
from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from typing import Any

from ..repeats import content as content_stems, norm as norm_text, words as text_words
from .contracts import is_agi_enabled

log = logging.getLogger("cognition.affect")

VALID_TARGET_TYPES: frozenset[str] = frozenset({
    "concept", "fact", "event", "person", "place", "topic",
})

STRENGTH_MIN = 0.05
STRENGTH_MAX = 1.0
TRIGGER_MIN_STRENGTH = 0.45
DECAY_GRACE_SEC = 7.0 * 86400.0
DECAY_WEEK_FACTOR = 0.75
DECAY_FLOOR = 0.10
PRUNE_STRENGTH = 0.08
EMA_ALPHA = 0.35

DV_MIN, DV_MAX = -0.18, 0.18
DA_MIN, DA_MAX = -0.10, 0.15
DV_SCALE = 0.12
DA_SCALE = 0.10


def _clamp(val: Any, lo: float, hi: float, default: float) -> float:
    try:
        if isinstance(val, bool) or val is None:
            return default
        f = float(val)
        if not math.isfinite(f):
            return default
        return max(lo, min(hi, f))
    except (TypeError, ValueError):
        return default


def _clean_text(text: str | None, limit: int = 200) -> str:
    return " ".join(str(text or "").split()).strip()[:limit]


def _norm_key(key: str | None) -> str:
    s = " ".join(str(key or "").strip().lower().replace("ё", "е").split())
    return s[:120]


def _valence_word(v: float) -> str:
    if v >= 0.45:
        return "тепло и радостно"
    if v >= 0.15:
        return "скорее приятно"
    if v <= -0.45:
        return "неприятно и тревожно"
    if v <= -0.15:
        return "настороженно"
    return "смешанно"


def _compute_shift(markers: Sequence[dict[str, Any]]) -> tuple[float, float, float, float]:
    """Вернуть (weighted_v, weighted_a, dv, da) в жёстких безопасных границах."""
    if not markers:
        return 0.0, 0.0, 0.0, 0.0
    weighted_v = 0.0
    weighted_a = 0.0
    for m in markers:
        s = _clamp(m.get("strength"), 0.0, 1.0, 0.5)
        v = _clamp(m.get("valence"), -1.0, 1.0, 0.0)
        a = _clamp(m.get("arousal"), 0.0, 1.0, 0.2)
        weighted_v += v * s
        weighted_a += a * s
    dv = max(DV_MIN, min(DV_MAX, weighted_v * DV_SCALE))
    da = max(DA_MIN, min(DA_MAX, weighted_a * DA_SCALE))
    return round(weighted_v, 4), round(weighted_a, 4), round(dv, 4), round(da, 4)


class AffectiveMemory:
    """Хранилище аффективных тегов и соматических маркеров на SQLite (`affective_tags`)."""

    def __init__(self, store: Any, clock: Any):
        self.store = store
        self.clock = clock
        self._last_decay: dict[int, float] = {}

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def tag(
        self,
        iid: int,
        target_type: str,
        target_key: str,
        label: str = "",
        valence: float = 0.0,
        arousal: float = 0.3,
        note: str = "",
        now: float | None = None,
    ) -> int:
        """Создать или усилить через EMA аффективный маркер в `affective_tags`."""
        tt = str(target_type or "").strip().lower()
        if tt not in VALID_TARGET_TYPES:
            raise ValueError(f"invalid target_type: {target_type!r}; expected one of {sorted(VALID_TARGET_TYPES)}")

        nk = _norm_key(target_key)
        if not nk:
            return 0
        clean_label = _clean_text(label, 120) or _clean_text(target_key, 120)
        clean_note = _clean_text(note, 220)
        v = round(_clamp(valence, -1.0, 1.0, 0.0), 4)
        a = round(_clamp(arousal, 0.0, 1.0, 0.3), 4)
        t = self._now(now)

        existing = self.store.one(
            "SELECT * FROM affective_tags WHERE instance_id=? AND target_type=? AND target_key=?",
            iid, tt, nk,
        )
        if existing is not None:
            old_v = _clamp(existing.get("valence"), -1.0, 1.0, 0.0)
            old_a = _clamp(existing.get("arousal"), 0.0, 1.0, 0.3)
            old_s = _clamp(existing.get("strength"), STRENGTH_MIN, STRENGTH_MAX, 0.5)
            old_hits = max(1, int(existing.get("hits") or 1))

            new_v = round(_clamp(old_v * (1.0 - EMA_ALPHA) + v * EMA_ALPHA, -1.0, 1.0, v), 4)
            new_a = round(_clamp(old_a * (1.0 - EMA_ALPHA) + a * EMA_ALPHA, 0.0, 1.0, a), 4)
            new_s = round(_clamp(old_s + (1.0 - old_s) * 0.25, STRENGTH_MIN, STRENGTH_MAX, 0.5), 4)
            new_hits = old_hits + 1
            final_label = _clean_text(label, 120) or existing.get("label") or clean_label
            final_note = clean_note or existing.get("note") or ""

            self.store.run(
                "UPDATE affective_tags SET label=?, valence=?, arousal=?, strength=?, hits=?, note=?, updated=? "
                "WHERE id=? AND instance_id=?",
                final_label, new_v, new_a, new_s, new_hits, final_note, t, existing["id"], iid,
            )
            return int(existing["id"])

        init_strength = round(_clamp(0.50 + 0.15 * abs(v), 0.50, 0.75, 0.50), 4)
        rid = self.store.run(
            "INSERT INTO affective_tags("
            "instance_id, target_type, target_key, label, valence, arousal, strength, hits, note, updated"
            ") VALUES(?,?,?,?,?,?,?,?,?,?)",
            iid, tt, nk, clean_label, v, a, init_strength, 1, clean_note, t,
        )
        return int(rid)

    def _effective_strength(self, row: dict[str, Any], t: float) -> float:
        base = _clamp(row.get("strength"), STRENGTH_MIN, STRENGTH_MAX, 0.5)
        upd = float(row.get("updated") or 0.0)
        if upd <= 0.0:
            return round(base, 4)
        dt = max(0.0, t - upd)
        if dt <= DECAY_GRACE_SEC or base <= DECAY_FLOOR:
            return round(base, 4)
        weeks = (dt - DECAY_GRACE_SEC) / DECAY_GRACE_SEC
        decayed = DECAY_FLOOR + (base - DECAY_FLOOR) * (DECAY_WEEK_FACTOR ** weeks)
        return round(_clamp(decayed, STRENGTH_MIN, STRENGTH_MAX, base), 4)

    def _match_tags(self, iid: int, text: str, t: float) -> list[dict[str, Any]]:
        norm_t = norm_text(text or "")
        stems_t = set(content_stems(text or ""))
        words_t = set(text_words(text or ""))
        if not norm_t and not stems_t and not words_t:
            return []

        rows = self.store.all(
            "SELECT * FROM affective_tags WHERE instance_id=? AND strength>=? "
            "ORDER BY strength DESC, hits DESC, updated DESC",
            iid, TRIGGER_MIN_STRENGTH,
        )
        if not rows:
            return []

        padded_t = f" {norm_t} "
        matched: list[dict[str, Any]] = []
        for r in rows:
            stored_s = _clamp(r.get("strength"), STRENGTH_MIN, STRENGTH_MAX, 0.5)
            eff_s = self._effective_strength(r, t)
            if stored_s < TRIGGER_MIN_STRENGTH or eff_s < TRIGGER_MIN_STRENGTH:
                continue

            key_norm = norm_text(r.get("target_key") or "")
            lbl_norm = norm_text(r.get("label") or "")
            tag_stems = set(content_stems(f"{r.get('target_key') or ''} {r.get('label') or ''}"))
            tag_words = {w for w in text_words(f"{r.get('target_key') or ''} {r.get('label') or ''}") if len(w) >= 3}

            score = 0.0
            for phrase in (key_norm, lbl_norm):
                if not phrase or len(phrase) < 3:
                    continue
                if f" {phrase} " in padded_t:
                    score = max(score, 1.0)
                elif len(phrase) >= 4 and phrase in norm_t:
                    score = max(score, 0.85)

            if tag_stems and stems_t:
                ov = len(tag_stems & stems_t)
                if ov > 0:
                    ratio = ov / len(tag_stems)
                    if len(tag_stems) == 1 or ov >= 2 or ratio >= 0.5:
                        score = max(score, 0.65 + 0.30 * ratio)

            if score == 0.0 and tag_words and words_t:
                ov_w = len(tag_words & words_t)
                if ov_w > 0 and (len(tag_words) == 1 or ov_w >= 2):
                    score = max(score, 0.60)

            if score > 0.0:
                item = dict(r)
                item["effective_strength"] = eff_s
                item["match_score"] = round(score, 3)
                matched.append(item)

        matched.sort(
            key=lambda m: (
                -(float(m["strength"]) * float(m["match_score"])),
                -abs(float(m["valence"])),
                -int(m["hits"]),
                -int(m["id"]),
            )
        )
        return matched

    def react_to_text(
        self,
        iid: int,
        text: str,
        sim: Any = None,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        """Найти сработавшие соматические маркеры по тексту и (опционально) мягко сдвинуть mood в LifeSim."""
        if self.store is not None and not is_agi_enabled(self.store, "agi.affect"):
            return []
        t = self._now(now)
        triggered = self._match_tags(iid, text, t)
        if not triggered:
            return []

        _, _, dv, da = _compute_shift(triggered)
        if sim is not None and (abs(dv) > 1e-6 or abs(da) > 1e-6):
            try:
                st = sim.get(iid)
                if isinstance(st, dict):
                    mood = st.get("mood")
                    if not isinstance(mood, dict):
                        mood = {"v": 0.0, "a": 0.5}
                        st["mood"] = mood
                    cur_v = _clamp(mood.get("v"), -1.0, 1.0, 0.0)
                    cur_a = _clamp(mood.get("a"), 0.0, 1.0, 0.5)
                    # Меняем ТОЛЬКО mood.v / mood.a, никогда не трогая act, sleep, charge, needs или обязанности.
                    mood["v"] = round(max(-1.0, min(1.0, cur_v + dv)), 4)
                    mood["a"] = round(max(0.0, min(1.0, cur_a + da)), 4)
                    sim.save(iid, st)
            except Exception as e:
                log.warning("соматический сдвиг настроения #%s не удался: %s", iid, str(e)[:140])

        for m in triggered:
            m["mood_dv"] = dv
            m["mood_da"] = da
        return triggered

    def somatic_bias(
        self,
        iid: int,
        query: str,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Read-only соматическая оценка запроса (AffectiveMemoryProto)."""
        markers = self.react_to_text(iid, query, sim=None, now=now)
        if not markers:
            return {
                "valence": 0.0,
                "arousal": 0.0,
                "mood_dv": 0.0,
                "mood_da": 0.0,
                "markers": [],
                "count": 0,
            }
        w_sum = sum(_clamp(m.get("strength"), 0.0, 1.0, 0.5) for m in markers) or 1.0
        wv, wa, dv, da = _compute_shift(markers)
        return {
            "valence": round(max(-1.0, min(1.0, wv / w_sum)), 4),
            "arousal": round(max(0.0, min(1.0, wa / w_sum)), 4),
            "mood_dv": dv,
            "mood_da": da,
            "markers": markers,
            "count": len(markers),
        }

    def top(
        self,
        iid: int,
        target_type: str | None = None,
        limit: int = 8,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        """Вернуть сильнейшие аффективные теги инстанса (AffectiveMemoryProto)."""
        lim = max(0, int(limit))
        if lim == 0:
            return []
        t = self._now(now)
        if target_type is not None:
            tt = str(target_type).strip().lower()
            if tt not in VALID_TARGET_TYPES:
                return []
            rows = self.store.all(
                "SELECT * FROM affective_tags WHERE instance_id=? AND target_type=? "
                "ORDER BY strength DESC, ABS(valence) DESC, hits DESC, updated DESC LIMIT ?",
                iid, tt, lim,
            )
        else:
            rows = self.store.all(
                "SELECT * FROM affective_tags WHERE instance_id=? "
                "ORDER BY strength DESC, ABS(valence) DESC, hits DESC, updated DESC LIMIT ?",
                iid, lim,
            )
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["effective_strength"] = self._effective_strength(r, t)
            out.append(item)
        return out

    def decay(self, iid: int, now: float | None = None) -> int:
        """Плавное недельное затухание нетронутых > 7 дней тегов к полу 0.10 и чистка шума."""
        t = self._now(now)
        rows = self.store.all("SELECT * FROM affective_tags WHERE instance_id=?", iid)
        if not rows:
            return 0

        prev_decay = self._last_decay.get(iid, 0.0)
        affected = 0
        to_delete: list[int] = []

        for r in rows:
            rid = int(r["id"])
            old_s = _clamp(r.get("strength"), 0.0, 1.0, 0.5)
            upd = float(r.get("updated") or 0.0)
            hits = int(r.get("hits") or 1)
            val = _clamp(r.get("valence"), -1.0, 1.0, 0.0)

            # Очистка околонулевого шума.
            if old_s < PRUNE_STRENGTH:
                to_delete.append(rid)
                continue
            if upd > 0.0 and (t - upd) > 2.0 * DECAY_GRACE_SEC and old_s <= 0.11 and abs(val) < 0.05 and hits <= 1:
                to_delete.append(rid)
                continue

            if upd <= 0.0 or old_s <= DECAY_FLOOR:
                continue
            grace_end = upd + DECAY_GRACE_SEC
            if t <= grace_end:
                continue
            eff_from = max(grace_end, prev_decay)
            if t <= eff_from:
                continue

            weeks = (t - eff_from) / DECAY_GRACE_SEC
            new_s = round(max(DECAY_FLOOR, DECAY_FLOOR + (old_s - DECAY_FLOOR) * (DECAY_WEEK_FACTOR ** weeks)), 4)
            if new_s < old_s - 1e-5:
                self.store.run(
                    "UPDATE affective_tags SET strength=? WHERE id=? AND instance_id=?",
                    new_s, rid, iid,
                )
                affected += 1

        if to_delete:
            marks = ",".join("?" * len(to_delete))
            cur = self.store.db.execute(
                f"DELETE FROM affective_tags WHERE instance_id=? AND id IN ({marks})",
                (iid, *to_delete),
            )
            affected += max(0, cur.rowcount)

        self._last_decay[iid] = max(prev_decay, t)
        return affected

    def render_prompt(
        self,
        iid: int | Sequence[dict[str, Any]] | None = None,
        query: str | int = "",
        now: float | None = None,
        max_chars: int | None = None,
        *,
        triggered_markers: Sequence[dict[str, Any]] | None = None,
    ) -> str:
        """Компактный блок эмоциональных откликов.

        Поддерживает оба вызова:
        - `render_prompt(triggered_markers, max_chars=220)` (по готовому списку маркеров)
        - `render_prompt(iid, query="", now=None, max_chars=260)` (AffectiveMemoryProto)
        """
        markers: list[dict[str, Any]] = []
        if triggered_markers is not None:
            markers = [dict(m) for m in triggered_markers if isinstance(m, dict)]
            budget = 220 if max_chars is None else int(max_chars)
        elif isinstance(iid, int) and not isinstance(iid, bool):
            q_str = str(query or "")
            budget = 260 if max_chars is None else int(max_chars)
            if q_str.strip():
                markers = self.react_to_text(iid, q_str, sim=None, now=now)
            else:
                markers = [
                    m for m in self.top(iid, limit=4, now=now)
                    if float(m.get("effective_strength", m.get("strength", 0.0))) >= TRIGGER_MIN_STRENGTH
                ]
        elif isinstance(iid, Sequence) and not isinstance(iid, (str, bytes)):
            markers = [dict(m) for m in iid if isinstance(m, dict)]
            if max_chars is not None:
                budget = int(max_chars)
            elif isinstance(query, int) and not isinstance(query, bool):
                budget = int(query)
            else:
                budget = 220
        else:
            return ""

        budget = max(0, int(budget))
        if budget < 30 or not markers:
            return ""

        parts: list[str] = []
        for m in markers[:3]:
            lbl = _clean_text(m.get("label") or m.get("target_key") or "", 40)
            if not lbl:
                continue
            tone = _valence_word(_clamp(m.get("valence"), -1.0, 1.0, 0.0))
            note = _clean_text(m.get("note") or "", 50)
            chunk = f"«{lbl}» — {tone}" + (f" ({note})" if note else "")
            parts.append(chunk)

        if not parts:
            return ""

        prefix = "ЭМОЦИОНАЛЬНЫЙ ОТКЛИК (внутреннее чувство, не пересказывай в лоб): "
        text = prefix + "; ".join(parts) + "."
        if len(text) > budget:
            text = text[: budget - 1].rstrip(" ;,.") + "…"
        return text

    def list_all(self, iid: int, limit: int = 30) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        return self.store.all(
            "SELECT * FROM affective_tags WHERE instance_id=? "
            "ORDER BY strength DESC, hits DESC, updated DESC, id DESC LIMIT ?",
            iid, lim,
        )

    def delete(self, iid: int, tag_id: int) -> bool:
        cur = self.store.db.execute(
            "DELETE FROM affective_tags WHERE id=? AND instance_id=?",
            (tag_id, iid),
        )
        return cur.rowcount > 0
