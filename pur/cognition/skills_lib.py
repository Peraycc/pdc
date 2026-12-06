"""SkillLibrary: библиотека процедурных навыков и рабочих приёмов (playbooks) Пур.

Позволяет извлекать повторяемые последовательности шагов из успешного опыта (например,
трасс `McGoalExecutor`), оценивать надёжность по байесовской формуле `(s + 1) / (s + f + 3)`
в диапазоне `[0.05, 0.98]`, эволюционировать провалившиеся приёмы в новую версию
(`version + 1`, `parent_skill_id = old_id`, старая помечается `superseded`) и подбирать
лучшие приёмы по основам слов и мастерству для планировщика или диалога.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from typing import Any

from ..repeats import content as content_stems, jaccard, norm as norm_text, words as text_words

log = logging.getLogger("cognition.skills_lib")

MASTERY_MIN = 0.05
MASTERY_MAX = 0.98
MATCH_MIN_MASTERY = 0.25
MAX_STEPS = 20
DOMAIN_RE = re.compile(r"[^a-z0-9_-]")


def bayesian_mastery(success_count: int, fail_count: int) -> float:
    """Байесовская оценка мастерства навыка `(s + 1) / (s + f + 3)` с клампом `[0.05, 0.98]`."""
    s = max(0, int(success_count or 0))
    f = max(0, int(fail_count or 0))
    raw = (s + 1.0) / (s + f + 3.0)
    return round(max(MASTERY_MIN, min(MASTERY_MAX, raw)), 4)


def _clean_domain(domain: str | None) -> str:
    d = DOMAIN_RE.sub("", str(domain or "general").strip().lower())[:32]
    return d or "general"


def _clean_text(text: str | None, limit: int = 240) -> str:
    return " ".join(str(text or "").split()).strip()[:limit]


def _norm_name(name: str | None) -> str:
    n = norm_text(name or "")
    if n:
        return n[:120]
    return " ".join(str(name or "").strip().lower().split())[:120]


def _clean_steps(raw: Any) -> list[Any]:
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

    out: list[Any] = []
    for it in items:
        if isinstance(it, dict):
            cleaned: dict[str, Any] = {}
            for k, v in it.items():
                ks = str(k).strip()[:40]
                if not ks:
                    continue
                if isinstance(v, (dict, list, int, float, bool)) or v is None:
                    cleaned[ks] = v
                else:
                    cleaned[ks] = _clean_text(str(v), 160)
            if cleaned:
                out.append(cleaned)
        elif isinstance(it, str):
            c = _clean_text(it, 180)
            if c:
                out.append(c)
        if len(out) >= MAX_STEPS:
            break
    return out


def _format_step_compact(step: Any) -> str:
    if isinstance(step, str):
        return step[:70]
    if isinstance(step, dict):
        sk = str(step.get("skill") or step.get("action") or step.get("cmd") or "").strip()
        params = step.get("params") if isinstance(step.get("params"), dict) else {}
        if sk:
            if params:
                kv = ", ".join(f"{k}={v}" for k, v in list(params.items())[:3])
                return f"{sk}({kv})"[:70]
            return sk[:70]
        txt = str(step.get("text") or step.get("summary") or "").strip()
        if txt:
            return txt[:70]
        return json.dumps(step, ensure_ascii=False)[:70]
    return str(step)[:70]


def _steps_text(steps: Sequence[Any]) -> str:
    parts: list[str] = []
    for s in steps:
        if isinstance(s, str):
            parts.append(s)
        elif isinstance(s, dict):
            for key in ("skill", "action", "cmd", "text", "summary"):
                if s.get(key):
                    parts.append(str(s[key]))
            params = s.get("params")
            if isinstance(params, dict):
                parts.extend(str(v) for v in params.values() if v is not None)
    return " ".join(parts)


class SkillLibrary:
    def __init__(self, store: Any, clock: Any):
        self.store = store
        self.clock = clock

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def _row_to_dict(self, row: dict[str, Any]) -> dict[str, Any]:
        d = dict(row)
        d["steps"] = _clean_steps(d.get("steps"))
        return d

    def _next_version(self, iid: int, domain: str, norm_name: str) -> int:
        mv = self.store.val(
            "SELECT MAX(version) FROM skills WHERE instance_id=? AND domain=? AND norm_name=?",
            iid, domain, norm_name,
        )
        return int(mv or 0) + 1

    def register(
        self,
        iid: int,
        domain: str,
        name: str,
        trigger_text: str,
        steps: Sequence[Any],
        success: bool = True,
        parent_skill_id: int | None = None,
        now: float | None = None,
    ) -> int:
        clean_name = _clean_text(name, 120)
        nn = _norm_name(clean_name)
        if not clean_name or not nn:
            return 0
        dom = _clean_domain(domain)
        trig = _clean_text(trigger_text, 240)
        clean_steps = _clean_steps(steps)
        t = self._now(now)

        if parent_skill_id is None:
            existing = self.store.one(
                "SELECT * FROM skills WHERE instance_id=? AND domain=? AND norm_name=? "
                "AND status='active' ORDER BY version DESC LIMIT 1",
                iid, dom, nn,
            )
            if existing is not None:
                s = int(existing["success_count"] or 0) + (1 if success else 0)
                f = int(existing["fail_count"] or 0) + (0 if success else 1)
                m = bayesian_mastery(s, f)
                new_trig = trig or existing["trigger_text"]
                new_steps = clean_steps or _clean_steps(existing["steps"])
                self.store.run(
                    "UPDATE skills SET trigger_text=?, steps=?, success_count=?, fail_count=?, "
                    "mastery=?, updated=?, last_used=? WHERE id=? AND instance_id=?",
                    new_trig, json.dumps(new_steps, ensure_ascii=False),
                    s, f, m, t, t, existing["id"], iid,
                )
                return int(existing["id"])

        valid_parent: int | None = None
        if parent_skill_id is not None:
            exists = self.store.val(
                "SELECT id FROM skills WHERE id=? AND instance_id=?",
                int(parent_skill_id), iid,
            )
            if exists:
                valid_parent = int(parent_skill_id)

        version = self._next_version(iid, dom, nn)
        s = 1 if success else 0
        f = 0 if success else 1
        mastery = bayesian_mastery(s, f)

        sid = self.store.run(
            "INSERT INTO skills("
            "instance_id, domain, name, norm_name, trigger_text, steps, "
            "success_count, fail_count, mastery, version, status, parent_skill_id, "
            "created, updated, last_used"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,'active',?,?,?,?)",
            iid, dom, clean_name, nn, trig, json.dumps(clean_steps, ensure_ascii=False),
            s, f, mastery, version, valid_parent, t, t, t,
        )
        return int(sid)

    def record_outcome(
        self,
        iid: int,
        skill_id: int,
        ok: bool,
        improved_steps: Sequence[Any] | None = None,
        now: float | None = None,
    ) -> int:
        row = self.store.one(
            "SELECT * FROM skills WHERE id=? AND instance_id=?",
            skill_id, iid,
        )
        if row is None:
            return 0
        t = self._now(now)
        s = int(row["success_count"] or 0) + (1 if ok else 0)
        f = int(row["fail_count"] or 0) + (0 if ok else 1)
        m = bayesian_mastery(s, f)

        cleaned_improved = _clean_steps(improved_steps) if (not ok and improved_steps) else []
        if not ok and cleaned_improved:
            # Старую версию помечаем superseded и создаём эволюционировавшую version + 1.
            self.store.run(
                "UPDATE skills SET fail_count=?, mastery=?, status='superseded', updated=?, last_used=? "
                "WHERE id=? AND instance_id=?",
                f, m, t, t, skill_id, iid,
            )
            next_ver = self._next_version(iid, row["domain"], row["norm_name"])
            base_mastery = bayesian_mastery(0, 0)
            new_id = self.store.run(
                "INSERT INTO skills("
                "instance_id, domain, name, norm_name, trigger_text, steps, "
                "success_count, fail_count, mastery, version, status, parent_skill_id, "
                "created, updated, last_used"
                ") VALUES(?,?,?,?,?,?,0,0,?,?,'active',?,?,?,?)",
                iid, row["domain"], row["name"], row["norm_name"], row["trigger_text"],
                json.dumps(cleaned_improved, ensure_ascii=False),
                base_mastery, next_ver, int(skill_id), t, t, t,
            )
            return int(new_id)

        self.store.run(
            "UPDATE skills SET success_count=?, fail_count=?, mastery=?, updated=?, last_used=? "
            "WHERE id=? AND instance_id=?",
            s, f, m, t, t, skill_id, iid,
        )
        return int(skill_id)

    def _find_matching_active(self, iid: int, domain: str, goal_text: str) -> dict[str, Any] | None:
        nn = _norm_name(goal_text)
        rows = self.store.all(
            "SELECT * FROM skills WHERE instance_id=? AND domain=? AND status='active' ORDER BY version DESC",
            iid, domain,
        )
        for r in rows:
            if r["norm_name"] == nn:
                return r
        g_stems = content_stems(goal_text)
        if len(g_stems) >= 2:
            best: tuple[float, dict[str, Any]] | None = None
            for r in rows:
                cand_stems = content_stems(f"{r['name']} {r['trigger_text']}")
                if len(cand_stems) >= 2:
                    sim = jaccard(g_stems, cand_stems)
                    if sim >= 0.65 and (best is None or sim > best[0]):
                        best = (sim, r)
            if best is not None:
                return best[1]
        return None

    def distill_from_trace(
        self,
        iid: int,
        domain: str,
        goal_text: str,
        trace: list[dict[str, Any]],
        ok: bool,
        now: float | None = None,
    ) -> int | None:
        """Извлечь чистый переиспользуемый playbook из трассы шагов или обновить существующий навык."""
        goal = _clean_text(goal_text, 240)
        if not goal or not isinstance(trace, list):
            return None
        dom = _clean_domain(domain)
        t = self._now(now)

        clean_steps: list[dict[str, Any]] = []
        for item in trace:
            if not isinstance(item, dict):
                continue
            status = str(item.get("status") or "").strip().lower()
            if status in ("failed", "timeout", "cancelled", "error"):
                continue
            if item.get("ok") is False:
                continue
            skill_name = str(item.get("skill") or item.get("action") or item.get("cmd") or "").strip()
            if skill_name.lower() in ("plan", "(empty)"):
                continue
            params = item.get("params") if isinstance(item.get("params"), dict) else {}
            summary = _clean_text(item.get("summary") or item.get("text") or "", 100)
            if not skill_name and not summary:
                continue
            step_obj: dict[str, Any] = {}
            if skill_name:
                step_obj["skill"] = skill_name[:60]
            if params:
                step_obj["params"] = dict(params)
            if summary:
                step_obj["summary"] = summary
            clean_steps.append(step_obj)
            if len(clean_steps) >= MAX_STEPS:
                break

        existing = self._find_matching_active(iid, dom, goal)
        if existing is not None:
            sid = int(existing["id"])
            if ok and clean_steps and not _clean_steps(existing["steps"]):
                self.store.run(
                    "UPDATE skills SET steps=?, updated=? WHERE id=? AND instance_id=?",
                    json.dumps(clean_steps, ensure_ascii=False), t, sid, iid,
                )
            return self.record_outcome(iid, sid, ok=bool(ok), now=t)

        if not ok or not clean_steps:
            return None

        return self.register(
            iid, dom, name=goal[:100], trigger_text=goal, steps=clean_steps,
            success=True, now=t,
        )

    def match(
        self,
        iid: int,
        query: str,
        domain: str | None = None,
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        q_norm = _norm_name(query)
        q_stems = set(content_stems(query or ""))
        q_words = set(text_words(query or ""))
        if not q_norm and not q_stems and not q_words:
            return []

        if domain:
            rows = self.store.all(
                "SELECT * FROM skills WHERE instance_id=? AND status='active' AND domain=? AND mastery>=?",
                iid, _clean_domain(domain), MATCH_MIN_MASTERY,
            )
        else:
            rows = self.store.all(
                "SELECT * FROM skills WHERE instance_id=? AND status='active' AND mastery>=?",
                iid, MATCH_MIN_MASTERY,
            )

        scored: list[tuple[float, float, dict[str, Any]]] = []
        for r in rows:
            item = self._row_to_dict(r)
            full_text = f"{r['name']} {r['trigger_text']} {_steps_text(item['steps'])}"
            s_stems = set(content_stems(full_text))
            s_words = set(text_words(full_text))
            nn = r["norm_name"] or _norm_name(r["name"])

            rel = 0.0
            if nn and (nn == q_norm or nn in q_norm or (len(q_norm) >= 4 and q_norm in nn)):
                rel += 2.5
            if q_stems and s_stems:
                ov = len(q_stems & s_stems)
                if ov:
                    rel += 1.8 * ov / max(1, len(q_stems))
            if q_words and s_words:
                ow = len(q_words & s_words)
                if ow:
                    rel += 0.5 * ow / max(1, len(q_words))

            if rel > 0.0:
                mastery = float(r["mastery"] or 0.33)
                combined = rel * (0.55 + 0.45 * mastery)
                item["match_score"] = round(combined, 4)
                scored.append((combined, mastery, item))

        scored.sort(key=lambda x: (-x[0], -x[1], -int(x[2]["success_count"] or 0), -int(x[2]["id"])))
        return [x[2] for x in scored[:lim]]

    def render_for_planner(
        self,
        iid: int,
        query: str,
        domain: str = "mc",
        limit: int = 2,
    ) -> str:
        items = self.match(iid, query, domain=domain, limit=limit)
        if not items:
            return ""
        lines = ["ПРОВЕРЕННЫЕ ПРИЁМЫ (опыт прошлых задач):"]
        for sk in items:
            pct = int(round(float(sk["mastery"]) * 100))
            chain = " -> ".join(_format_step_compact(s) for s in (sk.get("steps") or [])[:5])
            line = f"- {sk['name']} (v{sk['version']}, {pct}%): {chain}" if chain else f"- {sk['name']} (v{sk['version']}, {pct}%)"
            lines.append(line[:200])
        return "\n".join(lines)[:460]

    def list_all(
        self,
        iid: int,
        domain: str | None = None,
        limit: int = 40,
    ) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        if domain:
            rows = self.store.all(
                "SELECT * FROM skills WHERE instance_id=? AND domain=? "
                "ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, mastery DESC, updated DESC, id DESC LIMIT ?",
                iid, _clean_domain(domain), lim,
            )
        else:
            rows = self.store.all(
                "SELECT * FROM skills WHERE instance_id=? "
                "ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, mastery DESC, updated DESC, id DESC LIMIT ?",
                iid, lim,
            )
        return [self._row_to_dict(r) for r in rows]

    def delete(self, iid: int, skill_id: int) -> bool:
        cur = self.store.db.execute(
            "DELETE FROM skills WHERE id=? AND instance_id=?",
            (skill_id, iid),
        )
        return cur.rowcount > 0
