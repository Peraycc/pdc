"""DynamicContextRouter: быстрый zero-LLM маршрутизатор когнитивного контекста (< 1 мс).

Определяет режим текущего обращения (`casual`, `emotional`, `technical`, `learning`,
`game`, `group`), распределяет бюджет символов по когнитивным блокам (`allocate`)
и собирает итоговый контекст (`assemble` / `select_blocks` / `render`) с жёстким
соблюдением как поблочных лимитов, так и общего `total_cap` (экономит токены в
обычной болтовне и расширяет нужные слои в сложных, учебных, игровых и эмоциональных
разговорах).
"""
from __future__ import annotations

import re
from typing import Any

MODES: tuple[str, ...] = ("casual", "emotional", "technical", "learning", "game", "group")
VALID_MODES: frozenset[str] = frozenset(MODES)

BLOCK_KEYS: tuple[str, ...] = (
    "workspace",
    "beliefs",
    "learning",
    "tom",
    "social",
    "reasoning",
    "affect",
    "narrative",
    "epistemic",
    "creative",
    "counterfactual",
    "skills",
)

# Порядок ключей в словаре задаёт приоритет включения при упаковке в total_cap.
MODE_BUDGETS: dict[str, dict[str, int]] = {
    "casual": {
        "workspace": 280,
        "beliefs": 180,
        "tom": 180,
        "affect": 120,
        "narrative": 140,
        "creative": 60,
        "epistemic": 0,
        "learning": 0,
        "reasoning": 0,
        "counterfactual": 0,
        "skills": 0,
        "social": 0,
        "total_cap": 900,
    },
    "emotional": {
        "tom": 280,
        "affect": 260,
        "counterfactual": 240,
        "narrative": 280,
        "workspace": 320,
        "beliefs": 220,
        "epistemic": 120,
        "creative": 100,
        "learning": 0,
        "reasoning": 0,
        "skills": 0,
        "social": 0,
        "total_cap": 1650,
    },
    "technical": {
        "learning": 420,
        "epistemic": 280,
        "skills": 280,
        "reasoning": 280,
        "workspace": 320,
        "beliefs": 220,
        "counterfactual": 160,
        "tom": 140,
        "creative": 120,
        "affect": 100,
        "narrative": 100,
        "social": 0,
        "total_cap": 1800,
    },
    "learning": {
        "learning": 450,
        "reasoning": 300,
        "epistemic": 280,
        "narrative": 260,
        "workspace": 300,
        "beliefs": 200,
        "creative": 160,
        "tom": 140,
        "affect": 120,
        "skills": 120,
        "counterfactual": 0,
        "social": 0,
        "total_cap": 1800,
    },
    "game": {
        "skills": 380,
        "beliefs": 280,
        "counterfactual": 260,
        "workspace": 340,
        "reasoning": 200,
        "tom": 160,
        "affect": 140,
        "learning": 120,
        "epistemic": 0,
        "narrative": 0,
        "creative": 0,
        "social": 0,
        "total_cap": 1550,
    },
    "group": {
        "social": 320,
        "workspace": 300,
        "epistemic": 240,
        "affect": 220,
        "beliefs": 200,
        "learning": 180,
        "narrative": 140,
        "creative": 100,
        "reasoning": 0,
        "counterfactual": 0,
        "skills": 0,
        "tom": 0,
        "total_cap": 1350,
    },
}

_GAME_RE = re.compile(
    r"(?:майнкрафт\w*|minecraft|шахмат\w*|lichess|дебют\w*|эндшпил\w*|ферз\w*|рокировк\w*|"
    r"tricky|трики|заклинан\w*|крипер\w*|кирк\w*|алмаз\w*|верстак\w*|сундук\w*|моб(?:а|ов|ы)?\b|"
    r"зомби|скелет\w*|редстоун\w*|биом\w*|незер\w*|крафт\w*|ферм[ауы]\s+желез\w*|"
    r"сыграем\s+в|партию\s+в|твой\s+ход|шах\s+и\s+мат|мат\s+в\s+\d|обвал\s+башн\w*)",
    re.I,
)

_EMOTIONAL_RE = re.compile(
    r"(?:грустн\w*|печальн\w*|устал\w*|выгорел\w*|выгорани\w*|плохо\s+мне|тяжело\s+на\s+душе|"
    r"тревож\w*|паник\w*|боюсь|страшно|одинок\w*|обидно|злюсь|бесит|раздража\w*|стресс\w*|"
    r"депресси\w*|плач\w*|сл[её]з\w*|пережива\w*|расстро\w*|виноват\w*|поссорил\w*|поругал\w*|"
    r"накрыло|нет\s+сил|тяж[её]л\w*\s+ден\w*|выговориться|поддерж\w*\s+меня|больно\s+на\s+душе|"
    r"подавлен\w*|тоск\w*|хреново|паршиво|не\s+вывожу)",
    re.I,
)

