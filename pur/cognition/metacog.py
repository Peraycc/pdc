"""Metacognition: отслеживание уверенности, ожиданий и ошибок предсказания.

- `record_dialogue_thought`: сохраняет внутреннюю мысль диалога и опциональные
  `confidence`/`uncertainty`/`expectation` в `thoughts(kind='dialogue')`, а непустое
  ожидание кладёт в `convs.state["pending_expectation"]`.
- `evaluate_turn_outcome`: вызывается после debounce по пачке свежих сообщений собеседника,
  сравнивает их с `pending_expectation`, очищает ожидание и при высокой неожиданности
  (`>= 0.65`) логирует `prediction_errors` и обновляет `GlobalWorkspace`.
- `record_error`: единая точка записи ошибок предсказания из диалога, игр и планера
  с автоматическим созданием/усилением процедурного убеждения в `BeliefStore`.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from typing import Any

from ..repeats import content as content_stems, jaccard
from .contracts import is_agi_enabled

log = logging.getLogger("cognition.metacog")

SURPRISE_TURN_THRESHOLD = 0.65
WORKSPACE_ERROR_THRESHOLD = 0.60
EXPECTATION_MAX_AGE_SEC = 48 * 3600
REPEAT_ERROR_WINDOW_SEC = 7 * 86400
DOMAIN_RE = re.compile(r"[^a-z0-9_-]")

_POS_RE = re.compile(
    r"(?:соглас|обрад|раду|рад\b|рада\b|посме|смешн|шут|поддерж|тепл|похвал|примет|сыгра|поигра|"
    r"улыб|интерес|класс|крут|супер|спасиб|отличн|здоров|весел|охотн|давай|конечн|обязательн|"
    r"ага\b|угу\b|ок\b|окей|хорошо)",
    re.I,
)
_NEG_RE = re.compile(
    r"(?:откаж|отказ|не хочу|не буду|не надо|не стану|передума|обид|разозл|злит|злюсь|груст|"
    r"плох|скучн|хватит|отстан|достал|бред|ерунд|раздраж|бесит|устал|занят|некогда|не могу|"
    r"неинтересн|не смешн|неправ|отстой|фигн|сорри|извини|потом как-нибудь|\bнет\b)",
    re.I,
)
_CORR_RE = re.compile(
    r"(?:не так|ты ошиб|ошибл|неправд|неверн|перепутал|наоборот|не угадал|мимо|совсем не|"
    r"вообще нет|нет,\s*(?:я|ты|это|не)|ты чего|откуда ты взял|я такого не говорил|"
    r"я не это имел|не то\b|не совсем)",
    re.I,
)
_ENGAGE_EXP_RE = re.compile(
    r"(?:расскаж|объясн|подел|ответит подроб|соглас|сыгра|обрад|поддерж|заинтерес)",
    re.I,
)
_DOMAIN_LESSONS: dict[str, str] = {
    "social": "Не приписывать собеседнику реакцию заранее — его настроение и ответы могут расходиться с ожиданием",
    "chess": "В шахматах не недооценивать тактические угрозы соперника и проверять позицию перед оценкой исхода",
    "tricky": "В Tricky Towers перевес по высоте не гарантирует победу — удерживать устойчивость до конца матча",
    "mc": "В Minecraft перед действием проверять окружение, ресурсы и угрозы, а при сбое менять план",
}


def _clean_domain(domain: str | None) -> str:
    d = DOMAIN_RE.sub("", str(domain or "general").strip().lower())[:32]
    return d or "general"


def _parse_confidence(val: Any) -> float | None:
    if val is None or isinstance(val, bool) or val == "":
        return None
    try:
        return max(0.0, min(1.0, float(val)))
    except (TypeError, ValueError):
        return None


def _estimate_surprise(expected: str, actual: str, confidence: float | None = None) -> float:
    exp = (expected or "").strip().lower().replace("ё", "е")
    act = (actual or "").strip().lower().replace("ё", "е")
    if not exp or not act:
        return 0.0

    exp_pos = bool(_POS_RE.search(exp))
    exp_neg = bool(_NEG_RE.search(exp))
    act_pos = bool(_POS_RE.search(act))
    act_neg = bool(_NEG_RE.search(act))
    act_corr = bool(_CORR_RE.search(act))

    surprise = 0.25
    if act_corr:
        surprise = max(surprise, 0.80)
    if exp_pos and not exp_neg and act_neg and not act_pos:
        surprise = max(surprise, 0.82)
    elif exp_pos and not exp_neg and act_neg:
        surprise = max(surprise, 0.72)
    elif exp_neg and not exp_pos and act_pos and not act_neg:
        surprise = max(surprise, 0.74)
    elif _ENGAGE_EXP_RE.search(exp) and act_neg:
        surprise = max(surprise, 0.72)

    exp_stems = content_stems(exp)
    act_stems = content_stems(act)
    overlap = jaccard(exp_stems, act_stems) if exp_stems and act_stems else 0.0

    if overlap >= 0.25 and not act_corr and not (exp_pos and act_neg) and not (exp_neg and act_pos):
        surprise = min(surprise, 0.28)
    elif surprise < 0.5 and len(exp_stems) >= 3 and len(act_stems) >= 3 and overlap == 0.0:
        # Нейтральная смена темы без противоречия — умеренное удивление ниже порога ошибки.
        surprise = 0.45

    if confidence is not None and confidence >= 0.85 and surprise >= 0.55:
        surprise = min(1.0, surprise + 0.10)

    return max(0.0, min(1.0, round(surprise, 3)))


class Metacognition:
    def __init__(self, store: Any, clock: Any, workspace: Any = None, beliefs: Any = None):
        self.store = store
        self.clock = clock
        self.workspace = workspace
        self.beliefs = beliefs

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def record_dialogue_thought(
        self,
        iid: int,
        cid: int,
        rep: Any,
        now: float | None = None,
    ) -> int | None:
        if not is_agi_enabled(self.store, "agi.metacog"):
            return None
        if rep is None:
            return None
        t = self._now(now)
        if isinstance(rep, dict):
            thought = " ".join(str(rep.get("thought") or "").split()).strip()[:500]
            conf = _parse_confidence(rep.get("confidence"))
            uncertainty = " ".join(str(rep.get("uncertainty") or "").split()).strip()[:240]
            expectation = " ".join(str(rep.get("expectation") or "").split()).strip()[:240]
            decision = str(rep.get("decision") or "").strip()[:32]
        else:
            thought = " ".join(str(getattr(rep, "thought", "") or "").split()).strip()[:500]
            conf = _parse_confidence(getattr(rep, "confidence", None))
            uncertainty = " ".join(str(getattr(rep, "uncertainty", "") or "").split()).strip()[:240]
            expectation = " ".join(str(getattr(rep, "expectation", "") or "").split()).strip()[:240]
            decision = str(getattr(rep, "decision", "") or "").strip()[:32]

        if not (thought or conf is not None or uncertainty or expectation):
            return None

        salience = 0.65 if (uncertainty or (conf is not None and conf < 0.45)) else 0.5
        tid = self.store.run(
            "INSERT INTO thoughts("
            "instance_id, conv_id, kind, trigger, text, salience, confidence, uncertainty, expectation, "
            "shared, data, ts"
            ") VALUES(?,?,?,?,?,?,?,?,?,2,?,?)",
            iid, cid, "dialogue", decision, thought or "(без мысли)",
            salience, conf, uncertainty, expectation,
            json.dumps({"decision": decision}, ensure_ascii=False), t,
        )

        if expectation:
            self.store.patch_state(
                "convs", cid,
                pending_expectation={
                    "text": expectation,
                    "ts": t,
                    "thought_id": int(tid),
                    "confidence": conf,
                },
            )

        if uncertainty and self.workspace is not None:
            self.workspace.put(
                iid, "uncertainty", f"conv:{cid}", uncertainty,
                salience=0.58, ttl_sec=3 * 3600, now=t,
            )

        return int(tid)

    def evaluate_turn_outcome(
        self,
        iid: int,
        cid: int,
        user_texts: Sequence[str],
        now: float | None = None,
    ) -> dict[str, Any] | None:
        if not is_agi_enabled(self.store, "agi.metacog"):
            return None
        st = self.store.get_state("convs", cid) or {}
        pending = st.get("pending_expectation")
        if not pending:
            return None
        # Ожидание всегда очищается после проверки новой пачки сообщений собеседника.
        self.store.patch_state("convs", cid, pending_expectation=None)

        if isinstance(user_texts, str):
            batch = [user_texts]
        else:
            batch = list(user_texts or [])
        cleaned = [" ".join(str(x or "").split()).strip() for x in batch]
        cleaned = [x for x in cleaned if x]
        if not cleaned:
            return None

        t = self._now(now)
        if isinstance(pending, dict):
            exp_text = str(pending.get("text") or "").strip()
            exp_ts = float(pending.get("ts") or 0.0)
            exp_conf = _parse_confidence(pending.get("confidence"))
        else:
            exp_text = str(pending or "").strip()
            exp_ts = 0.0
            exp_conf = None

        if not exp_text:
            return None
        if exp_ts and (t - exp_ts) > EXPECTATION_MAX_AGE_SEC:
            return None

        actual = " / ".join(cleaned)[:400]
        surprise = _estimate_surprise(exp_text, actual, confidence=exp_conf)
        err_id: int | None = None

        if surprise >= SURPRISE_TURN_THRESHOLD:
            conv = self.store.one("SELECT kind, user_id FROM convs WHERE id=?", cid)
            about_uid = conv["user_id"] if (conv and conv.get("kind") == "dm") else None
            err_id = self.record_error(
                iid,
                domain="social",
                expected=exp_text,
                actual=actual,
                surprise=surprise,
                lesson_text=None,
                about_user_id=about_uid,
                now=t,
            )

        return {
            "surprise": surprise,
            "error_id": err_id,
            "expected": exp_text,
            "actual": actual,
        }

    def record_error(
        self,
        iid: int,
        domain: str,
        expected: str,
        actual: str,
        surprise: float = 0.6,
        lesson_text: str | None = None,
        about_user_id: int | None = None,
        now: float | None = None,
    ) -> int:
        t = self._now(now)
        dom = _clean_domain(domain)
        exp = " ".join(str(expected or "").split()).strip()[:300]
        act = " ".join(str(actual or "").split()).strip()[:300]
        try:
            surp = max(0.0, min(1.0, float(surprise)))
        except (TypeError, ValueError):
            surp = 0.6

        lesson_id: int | None = None
        clean_lesson = " ".join(str(lesson_text or "").split()).strip()[:300]
        if self.beliefs is not None:
            if clean_lesson:
                conf = max(0.55, min(0.80, 0.45 + surp * 0.30))
                bid = self.beliefs.add_or_reinforce(
                    iid, dom, clean_lesson,
                    confidence=conf, about_user_id=about_user_id, now=t,
                )
                lesson_id = bid or None
            else:
                prior = int(self.store.val(
                    "SELECT COUNT(*) FROM prediction_errors WHERE instance_id=? AND domain=? AND ts>?",
                    iid, dom, t - REPEAT_ERROR_WINDOW_SEC,
                ) or 0)
                if prior >= 1:
                    auto_rule = _DOMAIN_LESSONS.get(
                        dom,
                        f"В области «{dom}» ожидания часто расходятся с фактом — проверять результат по наблюдениям",
                    )
                    bid = self.beliefs.add_or_reinforce(
                        iid, dom, auto_rule,
                        confidence=0.58, about_user_id=about_user_id, now=t,
                    )
                    lesson_id = bid or None

        eid = self.store.run(
            "INSERT INTO prediction_errors("
            "instance_id, domain, expected, actual, surprise, lesson_id, resolved, ts"
            ") VALUES(?,?,?,?,?,?,0,?)",
            iid, dom, exp, act, surp, lesson_id, t,
        )

        if surp >= WORKSPACE_ERROR_THRESHOLD and self.workspace is not None:
            note = f"ожидала: {exp[:90]}; вышло: {act[:90]}"
            self.workspace.put(
                iid, "error", f"err:{dom}", note,
                salience=min(0.95, max(WORKSPACE_ERROR_THRESHOLD, surp)),
                ttl_sec=8 * 3600,
                now=t,
            )

        return int(eid)

    def recent_errors(
        self,
        iid: int,
        limit: int = 20,
        unresolved_only: bool = False,
    ) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        cond = "instance_id=? AND resolved=0" if unresolved_only else "instance_id=?"
        return self.store.all(
            f"SELECT * FROM prediction_errors WHERE {cond} ORDER BY ts DESC, id DESC LIMIT ?",
            iid, lim,
        )
