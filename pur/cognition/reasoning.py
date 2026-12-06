"""ReasoningEngine: проверяемые гипотезы и кросс-доменный перенос по аналогиям.

Поддерживает:
- жизненный цикл гипотез (`propose` с дедупликацией и жёстким лимитом <= 8 открытых гипотез
  на инстанс, при превышении самые старые низкоуверенные автоматически истекают);
- байесовскую переоценку (`evaluate`):
  - подтверждённая гипотеза (`confidence >= 0.8` или `evidence_for >= 2 and evidence_against == 0`)
    переходит в `status='confirmed'` и автоматически повышается до убеждения в `BeliefStore`;
  - опровергнутая гипотеза (`confidence <= 0.2` или `evidence_against >= 2`)
    переходит в `status='refuted'` и фиксирует `prediction_error` через `Metacognition`;
- поиск структурных аналогий (`find_analogies`) по графу `concept_links`
  (`analogous|causes|requires`) и по кросс-доменному смысловому сходству понятий.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from ..repeats import content as content_stems, jaccard, norm as norm_text, words as text_words

log = logging.getLogger("cognition.reasoning")

MAX_OPEN_HYPOTHESES = 8
CONF_MIN = 0.05
CONF_MAX = 0.98
CONFIRM_THRESHOLD = 0.80
REFUTE_THRESHOLD = 0.20
NEAR_DUP_JACCARD = 0.72
ANALOGY_RELATIONS = ("analogous", "causes", "requires")
VALID_STATUSES = frozenset({"open", "confirmed", "refuted", "expired"})
DOMAIN_RE = re.compile(r"[^a-z0-9_-]")


def _clean_domain(domain: str | None) -> str:
    d = DOMAIN_RE.sub("", str(domain or "general").strip().lower())[:32]
    return d or "general"


def _clean_text(text: str | None, limit: int = 300) -> str:
    return " ".join(str(text or "").split()).strip()[:limit]


def _clamp_conf(val: Any, default: float = 0.5) -> float:
    try:
        if isinstance(val, bool) or val is None:
            raise ValueError("invalid confidence")
        return max(CONF_MIN, min(CONF_MAX, float(val)))
    except (TypeError, ValueError):
        return default


def _bayes_shift(prior: float, confirmed: bool) -> float:
    """Байесовское обновление вероятности гипотезы по отношению правдоподобия."""
    p = max(0.05, min(0.95, float(prior)))
    lr = 2.6 if confirmed else 0.36
    post = (p * lr) / (p * lr + (1.0 - p))
    return round(max(CONF_MIN, min(CONF_MAX, post)), 4)


class ReasoningEngine:
    def __init__(
        self,
        store: Any,
        clock: Any,
        beliefs: Any = None,
        metacog: Any = None,
    ):
        self.store = store
        self.clock = clock
        self.beliefs = beliefs
        self.metacog = metacog

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def _enforce_open_cap(self, iid: int, max_allowed: int, t: float) -> int:
        rows = self.store.all(
            "SELECT id FROM hypotheses WHERE instance_id=? AND status='open' "
            "ORDER BY confidence ASC, updated ASC, id ASC",
            iid,
        )
        excess = len(rows) - max_allowed
        if excess <= 0:
            return 0
        to_expire = [int(r["id"]) for r in rows[:excess]]
        marks = ",".join("?" * len(to_expire))
        self.store.run(
            f"UPDATE hypotheses SET status='expired', updated=? "
            f"WHERE instance_id=? AND id IN ({marks})",
            t, iid, *to_expire,
        )
        return len(to_expire)

    def _find_open_duplicate(self, iid: int, domain: str, statement: str) -> dict[str, Any] | None:
        ns = norm_text(statement)
        if not ns:
            return None
        rows = self.store.all(
            "SELECT * FROM hypotheses WHERE instance_id=? AND status='open' ORDER BY id DESC",
            iid,
        )
        for r in rows:
            if norm_text(r["statement"]) == ns:
                return r
        stems = content_stems(statement)
        if len(stems) >= 3:
            for r in rows:
                if r["domain"] != domain:
                    continue
                other = content_stems(r["statement"])
                if len(other) >= 3 and jaccard(stems, other) >= NEAR_DUP_JACCARD:
                    return r
        return None

    def propose(
        self,
        iid: int,
        domain: str,
        statement: str,
        prediction: str = "",
        confidence: float = 0.5,
        concept_id: int | None = None,
        now: float | None = None,
    ) -> int:
        clean_stmt = _clean_text(statement, 300)
        if not clean_stmt:
            return 0
        dom = _clean_domain(domain)
        clean_pred = _clean_text(prediction, 240)
        conf = _clamp_conf(confidence, 0.5)
        t = self._now(now)

        valid_concept: int | None = None
        if concept_id is not None:
            exists = self.store.val(
                "SELECT id FROM concepts WHERE id=? AND instance_id=?",
                int(concept_id), iid,
            )
            if exists:
                valid_concept = int(concept_id)

        existing = self._find_open_duplicate(iid, dom, clean_stmt)
        if existing is not None:
            new_pred = clean_pred or existing["prediction"]
            new_cid = valid_concept if valid_concept is not None else existing["concept_id"]
            blended_conf = round(_clamp_conf((float(existing["confidence"]) + conf) * 0.5), 4)
            self.store.run(
                "UPDATE hypotheses SET prediction=?, confidence=?, concept_id=?, updated=? "
                "WHERE id=? AND instance_id=?",
                new_pred, blended_conf, new_cid, t, existing["id"], iid,
            )
            return int(existing["id"])

        self._enforce_open_cap(iid, MAX_OPEN_HYPOTHESES - 1, t)
        hid = self.store.run(
            "INSERT INTO hypotheses("
            "instance_id, domain, statement, prediction, confidence, status, "
            "evidence_for, evidence_against, concept_id, created, updated"
            ") VALUES(?,?,?,?,?,'open',0,0,?,?,?)",
            iid, dom, clean_stmt, clean_pred, conf, valid_concept, t, t,
        )
        return int(hid)

    def evaluate(
        self,
        iid: int,
        hyp_id: int,
        confirmed: bool,
        actual_note: str = "",
        beliefs: Any = None,
        metacog: Any = None,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        row = self.store.one(
            "SELECT * FROM hypotheses WHERE id=? AND instance_id=?",
            hyp_id, iid,
        )
        if row is None:
            return None
        t = self._now(now)
        old_status = str(row["status"] or "open")
        old_conf = float(row["confidence"] if row["confidence"] is not None else 0.5)
        ev_for = int(row["evidence_for"] or 0) + (1 if confirmed else 0)
        ev_against = int(row["evidence_against"] or 0) + (0 if confirmed else 1)
        new_conf = _bayes_shift(old_conf, bool(confirmed))

        new_status = old_status
        promoted_belief_id: int | None = None
        prediction_error_id: int | None = None

        if confirmed and (new_conf >= CONFIRM_THRESHOLD or (ev_for >= 2 and ev_against == 0)):
            new_status = "confirmed"
            new_conf = max(new_conf, CONFIRM_THRESHOLD)
            bs = beliefs if beliefs is not None else self.beliefs
            if bs is not None and old_status != "confirmed":
                promoted_belief_id = bs.add_or_reinforce(
                    iid,
                    row["domain"],
                    row["statement"],
                    confidence=min(0.92, new_conf),
                    now=t,
                ) or None
        elif (not confirmed) and (new_conf <= REFUTE_THRESHOLD or ev_against >= 2):
            new_status = "refuted"
            new_conf = min(new_conf, REFUTE_THRESHOLD)
            mc = metacog if metacog is not None else self.metacog
            if mc is not None and old_status != "refuted":
                expected_txt = str(row["prediction"] or row["statement"]).strip()[:240]
                actual_txt = _clean_text(actual_note, 240) or f"гипотеза опровергнута: {row['statement'][:140]}"
                surprise = round(max(0.60, min(0.95, 0.50 + old_conf * 0.45)), 3)
                prediction_error_id = mc.record_error(
                    iid,
                    row["domain"],
                    expected_txt,
                    actual_txt,
                    surprise=surprise,
                    now=t,
                ) or None

        self.store.run(
            "UPDATE hypotheses SET confidence=?, status=?, evidence_for=?, evidence_against=?, updated=? "
            "WHERE id=? AND instance_id=?",
            round(new_conf, 4), new_status, ev_for, ev_against, t, hyp_id, iid,
        )

        out = dict(row)
        out.update(
            confidence=round(new_conf, 4),
            status=new_status,
            evidence_for=ev_for,
            evidence_against=ev_against,
            updated=t,
            promoted_belief_id=promoted_belief_id,
            prediction_error_id=prediction_error_id,
        )
        return out

    def find_analogies(
        self,
        iid: int,
        query: str,
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        """Найти структурные аналогии через `concept_links` и кросс-доменное сходство понятий."""
        lim = max(0, int(limit))
        if lim == 0:
            return []
        q_norm = norm_text(query or "")
        q_stems = set(content_stems(query or ""))
        q_words = set(text_words(query or ""))
        if not q_norm and not q_stems and not q_words:
            return []

        concepts = self.store.all("SELECT * FROM concepts WHERE instance_id=?", iid)
        if not concepts:
            return []
        by_id = {int(c["id"]): c for c in concepts}
        stems_by_id = {
            int(c["id"]): set(content_stems(f"{c['name']} {c['summary']} {c['gaps']}"))
            for c in concepts
        }

        # 1. Находим стартовые понятия, релевантные запросу.
        seeds: list[tuple[float, dict[str, Any]]] = []
        for c in concepts:
            cid = int(c["id"])
            nn = c["norm_name"] or norm_text(c["name"])
            sc = 0.0
            if nn and (nn == q_norm or nn in q_norm or (len(q_norm) >= 4 and q_norm in nn)):
                sc += 3.0
            c_stems = stems_by_id[cid]
            if q_stems and c_stems:
                ov = len(q_stems & c_stems)
                if ov:
                    sc += 1.5 * ov / max(1, len(q_stems))
            if sc > 0.0:
                seeds.append((sc, c))
        seeds.sort(key=lambda x: (-x[0], -float(x[1]["mastery"] or 0.2)))
        top_seeds = [c for _, c in seeds[:4]]
        seed_ids = {int(c["id"]) for c in top_seeds}

        candidates: dict[tuple[int, int], dict[str, Any]] = {}
        rel_weights = {"analogous": 2.2, "causes": 1.4, "requires": 1.2}

        def _add_candidate(cand: dict[str, Any]) -> None:
            key = (int(cand["source_id"]), int(cand["target_id"]))
            prev = candidates.get(key)
            if prev is None or cand["score"] > prev["score"]:
                candidates[key] = cand

        # 2. Обход графа concept_links по relation IN ('analogous', 'causes', 'requires').
        if seed_ids:
            marks_rel = ",".join("?" * len(ANALOGY_RELATIONS))
            marks_seed = ",".join("?" * len(seed_ids))
            links = self.store.all(
                f"SELECT * FROM concept_links WHERE instance_id=? AND relation IN ({marks_rel}) "
                f"AND (src_id IN ({marks_seed}) OR dst_id IN ({marks_seed}))",
                iid, *ANALOGY_RELATIONS, *seed_ids, *seed_ids,
            )
            for ln in links:
                s_id, d_id = int(ln["src_id"]), int(ln["dst_id"])
                if s_id in seed_ids and d_id in by_id:
                    src_c, dst_c = by_id[s_id], by_id[d_id]
                elif d_id in seed_ids and s_id in by_id:
                    src_c, dst_c = by_id[d_id], by_id[s_id]
                else:
                    continue
                cross_bonus = 0.7 if src_c["domain"] != dst_c["domain"] else 0.0
                base_w = rel_weights.get(ln["relation"], 1.0)
                score = round(base_w * float(ln["strength"] or 0.6) + cross_bonus, 4)
                _add_candidate({
                    "source_id": int(src_c["id"]),
                    "source_name": src_c["name"],
                    "source_domain": src_c["domain"],
                    "target_id": int(dst_c["id"]),
                    "target_name": dst_c["name"],
                    "target_domain": dst_c["domain"],
                    "relation": ln["relation"],
                    "note": ln["note"] or f"связано ({ln['relation']})",
                    "score": score,
                    "kind": "graph",
                })

        # 3. Кросс-доменное смысловое сходство (перенос структуры из другого домена).
        for src_c in top_seeds:
            sid = int(src_c["id"])
            s_stems = stems_by_id[sid]
            if not s_stems:
                continue
            for other in concepts:
                oid = int(other["id"])
                if oid == sid or other["domain"] == src_c["domain"]:
                    continue
                o_stems = stems_by_id[oid]
                shared = s_stems & o_stems
                if not shared:
                    continue
                sim = jaccard(s_stems, o_stems)
                if len(shared) >= 2 or sim >= 0.15:
                    score = round(1.1 + sim * 2.0 + 0.15 * len(shared), 4)
                    _add_candidate({
                        "source_id": sid,
                        "source_name": src_c["name"],
                        "source_domain": src_c["domain"],
                        "target_id": oid,
                        "target_name": other["name"],
                        "target_domain": other["domain"],
                        "relation": "analogous",
                        "note": f"общая структура ({', '.join(sorted(shared)[:3])})",
                        "score": score,
                        "kind": "cross_domain",
                    })

        # Если прямых стартовых понятий не было, но запрос структурно перекликается с разными доменами:
        if not candidates and len(q_stems) >= 2:
            for other in concepts:
                oid = int(other["id"])
                o_stems = stems_by_id[oid]
                shared = q_stems & o_stems
                if len(shared) >= 2:
                    sim = jaccard(q_stems, o_stems)
                    _add_candidate({
                        "source_id": 0,
                        "source_name": _clean_text(query, 60),
                        "source_domain": "query",
                        "target_id": oid,
                        "target_name": other["name"],
                        "target_domain": other["domain"],
                        "relation": "analogous",
                        "note": f"перекликается по смыслу ({', '.join(sorted(shared)[:3])})",
                        "score": round(0.9 + sim * 1.8, 4),
                        "kind": "cross_domain",
                    })

        ranked = sorted(
            candidates.values(),
            key=lambda x: (-x["score"], x["target_id"]),
        )
        # Дедупликация по целевому понятию, чтобы не повторять одно и то же.
        out: list[dict[str, Any]] = []
        seen_targets: set[int] = set()
        for item in ranked:
            tid = int(item["target_id"])
            if tid in seen_targets:
                continue
            seen_targets.add(tid)
            out.append(item)
            if len(out) >= lim:
                break
        return out

    def render_prompt(self, iid: int, query: str, max_chars: int = 260) -> str:
        budget = max(0, int(max_chars))
        if budget < 40:
            return ""
        q_stems = set(content_stems(query or ""))
        open_hyps = self.store.all(
            "SELECT * FROM hypotheses WHERE instance_id=? AND status='open' "
            "ORDER BY confidence DESC, updated DESC LIMIT 8",
            iid,
        )
        matched_hyps: list[tuple[float, dict[str, Any]]] = []
        for h in open_hyps:
            h_stems = set(content_stems(f"{h['statement']} {h['prediction']}"))
            ov = len(q_stems & h_stems) if (q_stems and h_stems) else 0
            if ov > 0:
                matched_hyps.append((ov / max(1, len(q_stems)), h))
        matched_hyps.sort(key=lambda x: (-x[0], -float(x[1]["confidence"] or 0.5)))

        analogies = self.find_analogies(iid, query, limit=2)
        if not matched_hyps and not analogies:
            return ""

        header = "ГИПОТЕЗЫ И АНАЛОГИИ (проверяй на опыте, не выдавай за факт):"
        lines = [header]
        used = len(header)

        for _, h in matched_hyps[:2]:
            pct = int(round(float(h["confidence"] or 0.5) * 100))
            line = f"- гипотеза ({pct}%): {h['statement'][:90]}"
            if used + 1 + len(line) <= budget:
                lines.append(line)
                used += 1 + len(line)

        for an in analogies[:2]:
            note_part = f" ({an['note'][:45]})" if an.get("note") else ""
            line = f"- аналогия: {an['source_name']} <-> {an['target_name']}{note_part}"
            if used + 1 + len(line) <= budget:
                lines.append(line)
                used += 1 + len(line)

        if len(lines) <= 1:
            return ""
        text = "\n".join(lines)
        if len(text) > budget:
            text = text[: budget - 1].rstrip() + "…"
        return text

    def list_all(
        self,
        iid: int,
        status: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        if status and str(status).strip().lower() in VALID_STATUSES:
            st = str(status).strip().lower()
            return self.store.all(
                "SELECT * FROM hypotheses WHERE instance_id=? AND status=? "
                "ORDER BY updated DESC, id DESC LIMIT ?",
                iid, st, lim,
            )
        return self.store.all(
            "SELECT * FROM hypotheses WHERE instance_id=? "
            "ORDER BY CASE status WHEN 'open' THEN 0 WHEN 'confirmed' THEN 1 WHEN 'refuted' THEN 2 ELSE 3 END, "
            "updated DESC, id DESC LIMIT ?",
            iid, lim,
        )

    def delete(self, iid: int, hyp_id: int) -> bool:
        cur = self.store.db.execute(
            "DELETE FROM hypotheses WHERE id=? AND instance_id=?",
            (hyp_id, iid),
        )
        return cur.rowcount > 0