_TECHNICAL_RE = re.compile(
    r"(?:python|питон\w*|javascript|typescript|rust|sql(?:ite)?|api\b|http\b|json\b|regex|"
    r"алгоритм\w*|баг[аиов]?\b|ошибк\w*\s+(?:в\s+коде|скрипт|сборк|компиляц|сервер)|traceback|"
    r"exception|резистор\w*|транзистор\w*|конденсатор\w*|закон\w*\s+ома|напряжени\w*|"
    r"сопротивлени\w*|вольт\w*|ампер\w*|ом\b|ком\b|паяльн\w*|пайк\w*|схем[ауые]\b|плат[ауые]\b|"
    r"stm32|esp32|arduino|осциллограф\w*|шим\b|pwm\b|пид\b|сервер\w*|docker|linux|git\b|"
    r"формул\w*|интеграл\w*|производн\w*|уравнени\w*|посчитай|вычисли|расч[её]т\w*|частот\w*|"
    r"килогерц\w*|мегагерц\w*|децибел\w*|прошивк\w*|код[аеу]?\b|скрипт\w*|функци\w*\s+в\s+коде)",
    re.I,
)

_LEARNING_RE = re.compile(
    r"(?:объясни\w*|обьясни\w*|как\s+работает|почему\s+так|что\s+такое|расскажи\s+про|"
    r"хочу\s+понять|разбер[её]мся|разобраться\s+в|научи\w*|изуч\w*|в\s+ч[её]м\s+разниц\w*|"
    r"чем\s+отлича\w*|принцип\s+работы|как\s+устроен\w*|откуда\s+бер[её]тся|зачем\s+нуж(?:ен|на|но|ны)|"
    r"правда\s+ли\s+что|проверь\s+факт|гипотез\w*|теори\w+|поняти\w+|эффект\s+[а-яa-z])",
    re.I,
)

_STRESSED_MOODS: frozenset[str] = frozenset({"sad", "stressed", "tired"})


