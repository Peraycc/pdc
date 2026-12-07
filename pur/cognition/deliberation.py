"""System2Deliberator: выборочное глубокое обдумывание (System 2) перед ответом Пур.

Реализует двухконтурную модель (System 1 / System 2):
- `should_deliberate`: быстрый дешёвый гейт (zero-LLM), который возвращает `False` в обычной
  короткой переписке (чтобы System 1 оставался быстрым и дешёвым) и включается только при
  активном тумблере `agi.system2` и наличии противоречий, стресса/грусти собеседника,
  глубоких вопросов/дилемм или содержательного технического/учебного/эмоционального контекста;
- `deliberate`: per-instance rate-limited (мин. 45с cooldown, если не `force=True`) вызов
  `smart`-LLM (`prompts.SYSTEM2_SYS` / `prompts.SYSTEM2`, `json_mode=True`) с тремя внутренними
  позициями (`logic`, `critic`, `empathy`), итоговым `synthesis` и `tone_hint`. При `"{}"`,
  битом JSON, таймауте или сбое модели спокойно возвращает `None`, чтобы `Mind.think()`
  бесшовно откатился на System 1 без потери ответа;
- `render_prompt`: компактная подсказка по-русски в жёстком бюджете `max_chars` (по умолчанию 320).
"""
from __future__ import annotations

import logging
import math
import re
from collections.abc import Sequence
from typing import Any

from .. import prompts
from ..memory import is_refusal
from ..textutil import parse_json
from .contracts import is_agi_enabled

log = logging.getLogger("cognition.deliberation")

DEFAULT_COOLDOWN_SEC = 45.0
SUBSTANTIVE_MIN_CHARS = 35
CASUAL_SHORT_CHARS = 30
MOOD_V_STRESS_THRESHOLD = -0.5

DEEP_MODES: frozenset[str] = frozenset({"technical", "learning", "emotional"})
SENSITIVE_TOM_MOODS: frozenset[str] = frozenset({"stressed", "sad"})

_DEEP_KEYWORD_PHRASES_RE = re.compile(
    r"(?:как\s+(?:ты\s+)?думаеш\w*|что\s+(?:лучше\s+)?выбрат\w*|плюс\w*\s+и\s+минус\w*|"
    r"за\s+и\s+против|в\s+ч[её]м\s+разниц\w*|помоги\s+разобрат\w*|стоит\s+ли\b|"
    r"дилемм\w*)",
    re.I,
)

_DEEP_KEYWORD_SINGLE_RE = re.compile(
    r"(?:(?<![а-яёa-z0-9_])почему(?![а-яёa-z0-9_])|"
    r"(?<![а-яёa-z0-9_])объясн\w*|"
    r"(?<![а-яёa-z0-9_])сравн\w*|"
    r"(?<![а-яёa-z0-9_])проанализиру\w*|"
    r"(?<![а-яёa-z0-9_])разбер\w*|"
    r"(?<![а-яёa-z0-9_])рассуд\w*)",
    re.I,
)

_FALLBACK_SYS = (
    "[SYSTEM2_DEBATE] Ты модуль глубокого обдумывания (System 2) цифрового персонажа. "
    "Проведи краткий внутренний разбор с позиций логики, критика и эмпатии и верни строго "
    "валидный JSON по схеме, без комментариев."
)

_FALLBACK_USER = """[SYSTEM2_DEBATE] Внутренний разбор (System 2) перед ответом персонажа {name}.
СИТУАЦИЯ: {situation}
СООБЩЕНИЕ СОБЕСЕДНИКА: {user_text}
СОСТОЯНИЕ СОБЕСЕДНИКА (ToM): {tom}
УБЕЖДЕНИЯ И УРОКИ: {beliefs}
ВОЗМОЖНЫЕ ПРОТИВОРЕЧИЯ: {conflicts}
АФФЕКТИВНЫЙ ФОН: {affect}
Верни строго один JSON-объект:
{{"logic": "...", "critic": "...", "empathy": "...", "synthesis": "...", "tone_hint": "..."}}"""


