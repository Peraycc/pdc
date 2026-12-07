"""EpistemicVigilance: эпистемическая бдительность, детектор противоречий и фактчекинг.

Хранит проверяемые утверждения и их происхождение в таблице `epistemic_claims`:
- карта базовой надёжности источников `SOURCE_RELIABILITY`:
  `sandbox_calc=0.95`, `verified_search=0.85`, `own_inference=0.55`, `user_claim=0.50`, `guess=0.30`;
- pure-Python детектор противоречий `detect_conflicts` / `detect_conflict` по основам Snowball:
  ловит смену полярности отрицаний (`не`/`нет`/`никогда`) на общих ключевых терминах
  и расхождения чисел для одного и того же субъекта против активных `facts`,
  уверенных `concepts` (`mastery >= 0.45`) и подтверждённых `epistemic_claims`;
- `fact_check` / `verify_claim`: проверка через `search.find(...)` и опциональный `smart`-LLM
  (`prompts.FACT_CHECK_SYS` / `prompts.FACT_CHECK`) с мягким детерминированным откатом
  при офлайне, `"{}"` или сбое модели.
"""
from __future__ import annotations

import logging
import math
import re
from typing import Any

from .. import prompts
from ..memory import is_refusal
from ..recall import STOP, stem
from ..repeats import content as content_stems, norm as norm_text, words as text_words
from ..textutil import parse_json
from .contracts import is_agi_enabled

log = logging.getLogger("cognition.epistemic")

REL_MIN = 0.05
REL_MAX = 0.99
CONCEPT_MIN_MASTERY = 0.45

SOURCE_RELIABILITY: dict[str, float] = {
    "sandbox_calc": 0.95,
    "verified_search": 0.85,
    "own_inference": 0.55,
    "user_claim": 0.50,
    "guess": 0.30,
}

VALID_STATUSES: frozenset[str] = frozenset({"unverified", "verified", "disputed", "refuted"})
VERIFIED_SOURCES: frozenset[str] = frozenset({"sandbox_calc", "verified_search"})

_NEG_MARKERS: frozenset[str] = frozenset({
    "не", "нет", "никогда", "ничего", "никак", "никакой", "никакого", "никаких",
    "никого", "никуда", "нигде", "нельзя", "неправда", "неверно", "ложно",
    "отсутствует", "отсутствуют", "невозможно", "not", "never", "false",
})

_NEG_STEMS_EXCLUDE: frozenset[str] = frozenset({
    "никогд", "ничег", "никак", "неправд", "неверн", "ложн", "отсутств", "невозможн", "never", "fals",
})

_GENERIC_PREDICATE_STEMS: frozenset[str] = frozenset({
    "равн", "составля", "явля", "име", "имеет", "наход", "окол", "примерн", "приблизительн",
    "быва", "станов", "оказыва", "счита", "называ", "значит", "означа",
})

_EXTRA_STOP: frozenset[str] = frozenset({
    "во", "от", "об", "уж", "ей", "ею", "им", "ими", "при", "про", "или", "для", "как", "что",
    "это", "был", "была", "были", "было", "есть", "так", "все", "его", "ее",
})

_TEMPORAL_CHAT_STEMS: frozenset[str] = frozenset({
    "ноч", "час", "ден", "мин", "сек", "утро", "вечер", "вчер", "сегодн", "завтр",
    "писал", "написал", "сказал", "говор", "спрос", "ответ", "врем", "раз",
})

_NUM_RE = re.compile(r"(?<![a-zа-яё0-9_])-\d+(?:[.,]\d+)?|(?<![a-zа-яё0-9_])\d+(?:[.,]\d+)?", re.I)

_STATUS_LABELS_RU: dict[str, str] = {
    "disputed": "спорно",
    "refuted": "опровергнуто",
    "unverified": "непроверено",
    "verified": "подтверждено",
}

_FALLBACK_FC_SYS = (
    "[FACT_CHECK] Ты модуль эпистемической бдительности и проверки утверждений цифрового персонажа. "
    "Возвращай строго валидный JSON-объект по схеме, без комментариев."
)

