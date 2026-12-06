"""Global Workspace (рабочая память): ограниченный буфер текущего фокуса внимания Пур.

Хранит текущие мысли, активные цели, расхождения ожиданий и заметки любопытства в таблице
`workspace_items`, плавно затухает по времени и форматирует компактный блок для `Mind.system_prompt()`
с жёстким лимитом <= 700 символов и явным разделением планов и фактов.
"""
from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("cognition.workspace")

MAX_PROMPT_CHARS = 700
DEFAULT_LIMIT = 6
MAX_ITEMS_PER_INSTANCE = 24
HALF_LIFE_SEC = 6.0 * 3600.0
MIN_SALIENCE = 0.08
DEFAULT_TTL_SEC = 8.0 * 3600.0

SLOT_TTLS: dict[str, float] = {
    "thought": 6.0 * 3600.0,
    "goal": 12.0 * 3600.0,
    "error": 8.0 * 3600.0,
    "prediction_error": 8.0 * 3600.0,
    "uncertainty": 3.0 * 3600.0,
    "curiosity": 12.0 * 3600.0,
    "plan": 4.0 * 3600.0,
    "mc": 4.0 * 3600.0,
    "mood": 4.0 * 3600.0,
}

SLOT_LABELS: dict[str, str] = {
    "thought": "мысль",
    "goal": "цель",
    "error": "неожиданность",
    "prediction_error": "неожиданность",
    "uncertainty": "сомнение",
    "curiosity": "интерес",
    "plan": "план",
    "mc": "майнкрафт",
    "mood": "настроение",
}

PROMPT_HEADER = (
    "ВНУТРЕННИЙ ФОКУС (твои текущие мысли и планы — это ещё НЕ свершившиеся события, "
    "не выдавай планы за прошлое):"
)


def _clamp_salience(val: Any) -> float:
    try:
        return max(0.0, min(1.0, float(val)))
    except (TypeError, ValueError):
        return 0.5


def _decayed(salience: float, dt: float) -> float:
    if dt <= 0:
        return salience
    return salience * (0.5 ** (dt / HALF_LIFE_SEC))


def _format_line(slot: str, content: str) -> str:
    label = SLOT_LABELS.get(slot, slot)
    return f"- [{label}] {content}"