def _clean_text(val: Any, limit: int = 360) -> str:
    return " ".join(str(val or "").split()).strip()[:limit]


def _word_count(text: str) -> int:
    return len(re.findall(r"[a-zа-яё0-9]+", text.lower()))


def _extract_tom_mood(tom: dict[str, Any] | None, tom_mood: str = "") -> str:
    m = str(tom_mood or "").strip().lower()
    if m and m != "neutral":
        return m
    if isinstance(tom, dict):
        raw = str(tom.get("inferred_mood") or tom.get("mood") or "").strip().lower()
        conf = tom.get("mood_confidence")
        if conf is not None and not isinstance(conf, bool):
            try:
                if float(conf) < 0.35:
                    return m or "neutral"
            except (TypeError, ValueError):
                pass
        if raw:
            return raw
    return m or "neutral"


def _format_tom(tom: dict[str, Any] | None, tom_hint: str = "") -> str:
    parts: list[str] = []
    h = _clean_text(tom_hint, 220)
    if h:
        parts.append(h)
    if isinstance(tom, dict):
        mood = str(tom.get("inferred_mood") or tom.get("mood") or "").strip().lower()
        if mood and mood != "neutral":
            parts.append(f"настрой={mood}")
        needs = _clean_text(tom.get("current_needs") or tom.get("needs") or "", 120)
        if needs:
            parts.append(f"потребность: {needs}")
        style = _clean_text(tom.get("style_note") or "", 100)
        if style:
            parts.append(f"стиль: {style}")
    return "; ".join(parts) if parts else "(обычное / нет данных)"


def _format_beliefs(beliefs: Sequence[Any] | None, beliefs_hint: str = "") -> str:
    lines: list[str] = []
    h = _clean_text(beliefs_hint, 360)
    if h:
        lines.append(h)
    if isinstance(beliefs, str):
        bs = _clean_text(beliefs, 360)
        if bs and bs != h:
            lines.append(bs)
    elif isinstance(beliefs, Sequence):
        for item in list(beliefs)[:8]:
            if isinstance(item, dict):
                dom = str(item.get("domain") or "general").strip()
                rule = _clean_text(item.get("rule") or item.get("text") or "", 140)
                if rule:
                    lines.append(f"- [{dom}] {rule}")
            else:
                s = _clean_text(item, 140)
                if s:
                    lines.append(f"- {s}")
    return "\n".join(lines) if lines else "(нет)"


def _format_conflicts(conflicts: Sequence[Any] | None, conflicts_hint: str = "") -> str:
    lines: list[str] = []
    h = _clean_text(conflicts_hint, 360)
    if h:
        lines.append(h)
    if isinstance(conflicts, str):
        cs = _clean_text(conflicts, 360)
        if cs and cs != h:
            lines.append(cs)
    elif isinstance(conflicts, Sequence):
        for item in list(conflicts)[:5]:
            if isinstance(item, dict):
                src = str(item.get("source") or "memory").strip()
                reason = str(item.get("reason") or "conflict").strip()
                txt = _clean_text(item.get("text") or item.get("claim") or "", 150)
                if txt:
                    lines.append(f"- [{src}:{reason}] {txt}")
            else:
                s = _clean_text(item, 150)
                if s:
                    lines.append(f"- {s}")
    return "\n".join(lines) if lines else "(нет)"