_FALLBACK_FC = """[FACT_CHECK] Проверка утверждения на достоверность.
УТВЕРЖДЕНИЕ: {claim}
ВОЗМОЖНОЕ ПРОТИВОРЕЧИЕ В ПАМЯТИ: {conflict}
НАЙДЕННЫЕ МАТЕРИАЛЫ / КОНТЕКСТ: {search_context}
Верни строго один JSON-объект:
{{"verdict": "verified|refuted|disputed", "reliability": 0.5, "evidence": "..."}}"""


def _clamp_rel(val: Any, default: float = 0.5) -> float:
    try:
        if isinstance(val, bool) or val is None:
            return max(REL_MIN, min(REL_MAX, float(default)))
        f = float(val)
        if not math.isfinite(f):
            return max(REL_MIN, min(REL_MAX, float(default)))
        return max(REL_MIN, min(REL_MAX, f))
    except (TypeError, ValueError):
        return max(REL_MIN, min(REL_MAX, float(default)))


def _clean_text(text: str | None, limit: int = 360) -> str:
    return " ".join(str(text or "").split()).strip()[:limit]


def _norm_claim(claim: str | None) -> str:
    n = norm_text(claim or "")
    if n:
        return n[:240]
    return " ".join(str(claim or "").strip().lower().replace("ё", "е").split())[:240]


def _clean_source(source_kind: str | None) -> str:
    s = str(source_kind or "user_claim").strip().lower()
    return s if s in SOURCE_RELIABILITY else "user_claim"


def _extract_terms(text: str) -> set[str]:
    """Значимые основы слов (включая содержательные 2-буквенные вроде «пи»/«ip», без служебных и связок)."""
    excluded = _NEG_STEMS_EXCLUDE | _GENERIC_PREDICATE_STEMS
    out = {s for s in content_stems(text or "") if s not in excluded}
    for w in text_words(text or ""):
        if len(w) == 2 and not w.isdigit() and w not in STOP and w not in _EXTRA_STOP and w not in _NEG_MARKERS:
            st = stem(w)
            if st not in excluded:
                out.add(st)
    return out


def _has_negation(text: str) -> bool:
    """Определить отрицательную полярность утверждения (с учётом русского отрицательного согласования)."""
    ws = text_words(text or "")
    return any(w in _NEG_MARKERS for w in ws)


def _extract_numbers(text: str) -> set[float]:
    nums: set[float] = set()
    for m in _NUM_RE.finditer((text or "").replace("ё", "е")):
        raw = m.group(0).replace(",", ".")
        try:
            v = float(raw)
            if math.isfinite(v):
                nums.add(round(v, 6))
        except ValueError:
            continue
    return nums


def _numbers_conflict(nums_a: set[float], nums_b: set[float]) -> bool:
    if not nums_a or not nums_b:
        return False

    def _in_set(val: float, target: set[float]) -> bool:
        return any(math.isclose(val, x, rel_tol=0.0, abs_tol=1e-6) for x in target)

    a_extra = [x for x in nums_a if not _in_set(x, nums_b)]
    b_extra = [x for x in nums_b if not _in_set(x, nums_a)]
    return bool(a_extra and b_extra)


def _compare_texts(claim_text: str, ref_text: str) -> tuple[str, float] | None:
    """Проверить два текста на противоречие. Возвращает (reason, score) или None."""
    terms_a = _extract_terms(claim_text)
    terms_b = _extract_terms(ref_text)
    if not terms_a or not terms_b:
        return None

    shared = terms_a & terms_b
    if not shared:
        return None
    subject_shared = shared - _TEMPORAL_CHAT_STEMS
    if not subject_shared:
        return None

    min_len = min(len(terms_a), len(terms_b))
    max_len = max(len(terms_a), len(terms_b))
    overlap_ratio = len(shared) / max(1, min_len)
    jaccard_sim = len(shared) / max(1, len(terms_a | terms_b))
    enough_subject = len(shared) >= 2 or (len(shared) == 1 and max_len <= 2 and jaccard_sim >= 0.5)
    if not enough_subject:
        return None
    if max_len >= 6 and not (len(subject_shared) >= 2 and (overlap_ratio >= 0.35 or len(subject_shared) >= 3)):
        return None

    # 1. Противоречие по полярности отрицаний (не / нет / никогда).
    neg_a = _has_negation(claim_text)
    neg_b = _has_negation(ref_text)
    if neg_a != neg_b:
        score = round(1.0 + overlap_ratio + 0.15 * len(shared), 4)
        return "negation", score

    # 2. Противоречие по числам для одного и того же субъекта.
    nums_a = _extract_numbers(claim_text)
    nums_b = _extract_numbers(ref_text)
    if _numbers_conflict(nums_a, nums_b):
        score = round(1.1 + overlap_ratio + 0.15 * len(shared), 4)
        return "numeric", score

    return None