def _trim_clean(text: str, max_chars: int) -> str:
    s = (text or "").strip()
    if max_chars <= 0 or not s:
        return ""
    if len(s) <= max_chars:
        return s
    if max_chars <= 3:
        return s[:max_chars]
    cut_limit = max_chars - 1
    for sep in ("\n", ". ", "; ", ", ", " "):
        idx = s.rfind(sep, max(1, cut_limit // 2), cut_limit)
        if idx != -1:
            return s[:idx].rstrip(" ;,.\n") + "…"
    return s[:cut_limit].rstrip() + "…"


class DynamicContextRouter:
    """Нулевой по LLM-стоимости классификатор режима и распределитель бюджета контекста."""

    def _score_modes(
        self,
        text: str,
        *,
        is_group: bool = False,
        tom_mood: str = "neutral",
        active_game: str = "",
        has_conflict: bool = False,
    ) -> dict[str, float]:
        norm = (text or "").strip().lower().replace("ё", "е")
        game_flag = bool((active_game or "").strip())
        mood_l = (tom_mood or "neutral").strip().lower()

        game_hits = len(_GAME_RE.findall(norm))
        emo_hits = len(_EMOTIONAL_RE.findall(norm))
        tech_hits = len(_TECHNICAL_RE.findall(norm))
        learn_hits = len(_LEARNING_RE.findall(norm))

        # Математическое выражение с числами и операторами усиливает technical.
        if re.search(r"\d+\s*[\+\-\*/\^=]\s*\d+", norm):
            tech_hits += 1

        scores: dict[str, float] = {m: 0.05 for m in MODES}
        scores["casual"] = 0.55

        if game_flag:
            scores["game"] += 2.6
        if game_hits > 0:
            scores["game"] += 1.25 + 0.55 * min(4, game_hits)

        if emo_hits > 0:
            scores["emotional"] += 1.30 + 0.55 * min(4, emo_hits)
        if mood_l in _STRESSED_MOODS and not is_group:
            scores["emotional"] += 1.45 if (tech_hits == 0 and learn_hits == 0 and not game_flag) else 0.55
        if has_conflict:
            if is_group:
                scores["group"] += 0.6
            elif tech_hits == 0 and learn_hits == 0 and not game_flag:
                scores["emotional"] += 1.35
            else:
                scores["emotional"] += 0.35

        if tech_hits > 0:
            scores["technical"] += 1.15 + 0.55 * min(5, tech_hits)

        if learn_hits > 0:
            # Явный учебный вопрос ("объясни как работает X") побеждает одиночный tech-термин.
            scores["learning"] += 1.40 + 0.70 * min(4, learn_hits)

        if is_group:
            # Групповой чат требует social-блока и tom=0, поэтому group доминирует,
            # кроме случая явной активной игры с игровыми командами.
            scores["group"] = max(scores["group"], 3.5)
            if game_flag and game_hits > 0:
                scores["game"] = scores["group"] + 0.5

        return scores

    def classify(
        self,
        text: str,
        *,
        is_group: bool = False,
        tom_mood: str = "neutral",
        active_game: str = "",
        has_conflict: bool = False,
    ) -> str:
        """Быстро (< 1 мс, без LLM) классифицировать режим обращения."""
        scores = self._score_modes(
            text,
            is_group=is_group,
            tom_mood=tom_mood,
            active_game=active_game,
            has_conflict=has_conflict,
        )
        return max(MODES, key=lambda m: scores[m])

    def allocate(self, mode: str) -> dict[str, int]:
        """Вернуть точные поблочные лимиты символов и `total_cap` для режима."""
        m = str(mode or "casual").strip().lower()
        if m not in MODE_BUDGETS:
            m = "casual"
        return dict(MODE_BUDGETS[m])

    def _pack_blocks(
        self,
        mode: str,
        blocks: dict[str, str],
        total_cap: int,
    ) -> list[tuple[str, str]]:
        alloc = self.allocate(mode)
        cap = max(0, int(total_cap))
        if cap == 0 or not blocks:
            return []

        ordered_keys = [k for k in alloc.keys() if k != "total_cap"]
        extra_keys = [k for k in blocks.keys() if k not in alloc and k != "total_cap"]

        selected: list[tuple[str, str]] = []
        used = 0
        for key in ordered_keys + extra_keys:
            raw = blocks.get(key)
            if not raw or not isinstance(raw, str):
                continue
            text = raw.strip()
            if not text:
                continue
            block_cap = alloc[key] if key in alloc else 200
            if block_cap <= 0:
                continue
            trimmed = _trim_clean(text, block_cap)
            if not trimmed:
                continue

            sep_len = 2 if selected else 0
            remaining = cap - used - sep_len
            if remaining <= 0:
                break
            if len(trimmed) <= remaining:
                selected.append((key, trimmed))
                used += sep_len + len(trimmed)
            elif remaining >= 40 or (not selected and remaining >= 12):
                fitted = _trim_clean(trimmed, remaining)
                if fitted:
                    selected.append((key, fitted))
                    used += sep_len + len(fitted)
                break
        return selected

    def assemble(self, mode: str, blocks: dict[str, str]) -> tuple[str, dict[str, Any]]:
        """Собрать когнитивные блоки с жёстким соблюдением поблочных лимитов и `total_cap`."""
        m = str(mode or "casual").strip().lower()
        if m not in MODE_BUDGETS:
            m = "casual"
        alloc = self.allocate(m)
        total_cap = alloc["total_cap"]
        selected = self._pack_blocks(m, blocks or {}, total_cap)
        combined = "\n\n".join(txt for _, txt in selected)
        if len(combined) > total_cap:
            combined = _trim_clean(combined, total_cap)
        meta = {
            "mode": m,
            "chars": len(combined),
            "total_cap": total_cap,
            "included": [k for k, _ in selected],
        }
        return combined, meta

    # ---------- Реализация ContextRouterProto ----------
    def classify_intent(
        self,
        text: str,
        conv_kind: str = "dm",
        extra: dict[str, Any] | None = None,
    ) -> dict[str, float]:
        """Вернуть распределение весов намерений по всем 6 режимам (`ContextRouterProto`)."""
        ex = extra if isinstance(extra, dict) else {}
        is_group = (str(conv_kind or "dm").strip().lower() == "group") or bool(ex.get("is_group"))
        tom_mood = str(ex.get("tom_mood") or "neutral")
        active_game = str(ex.get("active_game") or "")
        has_conflict = bool(ex.get("has_conflict"))

        raw = self._score_modes(
            text,
            is_group=is_group,
            tom_mood=tom_mood,
            active_game=active_game,
            has_conflict=has_conflict,
        )
        total = sum(raw.values()) or 1.0
        return {m: round(raw[m] / total, 4) for m in MODES}

    def select_blocks(
        self,
        candidates: dict[str, str],
        intent: dict[str, float],
        total_budget: int = 1800,
    ) -> list[tuple[str, str]]:
        """Выбрать и подрезать блоки по вектору `intent` и общему бюджету (`ContextRouterProto`)."""
        if isinstance(intent, dict) and intent:
            valid = {k: float(v) for k, v in intent.items() if k in VALID_MODES}
            mode = max(valid.keys(), key=lambda k: valid[k]) if valid else "casual"
        else:
            mode = "casual"
        alloc = self.allocate(mode)
        eff_cap = min(alloc["total_cap"], max(0, int(total_budget)))
        return self._pack_blocks(mode, candidates or {}, eff_cap)

    def render(
        self,
        candidates: dict[str, str],
        text: str,
        conv_kind: str = "dm",
        total_budget: int = 1800,
        extra: dict[str, Any] | None = None,
    ) -> str:
        """Классифицировать сообщение, отобрать блоки и отрендерить итоговый текст (`ContextRouterProto`)."""
        intent = self.classify_intent(text, conv_kind=conv_kind, extra=extra)
        selected = self.select_blocks(candidates, intent, total_budget=total_budget)
        out = "\n\n".join(txt for _, txt in selected)
        lim = max(0, int(total_budget))
        if len(out) > lim:
            out = _trim_clean(out, lim)
        return out