class System2Deliberator:
    """Глубокий внутренний разбор (System 2: логика / критик / эмпатия -> синтез)."""

    def __init__(
        self,
        store: Any,
        clock: Any,
        cooldown_sec: float = DEFAULT_COOLDOWN_SEC,
    ):
        self.store = store
        self.clock = clock
        self.cooldown_sec = max(0.0, float(cooldown_sec))
        self._last_run: dict[int, float] = {}

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def should_deliberate(
        self,
        iid_or_text: int | str = "",
        user_text: str = "",
        tom: dict[str, Any] | None = None,
        conflicts: Sequence[Any] | None = None,
        mood_v: float = 0.0,
        *,
        mode: str = "casual",
        tom_mood: str = "neutral",
        has_conflict: bool = False,
        is_group: bool = False,
        text: str | None = None,
    ) -> bool:
        """Вернуть True только когда оправдан вызов System 2; на коротком бытовом чате — False.

        Поддерживает оба стиля вызова:
        - `DeliberationProto`: `should_deliberate(iid, user_text, tom=..., conflicts=..., mood_v=...)`
        - краткий: `should_deliberate(text, mode="casual", tom_mood="neutral", has_conflict=False, is_group=False)`
        """
        if self.store is not None and not is_agi_enabled(self.store, "agi.system2"):
            return False

        if isinstance(iid_or_text, str):
            raw_text = text if text is not None else iid_or_text
        else:
            raw_text = text if text is not None else user_text

        clean = _clean_text(raw_text, 2000)
        norm = clean.lower().replace("ё", "е")

        eff_conflict = bool(has_conflict) or bool(conflicts)
        eff_tom_mood = _extract_tom_mood(tom, tom_mood)
        eff_mode = str(mode or "casual").strip().lower()

        if eff_conflict:
            return True

        if eff_tom_mood in SENSITIVE_TOM_MOODS and bool(clean):
            return True

        try:
            mv = float(mood_v)
            if math.isfinite(mv) and mv <= MOOD_V_STRESS_THRESHOLD and len(clean) >= 10:
                return True
        except (TypeError, ValueError):
            pass

        if not clean:
            return False

        # Явные маркеры глубокого рассуждения / сравнения / дилеммы.
        if _DEEP_KEYWORD_PHRASES_RE.search(norm):
            if not is_group or len(clean) >= CASUAL_SHORT_CHARS:
                return True
        if _DEEP_KEYWORD_SINGLE_RE.search(norm):
            # Одиночное однословное «почему?» в обычном чате оставляем быстрому System 1.
            if _word_count(norm) >= 2 and (not is_group or len(clean) >= CASUAL_SHORT_CHARS):
                return True

        # Короткий бытовой чат без конфликта, стресса и глубоких вопросов — всегда System 1.
        if len(clean) < CASUAL_SHORT_CHARS:
            return False

        # Содержательный технический / учебный / эмоциональный контекст.
        if eff_mode in DEEP_MODES and len(clean) >= SUBSTANTIVE_MIN_CHARS:
            return True

        return False

    async def deliberate(
        self,
        iid: int,
        mind: Any,
        *args: Any,
        situation: str | None = None,
        user_text: str | None = None,
        tom: dict[str, Any] | None = None,
        beliefs: Sequence[Any] | None = None,
        conflicts: Sequence[Any] | None = None,
        affect: str = "",
        now: float | None = None,
        tom_hint: str = "",
        beliefs_hint: str = "",
        conflicts_hint: str = "",
        affect_hint: str = "",
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Провести внутренний разбор System 2 через `smart`-LLM с rate-limit и откатом в `None`.

        Поддерживает оба стиля вызова:
        - `DeliberationProto`: `deliberate(iid, mind, situation, user_text, tom=..., beliefs=..., conflicts=..., affect=..., now=...)`
        - краткий: `deliberate(iid, mind, user_text, situation=..., tom_hint=..., beliefs_hint=..., conflicts_hint=..., affect_hint=..., force=...)`
        """
        eff_situation = situation
        eff_user_text = user_text
        eff_tom = tom
        eff_beliefs = beliefs
        eff_conflicts = conflicts
        eff_affect = affect
        eff_now = now

        if len(args) == 1:
            if eff_user_text is None:
                eff_user_text = str(args[0] or "")
            elif eff_situation is None:
                eff_situation = str(args[0] or "")
        elif len(args) >= 2:
            if eff_situation is None:
                eff_situation = str(args[0] or "")
            if eff_user_text is None:
                eff_user_text = str(args[1] or "")
            if len(args) >= 3 and eff_tom is None:
                eff_tom = args[2]
            if len(args) >= 4 and eff_beliefs is None:
                eff_beliefs = args[3]
            if len(args) >= 5 and eff_conflicts is None:
                eff_conflicts = args[4]
            if len(args) >= 6 and not eff_affect:
                eff_affect = str(args[5] or "")
            if len(args) >= 7 and eff_now is None:
                eff_now = args[6]

        clean_user = _clean_text(eff_user_text or "", 1200)
        if not clean_user:
            return None

        t = self._now(eff_now)

        if not force:
            if self.store is not None and not is_agi_enabled(self.store, "agi.system2"):
                return None
            last_t = self._last_run.get(int(iid))
            if last_t is not None and (t - last_t) < self.cooldown_sec:
                return None

        llm = getattr(mind, "llm", None) if mind is not None else None
        if llm is None or not callable(getattr(llm, "chat", None)):
            return None
        if getattr(mind, "offline", False):
            return None

        char = getattr(mind, "char", None)
        char_name = char.name if char is not None else "Пур"

        affect_parts = [p for p in (_clean_text(eff_affect, 220), _clean_text(affect_hint, 220)) if p]
        affect_txt = "; ".join(dict.fromkeys(affect_parts)) or "(нейтральный)"

        sys_prompt = getattr(prompts, "SYSTEM2_SYS", _FALLBACK_SYS)
        user_tpl = getattr(prompts, "SYSTEM2", _FALLBACK_USER)
        user_prompt = user_tpl.format(
            name=char_name,
            situation=_clean_text(eff_situation or "", 400) or "(обычный диалог)",
            user_text=clean_user,
            tom=_format_tom(eff_tom, tom_hint),
            beliefs=_format_beliefs(eff_beliefs, beliefs_hint),
            conflicts=_format_conflicts(eff_conflicts, conflicts_hint),
            affect=affect_txt,
        )

        try:
            raw = await llm.chat(
                "smart",
                [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_prompt}],
                max_tokens=500,
                temperature=0.4,
                json_mode=True,
            )
        except Exception as e:
            log.warning("System 2 разбор #%s не удался: %s", iid, str(e)[:160])
            return None

        data = parse_json(raw) if raw else None
        if not isinstance(data, dict) or not data:
            return None

        logic = _clean_text(data.get("logic") or "", 260)
        critic = _clean_text(data.get("critic") or "", 260)
        empathy = _clean_text(data.get("empathy") or "", 260)
        synthesis = _clean_text(data.get("synthesis") or "", 360)
        tone_hint = _clean_text(data.get("tone_hint") or "", 120)

        for field_val in (synthesis, logic, critic, empathy):
            if field_val and is_refusal(field_val):
                return None

        if not synthesis:
            pieces = [p for p in (logic, empathy, critic) if p]
            if not pieces:
                return None
            synthesis = _clean_text(" ".join(pieces[:2]), 320)

        self._last_run[int(iid)] = t
        return {
            "logic": logic,
            "critic": critic,
            "empathy": empathy,
            "synthesis": synthesis,
            "tone_hint": tone_hint,
        }

    def render_prompt(
        self,
        result: dict[str, Any] | None,
        max_chars: int = 320,
    ) -> str:
        """Сформировать компактную подсказку System 2 для системного промпта `Mind.think()`."""
        budget = max(0, int(max_chars))
        if budget < 30 or not isinstance(result, dict) or not result:
            return ""

        synthesis = _clean_text(result.get("synthesis") or "", 240)
        tone = _clean_text(result.get("tone_hint") or "", 80)
        critic = _clean_text(result.get("critic") or "", 120)
        logic = _clean_text(result.get("logic") or "", 120)

        body = synthesis or logic
        if not body and not tone and not critic:
            return ""

        prefix = "ВНУТРЕННИЙ РАЗБОР (System 2): "
        parts: list[str] = []
        if body:
            parts.append(body.rstrip("."))
        if tone:
            parts.append(f"тон — {tone.rstrip('.')}")
        if critic:
            candidate = prefix + "; ".join(parts + [f"риск: {critic.rstrip('.')}"]) + "."
            if len(candidate) <= budget:
                parts.append(f"риск: {critic.rstrip('.')}")

        text = prefix + "; ".join(parts) + "."
        if len(text) > budget:
            text = text[: budget - 1].rstrip(" ;,.-") + "…"
        return text