class EpistemicVigilance:
    """Эпистемическая бдительность: учёт происхождения фактов, поиск противоречий и фактчекинг."""

    def __init__(self, store: Any, clock: Any):
        self.store = store
        self.clock = clock

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def detect_conflicts(
        self,
        iid: int,
        claim: str,
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        """Найти противоречия против активных `facts`, уверенных `concepts` (>=0.45) и `epistemic_claims` (verified)."""
        lim = max(0, int(limit))
        clean = _clean_text(claim, 360)
        if lim == 0 or not clean:
            return []
        nc = _norm_claim(clean)

        conflicts: list[dict[str, Any]] = []

        # 1. Активные факты.
        fact_rows = self.store.all(
            "SELECT id, text FROM facts WHERE instance_id=? AND replaced_by IS NULL ORDER BY id DESC LIMIT 300",
            iid,
        )
        for r in fact_rows:
            txt = _clean_text(r.get("text") or "", 300)
            if not txt or _norm_claim(txt) == nc:
                continue
            hit = _compare_texts(clean, txt)
            if hit is not None:
                reason, sc = hit
                conflicts.append({
                    "source": "fact",
                    "source_id": int(r["id"]),
                    "text": txt,
                    "reason": reason,
                    "score": sc,
                })

        # 2. Уверенные понятия (mastery >= 0.45).
        concept_rows = self.store.all(
            "SELECT id, name, summary, mastery FROM concepts "
            "WHERE instance_id=? AND mastery>=? ORDER BY mastery DESC, id DESC LIMIT 200",
            iid, CONCEPT_MIN_MASTERY,
        )
        for r in concept_rows:
            cname = _clean_text(r.get("name") or "", 120)
            csum = _clean_text(r.get("summary") or "", 300)
            txt = f"{cname}: {csum}" if (cname and csum) else (cname or csum)
            if not txt or _norm_claim(txt) == nc:
                continue
            hit = _compare_texts(clean, txt)
            if hit is not None:
                reason, sc = hit
                conflicts.append({
                    "source": "concept",
                    "source_id": int(r["id"]),
                    "text": txt,
                    "reason": reason,
                    "score": round(sc + 0.05 * float(r.get("mastery") or 0.5), 4),
                })

        # 3. Подтверждённые утверждения (verified).
        claim_rows = self.store.all(
            "SELECT id, claim, norm_claim, reliability FROM epistemic_claims "
            "WHERE instance_id=? AND status='verified' ORDER BY reliability DESC, updated DESC LIMIT 200",
            iid,
        )
        for r in claim_rows:
            if r.get("norm_claim") == nc:
                continue
            txt = _clean_text(r.get("claim") or "", 300)
            if not txt:
                continue
            hit = _compare_texts(clean, txt)
            if hit is not None:
                reason, sc = hit
                conflicts.append({
                    "source": "claim",
                    "source_id": int(r["id"]),
                    "text": txt,
                    "reason": reason,
                    "score": round(sc + 0.08 * float(r.get("reliability") or 0.8), 4),
                })

        conflicts.sort(key=lambda x: (-float(x["score"]), x["source"], x["source_id"]))
        return conflicts[:lim]

    def detect_conflict(self, iid: int, claim_text: str) -> str:
        """Вернуть текстовое описание сильнейшего противоречия или пустую строку."""
        hits = self.detect_conflicts(iid, claim_text, limit=1)
        if not hits:
            return ""
        c = hits[0]
        return f"[{c['source']}:{c['reason']}] {c['text'][:180]}"

    def record_claim(
        self,
        iid: int,
        claim: str,
        source_kind: str = "user_claim",
        reliability: float | None = None,
        evidence: str | float = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        """Зафиксировать утверждение с оценкой происхождения и проверкой на противоречия."""
        # Поддержка позиционного вызова по EpistemicVigilanceProto(..., reliability, now):
        if isinstance(evidence, (int, float)) and not isinstance(evidence, bool) and now is None:
            now = float(evidence)
            evidence = ""
        clean = _clean_text(claim, 360)
        nc = _norm_claim(clean)
        if not clean or not nc:
            return {
                "id": 0,
                "instance_id": int(iid),
                "claim": "",
                "norm_claim": "",
                "source_kind": _clean_source(source_kind),
                "reliability": REL_MIN,
                "status": "unverified",
                "conflict_with": "",
                "evidence": "",
            }

        t = self._now(now)
        sk = _clean_source(source_kind)
        default_rel = SOURCE_RELIABILITY[sk]
        rel = round(_clamp_rel(reliability, default_rel) if reliability is not None else default_rel, 4)
        ev = _clean_text(evidence, 400)

        conflict_with = self.detect_conflict(iid, clean)
        if conflict_with:
            status = "disputed"
        elif sk in VERIFIED_SOURCES:
            status = "verified"
        else:
            status = "unverified"

        existing = self.store.one(
            "SELECT * FROM epistemic_claims WHERE instance_id=? AND norm_claim=?",
            iid, nc,
        )
        if existing is not None:
            final_ev = ev or str(existing.get("evidence") or "")
            if existing.get("status") in ("verified", "refuted") and sk not in VERIFIED_SOURCES:
                self.store.run(
                    "UPDATE epistemic_claims SET evidence=?, updated=? WHERE id=? AND instance_id=?",
                    final_ev, t, existing["id"], iid,
                )
            else:
                self.store.run(
                    "UPDATE epistemic_claims SET claim=?, source_kind=?, reliability=?, status=?, "
                    "conflict_with=?, evidence=?, updated=? WHERE id=? AND instance_id=?",
                    clean, sk, rel, status, conflict_with, final_ev, t, existing["id"], iid,
                )
            row = self.store.one(
                "SELECT * FROM epistemic_claims WHERE id=? AND instance_id=?",
                existing["id"], iid,
            )
            return dict(row) if row else dict(existing)

        cid = self.store.run(
            "INSERT INTO epistemic_claims("
            "instance_id, claim, norm_claim, source_kind, reliability, status, "
            "conflict_with, evidence, created, updated"
            ") VALUES(?,?,?,?,?,?,?,?,?,?)",
            iid, clean, nc, sk, rel, status, conflict_with, ev, t, t,
        )
        row = self.store.one("SELECT * FROM epistemic_claims WHERE id=? AND instance_id=?", cid, iid)
        return dict(row) if row else {
            "id": int(cid),
            "instance_id": int(iid),
            "claim": clean,
            "norm_claim": nc,
            "source_kind": sk,
            "reliability": rel,
            "status": status,
            "conflict_with": conflict_with,
            "evidence": ev,
            "created": t,
            "updated": t,
        }

    def _resolve_claim_row(self, iid: int, claim_id_or_text: int | str, t: float) -> dict[str, Any] | None:
        if isinstance(claim_id_or_text, bool) or claim_id_or_text is None:
            return None
        if isinstance(claim_id_or_text, int):
            row = self.store.one(
                "SELECT * FROM epistemic_claims WHERE id=? AND instance_id=?",
                claim_id_or_text, iid,
            )
            return dict(row) if row else None

        s = _clean_text(str(claim_id_or_text), 360)
        if not s:
            return None
        if s.isdigit():
            row = self.store.one(
                "SELECT * FROM epistemic_claims WHERE id=? AND instance_id=?",
                int(s), iid,
            )
            if row:
                return dict(row)
        nc = _norm_claim(s)
        row = self.store.one(
            "SELECT * FROM epistemic_claims WHERE instance_id=? AND norm_claim=?",
            iid, nc,
        )
        if row:
            return dict(row)
        created = self.record_claim(iid, s, source_kind="user_claim", now=t)
        return created if created.get("id") else None

    async def fact_check(
        self,
        iid: int,
        claim_id_or_text: int | str,
        search: Any = None,
        llm: Any = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Проверить утверждение через search + опциональный smart-LLM с безопасным офлайн-фоллбеком."""
        t = self._now(now)
        row = self._resolve_claim_row(iid, claim_id_or_text, t)
        if row is None:
            return {
                "id": 0,
                "instance_id": int(iid),
                "claim": "",
                "status": "unverified",
                "reliability": REL_MIN,
                "conflict_with": "",
                "evidence": "",
                "error": "claim_not_found",
            }

        cid = int(row["id"])
        claim_text = str(row["claim"])
        old_status = str(row.get("status") or "unverified")
        old_rel = _clamp_rel(row.get("reliability"), 0.5)
        old_ev = str(row.get("evidence") or "")

        conflict = self.detect_conflict(iid, claim_text) or str(row.get("conflict_with") or "")

        # 1. Опциональный поиск в интернете.
        found_text = ""
        if search is not None and callable(getattr(search, "find", None)):
            try:
                res = await search.find(claim_text[:160])
                if res:
                    found_text = _clean_text(str(res), 1400)
            except Exception as e:
                log.warning("поиск при фактчекинге #%s не удался: %s", iid, str(e)[:140])
                found_text = ""

        # 2. Опциональный вердикт smart-LLM.
        new_status = old_status
        new_rel = old_rel
        new_ev = old_ev
        new_conflict = conflict
        llm_decided = False

        if llm is not None and callable(getattr(llm, "chat", None)):
            sys_prompt = getattr(prompts, "FACT_CHECK_SYS", _FALLBACK_FC_SYS)
            user_tpl = getattr(prompts, "FACT_CHECK", _FALLBACK_FC)
            user_prompt = user_tpl.format(
                claim=claim_text,
                conflict=conflict or "(противоречий в памяти не найдено)",
                search_context=found_text or "(материалы не найдены / офлайн)",
            )
            try:
                raw = await llm.chat(
                    "smart",
                    [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_prompt}],
                    max_tokens=400,
                    temperature=0.2,
                    json_mode=True,
                )
            except Exception as e:
                log.warning("фактчекинг #%s: сбой модели: %s", iid, str(e)[:140])
                raw = ""

            data = parse_json(raw) if raw else None
            if isinstance(data, dict) and data:
                verdict = str(data.get("verdict") or "").strip().lower()
                ev_txt = _clean_text(data.get("evidence") or "", 400)
                if verdict in ("verified", "refuted", "disputed") and not is_refusal(ev_txt):
                    default_by_v = {"verified": 0.85, "disputed": 0.45, "refuted": 0.12}[verdict]
                    new_status = verdict
                    new_rel = round(_clamp_rel(data.get("reliability"), default_by_v), 4)
                    if verdict == "refuted":
                        new_rel = min(new_rel, 0.30)
                    elif verdict == "verified":
                        new_rel = max(new_rel, 0.65)
                        new_conflict = ""
                    new_ev = ev_txt or (found_text[:280] if found_text else old_ev)
                    llm_decided = True

        # 3. Детерминированный фоллбек без LLM / при ошибке / "{}"
        if not llm_decided:
            if found_text:
                search_hit = _compare_texts(claim_text, found_text)
                if search_hit is not None:
                    new_status = "refuted"
                    new_rel = round(min(old_rel, 0.22), 4)
                    new_ev = found_text[:280]
                else:
                    c_terms = _extract_terms(claim_text)
                    f_terms = _extract_terms(found_text)
                    ov = len(c_terms & f_terms)
                    ratio = ov / max(1, len(c_terms))
                    if c_terms and (ov >= 2 or ratio >= 0.5) and not conflict:
                        new_status = "verified"
                        new_rel = round(max(old_rel, 0.78), 4)
                        new_ev = found_text[:280]
                    else:
                        new_status = "disputed" if conflict else old_status
                        new_ev = found_text[:280] or old_ev
            elif conflict:
                new_status = "disputed"
                new_rel = round(min(old_rel, 0.45), 4)

        self.store.run(
            "UPDATE epistemic_claims SET status=?, reliability=?, conflict_with=?, evidence=?, updated=? "
            "WHERE id=? AND instance_id=?",
            new_status, new_rel, new_conflict, new_ev, t, cid, iid,
        )
        updated = self.store.one("SELECT * FROM epistemic_claims WHERE id=? AND instance_id=?", cid, iid)
        return dict(updated) if updated else dict(row, status=new_status, reliability=new_rel, evidence=new_ev)

    async def verify_claim(
        self,
        iid: int,
        mind: Any,
        claim_id_or_text: int | str,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Совместимый с `EpistemicVigilanceProto` фасад над `fact_check`."""
        if self.store is not None and not is_agi_enabled(self.store, "agi.epistemic"):
            return None
        search = getattr(mind, "search", None) if mind is not None else None
        llm = getattr(mind, "llm", None) if mind is not None else None
        res = await self.fact_check(iid, claim_id_or_text, search=search, llm=llm, now=now)
        if not res or not res.get("id"):
            return None
        return res

    def render_prompt(
        self,
        iid: int,
        query: str = "",
        max_chars: int = 260,
    ) -> str:
        """Показать релевантные спорные/опровергнутые или сомнительные утверждения."""
        budget = max(0, int(max_chars))
        if budget < 40:
            return ""

        rows = self.store.all(
            "SELECT * FROM epistemic_claims WHERE instance_id=? "
            "AND (status IN ('disputed', 'refuted') OR (status='unverified' AND reliability < 0.55)) "
            "ORDER BY CASE status WHEN 'disputed' THEN 0 WHEN 'refuted' THEN 1 ELSE 2 END, "
            "updated DESC, id DESC LIMIT 30",
            iid,
        )
        if not rows:
            return ""

        q_terms = _extract_terms(query or "")
        selected: list[tuple[float, dict[str, Any]]] = []
        if q_terms:
            for r in rows:
                r_terms = _extract_terms(f"{r['claim']} {r.get('conflict_with') or ''} {r.get('evidence') or ''}")
                ov = len(q_terms & r_terms)
                if ov > 0:
                    prio = 1.0 if r["status"] in ("disputed", "refuted") else 0.4
                    selected.append((prio + ov / max(1, len(q_terms)), r))
            selected.sort(key=lambda x: (-x[0], -float(x[1].get("updated") or 0.0)))
            chosen = [r for _, r in selected[:3]]
        else:
            chosen = rows[:3]

        if not chosen:
            return ""

        header = "ЭПИСТЕМИЧЕСКАЯ ОСТОРОЖНОСТЬ (не принимай спорное на веру):"
        lines = [header]
        used = len(header)
        for r in chosen:
            lbl = _STATUS_LABELS_RU.get(str(r["status"]), str(r["status"]))
            pct = int(round(_clamp_rel(r.get("reliability"), 0.5) * 100))
            detail = ""
            if r.get("conflict_with"):
                detail = f" — конфликт: {str(r['conflict_with'])[:55]}"
            elif r.get("evidence"):
                detail = f" — {str(r['evidence'])[:55]}"
            line = f"- [{lbl}, {pct}%] {str(r['claim'])[:80]}{detail}"
            if used + 1 + len(line) <= budget:
                lines.append(line)
                used += 1 + len(line)
            else:
                avail = budget - used - 1
                if avail >= 28 and len(lines) == 1:
                    lines.append(line[: avail - 1].rstrip(" ;,.-") + "…")
                break

        if len(lines) <= 1:
            return ""
        text = "\n".join(lines)
        if len(text) > budget:
            text = text[: budget - 1].rstrip(" ;,.-") + "…"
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
        if status is not None and str(status).strip():
            st = str(status).strip().lower()
            if st not in VALID_STATUSES:
                return []
            return self.store.all(
                "SELECT * FROM epistemic_claims WHERE instance_id=? AND status=? "
                "ORDER BY updated DESC, id DESC LIMIT ?",
                iid, st, lim,
            )
        return self.store.all(
            "SELECT * FROM epistemic_claims WHERE instance_id=? "
            "ORDER BY CASE status WHEN 'disputed' THEN 0 WHEN 'refuted' THEN 1 WHEN 'unverified' THEN 2 ELSE 3 END, "
            "updated DESC, id DESC LIMIT ?",
            iid, lim,
        )

    def list_claims(
        self,
        iid: int,
        status: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Алиас `list_all` для соответствия `EpistemicVigilanceProto`."""
        return self.list_all(iid, status=status, limit=limit)

    def delete(self, iid: int, claim_id: int) -> bool:
        cur = self.store.db.execute(
            "DELETE FROM epistemic_claims WHERE id=? AND instance_id=?",
            (claim_id, iid),
        )
        return cur.rowcount > 0
