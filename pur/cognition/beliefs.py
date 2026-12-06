"""BeliefStore: хранилище процедурных убеждений и усвоенных уроков.

Поддерживает строгие структурные инварианты (совместимые с `pur/audit.py`):
- уверенность жёстко ограничена диапазоном [0.05, 0.98];
- среди активных правил одного инстанса нет дублей по нормализованному тексту;
- при замене старое правило получает `status='revised'` и `replaced_by=new_id`,
  а у активного правила `replaced_by` всегда `NULL`.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any

from ..repeats import content as content_stems, jaccard, norm as norm_text

log = logging.getLogger("cognition.beliefs")

CONF_MIN = 0.05
CONF_MAX = 0.98
ARCHIVE_THRESHOLD = 0.10
NEAR_DUP_JACCARD = 0.75
VALID_STATUSES = frozenset({"active", "revised", "archived"})
DOMAIN_RE = re.compile(r"[^a-z0-9_-]")


def clamp_confidence(val: Any) -> float:
    try:
        if isinstance(val, bool) or val is None:
            raise ValueError("invalid confidence")
        return max(CONF_MIN, min(CONF_MAX, float(val)))
    except (TypeError, ValueError):
        return 0.6


def normalize_rule(rule: str) -> str:
    return norm_text(rule or "")


def _clean_domain(domain: str | None) -> str:
    d = DOMAIN_RE.sub("", str(domain or "general").strip().lower())[:32]
    return d or "general"


def _clean_rule(rule: str | None) -> str:
    return " ".join(str(rule or "").split()).strip()[:300]


class BeliefStore:
    def __init__(self, store: Any, clock: Any):
        self.store = store
        self.clock = clock

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def _find_active_duplicate(
        self,
        iid: int,
        domain: str,
        rule: str,
        about_user_id: int | None,
        exclude_id: int | None = None,
    ) -> dict[str, Any] | None:
        nr = normalize_rule(rule)
        if not nr:
            return None
        rows = self.store.all(
            "SELECT * FROM beliefs WHERE instance_id=? AND status='active' ORDER BY id DESC",
            iid,
        )
        # 1. Точный нормализованный дубль по всему инстансу (гарантирует отсутствие дублей для Audit).
        for r in rows:
            if exclude_id is not None and r["id"] == exclude_id:
                continue
            if normalize_rule(r["rule"]) == nr:
                return r
        # 2. Близкий смысловой дубль по основам слов в том же домене и для того же пользователя.
        toks = content_stems(rule)
        if len(toks) >= 4:
            for r in rows:
                if exclude_id is not None and r["id"] == exclude_id:
                    continue
                if r["domain"] != domain or r["about_user_id"] != about_user_id:
                    continue
                other = content_stems(r["rule"])
                if len(other) >= 4 and jaccard(toks, other) >= NEAR_DUP_JACCARD:
                    return r
        return None

    def add_or_reinforce(
        self,
        iid: int,
        domain: str,
        rule: str,
        confidence: float = 0.6,
        about_user_id: int | None = None,
        now: float | None = None,
    ) -> int:
        clean = _clean_rule(rule)
        if not clean:
            return 0
        dom = _clean_domain(domain)
        conf = clamp_confidence(confidence)
        t = self._now(now)

        existing = self._find_active_duplicate(iid, dom, clean, about_user_id)
        if existing is not None:
            old_conf = float(existing["confidence"])
            if conf > old_conf:
                boost = max(0.06, (conf - old_conf) * 0.5)
            else:
                boost = 0.06
            new_conf = clamp_confidence(old_conf + boost)
            new_ev = int(existing["evidence"] or 1) + 1
            self.store.run(
                "UPDATE beliefs SET confidence=?, evidence=?, updated=? WHERE id=? AND instance_id=?",
                new_conf, new_ev, t, existing["id"], iid,
            )
            return int(existing["id"])

        bid = self.store.run(
            "INSERT INTO beliefs("
            "instance_id, domain, about_user_id, rule, confidence, evidence, errors, status, replaced_by, "
            "created, updated, last_used"
            ") VALUES(?,?,?,?,?,?,0,'active',NULL,?,?,0)",
            iid, dom, about_user_id, clean, conf, 1, t, t,
        )
        return int(bid)

    def contradict(
        self,
        iid: int,
        belief_id: int,
        delta: float = 0.15,
        replacement_rule: str | None = None,
        now: float | None = None,
    ) -> int | None:
        row = self.store.one(
            "SELECT * FROM beliefs WHERE id=? AND instance_id=?",
            belief_id, iid,
        )
        if not row:
            return None
        t = self._now(now)
        d = max(0.0, float(delta))
        raw_conf = float(row["confidence"]) - d
        new_conf = clamp_confidence(raw_conf)
        new_errors = int(row["errors"] or 0) + 1

        rep = _clean_rule(replacement_rule)
        if rep and normalize_rule(rep) != normalize_rule(row["rule"]):
            # Сначала переводим старое правило в revised, чтобы дедупликация не сработала на него же.
            self.store.run(
                "UPDATE beliefs SET confidence=?, errors=?, status='revised', updated=? "
                "WHERE id=? AND instance_id=?",
                new_conf, new_errors, t, belief_id, iid,
            )
            new_id = self.add_or_reinforce(
                iid,
                row["domain"],
                rep,
                confidence=max(0.55, float(row["confidence"])),
                about_user_id=row["about_user_id"],
                now=t,
            )
            if new_id and new_id != belief_id:
                self.store.run(
                    "UPDATE beliefs SET replaced_by=?, updated=? WHERE id=? AND instance_id=?",
                    new_id, t, belief_id, iid,
                )
                return new_id
            return int(belief_id)

        new_status = "archived" if raw_conf <= ARCHIVE_THRESHOLD else row["status"]
        self.store.run(
            "UPDATE beliefs SET confidence=?, errors=?, status=?, updated=? WHERE id=? AND instance_id=?",
            new_conf, new_errors, new_status, t, belief_id, iid,
        )
        return int(belief_id)

    def set_confidence(
        self,
        iid: int,
        belief_id: int,
        confidence: float,
        status: str | None = None,
        now: float | None = None,
    ) -> bool:
        row = self.store.one(
            "SELECT * FROM beliefs WHERE id=? AND instance_id=?",
            belief_id, iid,
        )
        if not row:
            return False
        t = self._now(now)
        new_conf = clamp_confidence(confidence)
        new_status = row["status"]
        replaced_by = row["replaced_by"]

        if status is not None:
            st = str(status).strip().lower()
            if st not in VALID_STATUSES:
                return False
            if st == "active":
                # Гарантия инварианта: активное правило не имеет replaced_by и не дублирует другое активное.
                dup = self._find_active_duplicate(
                    iid, row["domain"], row["rule"], row["about_user_id"], exclude_id=belief_id
                )
                if dup is not None:
                    return False
                replaced_by = None
            new_status = st

        self.store.run(
            "UPDATE beliefs SET confidence=?, status=?, replaced_by=?, updated=? WHERE id=? AND instance_id=?",
            new_conf, new_status, replaced_by, t, belief_id, iid,
        )
        return True

    def delete(self, iid: int, belief_id: int) -> bool:
        cur = self.store.db.execute(
            "DELETE FROM beliefs WHERE id=? AND instance_id=?",
            (belief_id, iid),
        )
        return cur.rowcount > 0

    def top_for(
        self,
        iid: int,
        domains: Sequence[str] | None = None,
        limit: int = 6,
    ) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        if domains:
            if isinstance(domains, str):
                doms = [_clean_domain(domains)]
            else:
                doms = [_clean_domain(d) for d in domains if d]
            if doms:
                marks = ",".join("?" * len(doms))
                return self.store.all(
                    f"SELECT * FROM beliefs WHERE instance_id=? AND status='active' AND replaced_by IS NULL "
                    f"AND domain IN ({marks}) ORDER BY confidence DESC, evidence DESC, updated DESC LIMIT ?",
                    iid, *doms, lim,
                )
        return self.store.all(
            "SELECT * FROM beliefs WHERE instance_id=? AND status='active' AND replaced_by IS NULL "
            "ORDER BY confidence DESC, evidence DESC, updated DESC LIMIT ?",
            iid, lim,
        )

    def list_all(
        self,
        iid: int,
        domain: str | None = None,
        include_inactive: bool = False,
        limit: int = 60,
    ) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        conds = ["instance_id=?"]
        args: list[Any] = [iid]
        if not include_inactive:
            conds.append("status='active'")
        if domain:
            conds.append("domain=?")
            args.append(_clean_domain(domain))
        where = " AND ".join(conds)
        return self.store.all(
            f"SELECT * FROM beliefs WHERE {where} "
            "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'revised' THEN 1 ELSE 2 END, "
            "confidence DESC, updated DESC LIMIT ?",
            *args, lim,
        )

    def touch_used(self, iid: int, belief_ids: Sequence[int], now: float | None = None) -> None:
        ids = [int(x) for x in (belief_ids or []) if x is not None]
        if not ids:
            return
        t = self._now(now)
        marks = ",".join("?" * len(ids))
        self.store.run(
            f"UPDATE beliefs SET last_used=? WHERE instance_id=? AND id IN ({marks})",
            t, iid, *ids,
        )
