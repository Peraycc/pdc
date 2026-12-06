"""TheoryOfMind: социальная и эмоциональная модель собеседника (без лишних LLM-вызовов).

Хранит в `mental_models(instance_id, user_id)`:
- предполагаемое настроение (`inferred_mood`), уверенность и временную метку с экспоненциальным
  затуханием к `neutral` (период полураспада 4 часа);
- стиль общения (`comm_style`: скользящая средняя длины сообщений, `prefers_short`, частота эмодзи,
  юмора и вопросов, заметки из рефлексии);
- актуальные потребности (`current_needs`), общий контекст (`shared_context`) и заметки доверия (`trust_notes`).
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from typing import Any

log = logging.getLogger("cognition.tom")

HALF_LIFE_SEC = 4.0 * 3600.0
NEUTRAL_THRESHOLD = 0.18
MAX_SHARED_CONTEXT = 10
MAX_STYLE_NOTES = 5

MOOD_PRIORITY: tuple[str, ...] = ("sad", "stressed", "tired", "excited", "playful", "calm")
VALID_MOODS = frozenset({"neutral", *MOOD_PRIORITY})

_MOOD_PATTERNS: dict[str, re.Pattern[str]] = {
    "tired": re.compile(
        r"(?:устал\w*|выдохс\w*|спать хочу|нет сил|замучил\w*|еле держ\w*|глаза слип\w*|"
        r"переутом\w*|выгорел\w*|умотал\w*|выжат\w*|сонн\w*|не выспал\w*|тяжел\w+ (?:день|недел\w*))",
        re.I,
    ),
    "stressed": re.compile(
        r"(?:бесит|достал\w*|дедлайн\w*|аврал\w*|нервнич\w*|тревож\w*|паник\w*|стресс\w*|"
        r"завал\w*|раздраж\w*|злюсь|злит|не успева\w*|срочн\w*|напряг\w*|голова кипит|кошмар\w*)",
        re.I,
    ),
    "sad": re.compile(
        r"(?:грустн\w*|печальн\w*|одинок\w*|тяжело на душе|плохо мне|тоск\w*|подавлен\w*|"
        r"расстро\w*|обидно|плак\w*|хреново|паршиво|уныл\w*|пустот\w*|ничего не радует)",
        re.I,
    ),
    "excited": re.compile(
        r"(?:ура\b|круто|офиген\w*|класс\w*|супер\b|восторг\w*|получилось|наконец-?то|"
        r"обожа\w*|кайф\w*|вау\b|огонь\b|победил\w*|выиграл\w*|прошло отлично|!{2,}|[🔥🎉✨🥳])",
        re.I,
    ),
    "playful": re.compile(
        r"(?:а?хах\w*|лол\b|кек\b|ржу\w*|шутк\w*|подкол\w*|хех\w*|смешно|прикол\w*|\){3,}|[😂🤣😏😜😉😈])",
        re.I,
    ),
    "calm": re.compile(
        r"(?:спокойн\w*|отдыха\w*|чилл\w*|уютн\w*|расслаб\w*|не спеш\w*|потихоньку|все норм\b|тихо сиж\w*)",
        re.I,
    ),
}

_EMOJI_RE = re.compile(
    r"[\U0001F300-\U0001FAFF\u2600-\u27BF]|(?:\){2,}|\({2,}|:\)|:\(|:D|;\)|<3)",
    re.U,
)
_HUMOR_RE = re.compile(r"(?:а?хах\w*|лол\b|кек\b|ржу\w*|хех\w*|шутк\w*|смешн\w*|прикол\w*|\){2,}|[😂🤣😏])", re.I)

_MOOD_RU_MAP: dict[str, str] = {
    "устал": "tired", "усталость": "tired", "уставший": "tired", "уставшая": "tired", "сонный": "tired",
    "стресс": "stressed", "напряжен": "stressed", "раздражен": "stressed", "злой": "stressed", "тревога": "stressed",
    "грусть": "sad", "грустный": "sad", "печаль": "sad", "подавлен": "sad", "расстроен": "sad",
    "радость": "excited", "воодушевлен": "excited", "веселый": "excited", "подъем": "excited", "энергичный": "excited",
    "игривый": "playful", "шутливый": "playful", "смеется": "playful",
    "спокойный": "calm", "умиротворен": "calm", "расслаблен": "calm",
    "нейтральный": "neutral", "нейтрально": "neutral", "обычный": "neutral",
}

_MOOD_PROMPT_RU: dict[str, str] = {
    "tired": "похоже, устал",
    "stressed": "в стрессе / на взводе",
    "sad": "грустит или подавлен",
    "excited": "на эмоциональном подъёме",
    "playful": "в игривом настроении",
    "calm": "спокоен",
}


def _clean_text(text: str | None, limit: int = 240) -> str:
    return " ".join(str(text or "").split()).strip()[:limit]


def _normalize_mood(raw: Any) -> str:
    s = str(raw or "").strip().lower().replace("ё", "е")
    if not s:
        return "neutral"
    if s in VALID_MOODS:
        return s
    for k, v in _MOOD_RU_MAP.items():
        if k in s:
            return v
    return "neutral"


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            v = json.loads(raw)
            return dict(v) if isinstance(v, dict) else {}
        except ValueError:
            return {}
    return {}


def _parse_json_list(raw: Any, limit: int = MAX_SHARED_CONTEXT) -> list[str]:
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            v = json.loads(raw)
            items = v if isinstance(v, list) else [raw]
        except ValueError:
            items = [raw]
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for it in items:
        c = _clean_text(str(it or ""), 140)
        key = c.lower()
        if c and key not in seen:
            seen.add(key)
            out.append(c)
        if len(out) >= limit:
            break
    return out


def decay_mood(mood: str, confidence: float, mood_ts: float, now: float) -> tuple[str, float]:
    """Плавное затухание уверенности в настроении к `neutral` (half-life = 4ч)."""
    try:
        conf = max(0.05, min(0.98, float(confidence)))
    except (TypeError, ValueError):
        conf = 0.3
    m = _normalize_mood(mood)
    if m == "neutral" or not mood_ts:
        return "neutral", round(min(conf, 0.5), 4)
    dt = max(0.0, float(now) - float(mood_ts))
    decayed = conf * (0.5 ** (dt / HALF_LIFE_SEC))
    if decayed < NEUTRAL_THRESHOLD:
        return "neutral", round(max(0.1, decayed), 4)
    return m, round(max(0.05, min(0.98, decayed)), 4)


def _ema(prev: float, val: float, count: int, alpha: float = 0.25) -> float:
    if count <= 1:
        return float(val)
    w = min(alpha, 1.0 / count) if count <= 4 else alpha
    return prev * (1.0 - w) + float(val) * w


class TheoryOfMind:
    def __init__(self, store: Any, clock: Any):
        self.store = store
        self.clock = clock

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def _default_model(self, iid: int, user_id: int, t: float) -> dict[str, Any]:
        return {
            "instance_id": int(iid),
            "user_id": int(user_id),
            "inferred_mood": "neutral",
            "mood_confidence": 0.3,
            "mood_ts": 0.0,
            "comm_style": {},
            "current_needs": "",
            "shared_context": [],
            "trust_notes": "",
            "updated": t,
        }

    def _row_to_model(self, row: dict[str, Any], t: float) -> dict[str, Any]:
        eff_mood, eff_conf = decay_mood(
            row.get("inferred_mood") or "neutral",
            float(row.get("mood_confidence") if row.get("mood_confidence") is not None else 0.3),
            float(row.get("mood_ts") or 0.0),
            t,
        )
        return {
            "instance_id": int(row["instance_id"]),
            "user_id": int(row["user_id"]),
            "inferred_mood": eff_mood,
            "mood_confidence": eff_conf,
            "raw_mood": row.get("inferred_mood") or "neutral",
            "mood_ts": float(row.get("mood_ts") or 0.0),
            "comm_style": _parse_json_dict(row.get("comm_style")),
            "current_needs": str(row.get("current_needs") or ""),
            "shared_context": _parse_json_list(row.get("shared_context")),
            "trust_notes": str(row.get("trust_notes") or ""),
            "updated": float(row.get("updated") or t),
        }

    def _save(
        self,
        iid: int,
        user_id: int,
        mood: str,
        mood_conf: float,
        mood_ts: float,
        comm_style: dict[str, Any],
        current_needs: str,
        shared_context: list[str],
        trust_notes: str,
        t: float,
    ) -> None:
        self.store.run(
            "INSERT INTO mental_models("
            "instance_id, user_id, inferred_mood, mood_confidence, mood_ts, "
            "comm_style, current_needs, shared_context, trust_notes, updated"
            ") VALUES(?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(instance_id, user_id) DO UPDATE SET "
            "inferred_mood=excluded.inferred_mood, "
            "mood_confidence=excluded.mood_confidence, "
            "mood_ts=excluded.mood_ts, "
            "comm_style=excluded.comm_style, "
            "current_needs=excluded.current_needs, "
            "shared_context=excluded.shared_context, "
            "trust_notes=excluded.trust_notes, "
            "updated=excluded.updated",
            iid, user_id, mood, round(max(0.05, min(0.98, float(mood_conf))), 4), float(mood_ts),
            json.dumps(comm_style, ensure_ascii=False),
            _clean_text(current_needs, 240),
            json.dumps(shared_context[:MAX_SHARED_CONTEXT], ensure_ascii=False),
            _clean_text(trust_notes, 300),
            t,
        )

    def observe_user_messages(
        self,
        iid: int,
        user_id: int,
        texts: Sequence[str] | str,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Быстрое zero-LLM наблюдение за сообщениями собеседника (настроение + стиль)."""
        t = self._now(now)
        batch = [texts] if isinstance(texts, str) else list(texts or [])
        cleaned = [_clean_text(x, 600) for x in batch]
        cleaned = [x for x in cleaned if x]
        if not cleaned:
            return self.get(iid, user_id, now=t)

        row = self.store.one(
            "SELECT * FROM mental_models WHERE instance_id=? AND user_id=?",
            iid, user_id,
        )
        if row is not None:
            cur_mood, cur_conf = decay_mood(
                row["inferred_mood"], float(row["mood_confidence"] or 0.3), float(row["mood_ts"] or 0.0), t
            )
            mood_ts = float(row["mood_ts"] or 0.0) if cur_mood != "neutral" else t
            style = _parse_json_dict(row.get("comm_style"))
            needs = str(row.get("current_needs") or "")
            shared_ctx = _parse_json_list(row.get("shared_context"))
            trust_notes = str(row.get("trust_notes") or "")
        else:
            cur_mood, cur_conf, mood_ts = "neutral", 0.3, t
            style = {}
            needs = ""
            shared_ctx = []
            trust_notes = ""

        # Обновляем скользящие метрики стиля общения.
        msg_count = int(style.get("msg_count") or 0)
        avg_len = float(style.get("avg_len") or 0.0)
        emoji_rate = float(style.get("emoji_rate") or 0.0)
        humor_rate = float(style.get("humor_rate") or 0.0)
        question_rate = float(style.get("question_rate") or 0.0)

        mood_hits: dict[str, int] = {}
        for msg in cleaned:
            msg_count += 1
            norm_msg = msg.lower().replace("ё", "е")
            avg_len = _ema(avg_len, len(msg), msg_count)
            emoji_rate = _ema(emoji_rate, 1.0 if _EMOJI_RE.search(msg) else 0.0, msg_count)
            humor_rate = _ema(humor_rate, 1.0 if _HUMOR_RE.search(norm_msg) else 0.0, msg_count)
            question_rate = _ema(question_rate, 1.0 if "?" in msg else 0.0, msg_count)

            for m_name, pat in _MOOD_PATTERNS.items():
                hits = len(pat.findall(norm_msg))
                if hits:
                    mood_hits[m_name] = mood_hits.get(m_name, 0) + hits

        style["msg_count"] = msg_count
        style["avg_len"] = round(avg_len, 1)
        style["prefers_short"] = bool(msg_count >= 2 and avg_len < 45.0)
        style["emoji_rate"] = round(emoji_rate, 3)
        style["humor_rate"] = round(humor_rate, 3)
        style["question_rate"] = round(question_rate, 3)

        if mood_hits:
            best_mood = max(
                mood_hits.keys(),
                key=lambda k: (mood_hits[k], -MOOD_PRIORITY.index(k)),
            )
            hit_count = mood_hits[best_mood]
            detected_conf = min(0.88, 0.55 + 0.12 * hit_count)
            if best_mood == cur_mood:
                new_mood = best_mood
                new_conf = min(0.95, max(cur_conf, detected_conf) + 0.08)
            else:
                new_mood = best_mood
                new_conf = detected_conf
            new_mood_ts = t
        else:
            new_mood = cur_mood
            new_conf = cur_conf
            new_mood_ts = mood_ts if cur_mood != "neutral" else t

        self._save(
            iid, user_id, new_mood, new_conf, new_mood_ts,
            style, needs, shared_ctx, trust_notes, t,
        )
        return self.get(iid, user_id, now=t)

    def update_from_reflection(
        self,
        iid: int,
        user_id: int,
        data: dict[str, Any],
        now: float | None = None,
    ) -> dict[str, Any]:
        """Безопасно слить наблюдения из рефлексии в ментальную модель собеседника."""
        t = self._now(now)
        if not isinstance(data, dict) or not data:
            return self.get(iid, user_id, now=t)

        row = self.store.one(
            "SELECT * FROM mental_models WHERE instance_id=? AND user_id=?",
            iid, user_id,
        )
        if row is not None:
            cur_mood, cur_conf = decay_mood(
                row["inferred_mood"], float(row["mood_confidence"] or 0.3), float(row["mood_ts"] or 0.0), t
            )
            mood_ts = float(row["mood_ts"] or 0.0)
            style = _parse_json_dict(row.get("comm_style"))
            needs = str(row.get("current_needs") or "")
            shared_ctx = _parse_json_list(row.get("shared_context"))
            trust_notes = str(row.get("trust_notes") or "")
        else:
            cur_mood, cur_conf, mood_ts = "neutral", 0.3, t
            style = {}
            needs = ""
            shared_ctx = []
            trust_notes = ""

        raw_mood = data.get("inferred_mood") if data.get("inferred_mood") is not None else data.get("mood")
        if raw_mood is not None and str(raw_mood).strip():
            mapped = _normalize_mood(raw_mood)
            cur_mood = mapped
            raw_mc = data.get("mood_confidence")
            try:
                conf_val = float(raw_mc) if (raw_mc is not None and not isinstance(raw_mc, bool)) else (
                    0.75 if mapped != "neutral" else 0.45
                )
            except (TypeError, ValueError):
                conf_val = 0.75 if mapped != "neutral" else 0.45
            cur_conf = max(0.05, min(0.98, conf_val))
            mood_ts = t

        raw_needs = data.get("current_needs") if data.get("current_needs") is not None else data.get("needs")
        if isinstance(raw_needs, str) and raw_needs.strip():
            needs = _clean_text(raw_needs, 240)

        if isinstance(data.get("comm_style"), dict):
            for k, v in data["comm_style"].items():
                ks = str(k).strip()[:40]
                if not ks:
                    continue
                if ks == "style_notes":
                    existing_notes = _parse_json_list(style.get("style_notes"), limit=MAX_STYLE_NOTES)
                    merged_notes = _parse_json_list(existing_notes + _parse_json_list(v), limit=MAX_STYLE_NOTES)
                    style["style_notes"] = merged_notes
                elif isinstance(v, (bool, int, float, str)):
                    style[ks] = v

        style_note = _clean_text(str(data.get("style_note") or ""), 140)
        if style_note:
            existing_notes = _parse_json_list(style.get("style_notes"), limit=MAX_STYLE_NOTES)
            if style_note.lower() not in {n.lower() for n in existing_notes}:
                existing_notes.append(style_note)
            style["style_notes"] = existing_notes[-MAX_STYLE_NOTES:]

        if data.get("shared_context") is not None:
            new_ctx = _parse_json_list(data.get("shared_context"), limit=MAX_SHARED_CONTEXT)
            shared_ctx = _parse_json_list(shared_ctx + new_ctx, limit=MAX_SHARED_CONTEXT)

        if isinstance(data.get("trust_notes"), str) and data["trust_notes"].strip():
            tn = _clean_text(data["trust_notes"], 300)
            if not trust_notes:
                trust_notes = tn
            elif tn.lower() not in trust_notes.lower():
                trust_notes = _clean_text(f"{trust_notes}; {tn}", 300)

        self._save(
            iid, user_id, cur_mood, cur_conf, mood_ts,
            style, needs, shared_ctx, trust_notes, t,
        )
        return self.get(iid, user_id, now=t)

    def get(self, iid: int, user_id: int, now: float | None = None) -> dict[str, Any]:
        t = self._now(now)
        row = self.store.one(
            "SELECT * FROM mental_models WHERE instance_id=? AND user_id=?",
            iid, user_id,
        )
        if row is None:
            return self._default_model(iid, user_id, t)
        return self._row_to_model(row, t)

    def render_prompt(
        self,
        iid: int,
        user_id: int,
        now: float | None = None,
        max_chars: int = 280,
    ) -> str:
        budget = max(0, int(max_chars))
        if budget < 40:
            return ""
        m = self.get(iid, user_id, now=now)
        parts: list[str] = []

        mood = m["inferred_mood"]
        if mood != "neutral" and m["mood_confidence"] >= 0.35:
            ru = _MOOD_PROMPT_RU.get(mood, mood)
            parts.append(f"настрой — {ru}")

        if m["current_needs"]:
            parts.append(f"сейчас ему важно: {m['current_needs'][:90]}")

        style = m["comm_style"] or {}
        if style.get("prefers_short"):
            parts.append("предпочитает короткие реплики")
        elif float(style.get("humor_rate") or 0.0) >= 0.45 and int(style.get("msg_count") or 0) >= 2:
            parts.append("любит шутить и подкалывать")

        notes = style.get("style_notes")
        if isinstance(notes, list) and notes:
            parts.append(str(notes[-1])[:80])

        if m["trust_notes"] and len(parts) < 3:
            parts.append(m["trust_notes"][:80])

        if not parts:
            return ""

        prefix = "ЧУВСТВО СОБЕСЕДНИКА (учитывай естественно, не озвучивай в лоб): "
        text = prefix + "; ".join(parts) + "."
        if len(text) > budget:
            text = text[: budget - 1].rstrip(" ;,.") + "…"
        return text

    def list_all(self, iid: int, limit: int = 20, now: float | None = None) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        t = self._now(now)
        rows = self.store.all(
            "SELECT * FROM mental_models WHERE instance_id=? ORDER BY updated DESC LIMIT ?",
            iid, lim,
        )
        return [self._row_to_model(r, t) for r in rows]