class GlobalWorkspace:
    def __init__(self, store: Any, clock: Any):
        self.store = store
        self.clock = clock

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def put(
        self,
        iid: int,
        slot: str,
        key: str,
        content: str,
        salience: float,
        ttl_sec: float | None = None,
        now: float | None = None,
    ) -> int:
        slot_s = str(slot or "focus").strip().lower()[:40] or "focus"
        key_s = str(key or "main").strip()[:80] or "main"
        text = " ".join(str(content or "").split()).strip()[:240]
        if not text:
            self.remove(iid, slot_s, key_s)
            return 0
        t = self._now(now)
        sal = _clamp_salience(salience)
        ttl = SLOT_TTLS.get(slot_s, DEFAULT_TTL_SEC) if ttl_sec is None else float(ttl_sec)
        expires_at = t + ttl
        self.store.run(
            "INSERT INTO workspace_items(instance_id, slot, key, content, salience, expires_at, updated_ts) "
            "VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(instance_id, slot, key) DO UPDATE SET "
            "content=excluded.content, salience=excluded.salience, "
            "expires_at=excluded.expires_at, updated_ts=excluded.updated_ts",
            iid, slot_s, key_s, text, sal, expires_at, t,
        )
        rid = self.store.val(
            "SELECT id FROM workspace_items WHERE instance_id=? AND slot=? AND key=?",
            iid, slot_s, key_s,
        )
        return int(rid or 0)

    def remove(self, iid: int, slot: str, key: str) -> bool:
        cur = self.store.db.execute(
            "DELETE FROM workspace_items WHERE instance_id=? AND slot=? AND key=?",
            (iid, str(slot or "").strip().lower(), str(key or "").strip()),
        )
        return cur.rowcount > 0

    def decay_and_prune(self, iid: int, now: float | None = None) -> int:
        t = self._now(now)
        pruned = 0
        cur = self.store.db.execute(
            "DELETE FROM workspace_items WHERE instance_id=? AND expires_at IS NOT NULL AND expires_at<=?",
            (iid, t),
        )
        pruned += max(0, cur.rowcount)

        rows = self.store.all(
            "SELECT id, salience, updated_ts FROM workspace_items WHERE instance_id=?",
            iid,
        )
        to_delete: list[int] = []
        survivors: list[tuple[float, float, int]] = []
        for r in rows:
            dt = max(0.0, t - float(r["updated_ts"]))
            new_sal = _decayed(float(r["salience"]), dt)
            if new_sal < MIN_SALIENCE:
                to_delete.append(int(r["id"]))
            else:
                if dt > 0:
                    self.store.run(
                        "UPDATE workspace_items SET salience=?, updated_ts=? WHERE id=?",
                        new_sal, t, r["id"],
                    )
                survivors.append((new_sal, t if dt > 0 else float(r["updated_ts"]), int(r["id"])))

        if len(survivors) > MAX_ITEMS_PER_INSTANCE:
            survivors.sort(key=lambda x: (-x[0], -x[1], -x[2]))
            to_delete.extend(x[2] for x in survivors[MAX_ITEMS_PER_INSTANCE:])

        if to_delete:
            marks = ",".join("?" * len(to_delete))
            cur2 = self.store.db.execute(
                f"DELETE FROM workspace_items WHERE instance_id=? AND id IN ({marks})",
                (iid, *to_delete),
            )
            pruned += max(0, cur2.rowcount)
        return pruned

    def _active_rows(self, iid: int, t: float) -> list[dict[str, Any]]:
        rows = self.store.all(
            "SELECT id, instance_id, slot, key, content, salience, expires_at, updated_ts "
            "FROM workspace_items WHERE instance_id=? AND (expires_at IS NULL OR expires_at>?)",
            iid, t,
        )
        scored: list[dict[str, Any]] = []
        for r in rows:
            dt = max(0.0, t - float(r["updated_ts"]))
            eff = _decayed(float(r["salience"]), dt)
            if eff < MIN_SALIENCE:
                continue
            item = dict(r)
            item["effective_salience"] = round(eff, 4)
            scored.append(item)
        scored.sort(key=lambda x: (-x["effective_salience"], -float(x["updated_ts"]), -int(x["id"])))
        return scored

    def top(
        self,
        iid: int,
        limit: int = DEFAULT_LIMIT,
        max_chars: int = MAX_PROMPT_CHARS,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        t = self._now(now)
        lim = max(0, int(limit))
        budget = max(0, int(max_chars))
        if lim == 0 or budget == 0:
            return []
        rows = self._active_rows(iid, t)
        out: list[dict[str, Any]] = []
        used = 0
        for r in rows:
            if len(out) >= lim:
                break
            line = _format_line(r["slot"], r["content"])
            add_len = len(line) + (1 if out else 0)
            if used + add_len <= budget:
                out.append(r)
                used += add_len
                continue
            # Если остался заметный запас (или список ещё пуст), аккуратно подрезаем содержимое.
            prefix = _format_line(r["slot"], "")
            sep = 1 if out else 0
            avail = budget - used - sep - len(prefix)
            if avail >= 24 or (not out and avail >= 8):
                trimmed = r["content"][: max(1, avail - 1)].rstrip() + "…"
                item = dict(r, content=trimmed)
                out.append(item)
                used += sep + len(prefix) + len(trimmed)
            break
        return out

    def render_prompt(self, iid: int, now: float | None = None) -> str:
        t = self._now(now)
        body_budget = MAX_PROMPT_CHARS - len(PROMPT_HEADER) - 1
        items = self.top(iid, limit=DEFAULT_LIMIT, max_chars=body_budget, now=t)
        if not items:
            return ""
        lines = [_format_line(it["slot"], it["content"]) for it in items]
        text = PROMPT_HEADER + "\n" + "\n".join(lines)
        if len(text) > MAX_PROMPT_CHARS:
            text = text[: MAX_PROMPT_CHARS - 1].rstrip() + "…"
        return text

    def snapshot(self, iid: int, now: float | None = None) -> list[dict[str, Any]]:
        t = self._now(now)
        out: list[dict[str, Any]] = []
        for r in self._active_rows(iid, t):
            out.append({
                "id": r["id"],
                "slot": r["slot"],
                "key": r["key"],
                "content": r["content"],
                "salience": round(float(r["salience"]), 3),
                "effective_salience": round(float(r["effective_salience"]), 3),
                "expires_at": r["expires_at"],
                "updated_ts": r["updated_ts"],
            })
        return out
