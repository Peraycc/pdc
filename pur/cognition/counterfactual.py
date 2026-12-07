"""CounterfactualSimulator: быстрая мысленная прокрутка вариантов реакции.

Работает в два уровня:
- `should_simulate`: дешёвый zero-LLM гейт — в обычной спокойной переписке возвращает False
  (нулевые накладные расходы), срабатывает только при повышенных ставках/риске
  (усталость/стресс/грусть собеседника, тяжёлое настроение Пур, рискованное намерение,
  угроза или низкое здоровье в Minecraft).
- `simulate_options`: 100% детерминированный zero-LLM оценщик вариантов по активным правилам
  `BeliefStore` и недавним `prediction_errors` в домене (через основы Snowball).
- `llm_simulate` / `simulate`: rate-limited `smart`-LLM симуляция (`json_mode=True`) с мягким
  откатом на `simulate_options` при cooldown, `"{}"`, ошибке или офлайне.
"""
from __future__ import annotations

import logging
import math
import re
from collections.abc import Sequence
from typing import Any

from .. import prompts
from ..memory import is_refusal
from ..repeats import content as content_stems, norm as norm_text, words as text_words
from ..textutil import parse_json
from .contracts import is_agi_enabled

log = logging.getLogger("cognition.counterfactual")

DEFAULT_COOLDOWN_SEC = 180.0
MOOD_V_RISK_THRESHOLD = -0.35
ELEVATED_TOM_MOODS = frozenset({"stressed", "sad", "tired"})
DOMAIN_RE = re.compile(r"[^a-z0-9_-]")

_NEG_TOKENS = frozenset({
    "не", "нет", "никогда", "без", "нельзя", "избегать", "избегай",
    "хватит", "перестать", "прекратить", "отказаться", "not", "never", "no",
})

_RISKY_DIALOGUE_RE = re.compile(
    r"(?:обид\w*|поссор\w*|ссор\w*|конфликт\w*|злит\w*|злюсь|разозл\w*|груб\w*|"
    r"упрек\w*|критик\w*|давлен\w*|извин\w*|виноват\w*|серьезн\w*|кризис\w*|"
    r"разрыв\w*|увол\w*|опасн\w*|риск\w*|тревож\w*|паник\w*|боюсь|пережива\w*|"
    r"тяжел\w*|плохо мне|недопоним\w*|на взводе|деликатн\w*|болезненн\w*)",
    re.I,
)

_MC_THREAT_RE = re.compile(
    r"(?:крипер\w*|creeper|скелет\w*|skeleton|зомби|zombie|паук\w*|spider|ведьм\w*|"
    r"эндермен\w*|лав[аеуы]|lava|огонь|fire|угроз\w*|threat|danger|опасн\w*|"
    r"мало хп|low\s*hp|hp\s*[:=<]?\s*(?:[0-9]|10)\b|здоровь\w*\s*(?:низк|мал|крит|[0-9]\b|10\b)|"
    r"атак\w*|урон\w*|смерт\w*|погиб\w*|упал\w*|пропаст\w*|голод\w*|моб\w*)",
    re.I,
)

_RISKY_OPTION_DIALOGUE_RE = re.compile(
    r"(?:резк\w*|груб\w*|подкол\w*|сарка\w*|высме\w*|упрек\w*|обвин\w*|дави\w*|"
    r"настаива\w*|спори\w*|перебива\w*|игнор\w*|обесцен\w*|поуча\w*|насмеш\w*|"
    r"непрошен\w*\s+совет\w*|жёстк\w*|жестк\w*)",
    re.I,
)

_SAFE_OPTION_DIALOGUE_RE = re.compile(
    r"(?:спокойн\w*|мягк\w*|тепл\w*|поддерж\w*|выслуш\w*|уточн\w*|аккуратн\w*|"
    r"бережно|без давлен\w*|коротко|пауз\w*|эмпат\w*|призна\w*\s+ошибк\w*|"
    r"честно|извин\w*)",
    re.I,
)

_RISKY_OPTION_MC_RE = re.compile(
    r"(?:напролом|в лоб|атакова\w*|бросит\w*ся|прыг\w*|в лав\w*|без брон\w*|"
    r"игнор\w*|рискну\w*|продолж\w*\s+копа\w*\s+под\s+собой|ночью\s+в\s+открыт\w*)",
    re.I,
)

_SAFE_OPTION_MC_RE = re.compile(
    r"(?:отойт\w*|отступ\w*|безопасн\w*|укрыт\w*|поест\w*|ед[ауы]|щит\w*|"
    r"факел\w*|провер\w*|осмотре\w*|осторожн\w*|подлеч\w*|flee|eat|shield|retreat)",
    re.I,
)

_PROHIBIT_RULE_RE = re.compile(
    r"(?:\bне\s+\w+|\bнельзя\b|\bизбега\w*|\bбез\s+\w+|\bне\s+стои\w*|\bопасн\w*|\bникогда\s+не\b)",
    re.I,
)

_FALLBACK_SYS = (
    "[COUNTERFACTUAL] Ты модуль внутреннего проигрывания сценариев цифрового персонажа. "
    "Возвращай строго валидный JSON по схеме, без комментариев."
)

_FALLBACK_USER = """[COUNTERFACTUAL] Мысленная прокрутка вариантов реакции персонажа {name}.
СИТУАЦИЯ: {situation}
СОСТОЯНИЕ СОБЕСЕДНИКА (ToM): {tom}
УБЕЖДЕНИЯ И УРОКИ: {beliefs}
НЕДАВНИЕ ОШИБКИ ОЖИДАНИЙ: {errors}
ВАРИАНТЫ РЕАКЦИИ: {options}
Верни строго один JSON-объект:
{{"best_option": "...", "risk": 0.3, "avoid": [], "hint": "..."}}"""


def _clean_domain(domain: str | None) -> str:
    d = DOMAIN_RE.sub("", str(domain or "dialogue").strip().lower())[:32]
    return d or "dialogue"


def _clean_text(text: str | None, limit: int = 260) -> str:
    return " ".join(str(text or "").split()).strip()[:limit]


def _clamp_unit(val: Any, default: float = 0.3) -> float:
    try:
        if isinstance(val, bool) or val is None:
            return default
        f = float(val)
        if not math.isfinite(f):
            return default
        return max(0.0, min(1.0, f))
    except (TypeError, ValueError):
        return default


def _domain_candidates(domain: str) -> list[str]:
    dom = _clean_domain(domain)
    if dom in ("dialogue", "chat", "dm", "group"):
        return ["dialogue", "social", "self", "general"]
    if dom == "general":
        return ["general", "social"]
    return [dom, "general"]


def _extract_negated_stems(text: str) -> set[str]:
    """Основы значимых слов, стоящие в зоне действия отрицания («не шутить», «без давления»)."""
    ws = text_words(text or "")
    out: set[str] = set()
    neg_window = 0
    for w in ws:
        if w in _NEG_TOKENS:
            neg_window = 3
            continue
        if neg_window > 0:
            if len(w) >= 3 and not w.isdigit():
                stems = content_stems(w)
                if stems:
                    out.add(stems[0])
            neg_window -= 1
    return out


def _default_options(domain: str, tom_mood: str = "neutral") -> list[str]:
    dom = _clean_domain(domain)
    if dom == "mc":
        return [
            "оценить обстановку, уйти из опасной зоны и восстановить здоровье",
            "проверить окружение и ресурсы, действовать осторожно",
            "продолжить текущую задачу напрямую без отступления",
        ]
    if tom_mood in ELEVATED_TOM_MOODS:
        return [
            "ответить спокойно, коротко и с живой поддержкой без давления",
            "мягко уточнить, что происходит, не навязывая советов",
            "подколоть или ответить резко по привычке",
        ]
    return [
        "ответить спокойно и по делу, без спешки и давления",
        "аккуратно уточнить детали и проверить ожидания",
        "ответить резко или самоуверенно без проверки",
    ]


def _format_tom(tom: dict[str, Any] | None, tom_hint: str = "") -> str:
    parts: list[str] = []
    if tom_hint and str(tom_hint).strip():
        parts.append(_clean_text(tom_hint, 180))
    if isinstance(tom, dict):
        mood = str(tom.get("inferred_mood") or tom.get("mood") or "").strip().lower()
        if mood and mood != "neutral":
            parts.append(f"настрой={mood}")
        needs = _clean_text(tom.get("current_needs") or tom.get("needs") or "", 100)
        if needs:
            parts.append(f"важно: {needs}")
    return "; ".join(parts) if parts else "(обычное / нет данных)"


class CounterfactualSimulator:
    """Контрфактическая симуляция: быстрый гейт, детерминированный скоринг и rate-limited LLM."""

    def __init__(
        self,
        store: Any,
        clock: Any,
        beliefs: Any = None,
        metacog: Any = None,
        cooldown_sec: float = DEFAULT_COOLDOWN_SEC,
    ):
        self.store = store
        self.clock = clock
        self.beliefs = beliefs
        self.metacog = metacog
        self.cooldown_sec = max(0.0, float(cooldown_sec))
        self._last_llm: dict[int, float] = {}

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def should_simulate(
        self,
        iid: int | float | None = None,
        situation: str = "",
        tom: dict[str, Any] | None = None,
        mood_v: float = 0.0,
        *,
        tom_mood: str | None = None,
        has_risky_intent: bool = False,
        domain: str = "dialogue",
        mc_state: dict[str, Any] | None = None,
    ) -> bool:
        """Вернуть True только при повышенном риске/ставках; в обычном чате — False (0 overhead)."""
        if self.store is not None and not is_agi_enabled(self.store, "agi.counterfactual"):
            return False

        # Поддержка обоих стилей вызова (позиционных и именованных):
        # 1) Protocol: should_simulate(iid, situation, tom=..., mood_v=...)
        # 2) Краткий вызов: should_simulate(mood_v=-0.5, tom_mood="stressed", has_risky_intent=..., domain=...)
        eff_mood_v: Any = mood_v
        eff_situation = situation
        eff_tom = tom
        eff_tom_mood_arg = tom_mood
        eff_risky = has_risky_intent
        eff_domain = domain

        brief_positional = (
            isinstance(iid, float)
            or (isinstance(iid, int) and not isinstance(iid, bool) and iid <= 0)
            or isinstance(tom, bool)
            or isinstance(mood_v, str)
        )
        if brief_positional:
            if iid is not None and not isinstance(iid, bool):
                eff_mood_v = iid
            if situation and eff_tom_mood_arg is None:
                eff_tom_mood_arg = str(situation)
                eff_situation = ""
            if isinstance(tom, bool):
                eff_risky = eff_risky or tom
                eff_tom = None
            if isinstance(mood_v, str) and mood_v.strip():
                eff_domain = mood_v

        if eff_risky:
            return True

        try:
            mv = float(eff_mood_v)
            if math.isfinite(mv) and mv <= MOOD_V_RISK_THRESHOLD:
                return True
        except (TypeError, ValueError):
            pass

        eff_tom_mood = ""
        if eff_tom_mood_arg is not None:
            eff_tom_mood = str(eff_tom_mood_arg).strip().lower()
        elif isinstance(eff_tom, dict):
            raw_m = str(eff_tom.get("inferred_mood") or eff_tom.get("mood") or "").strip().lower()
            conf = eff_tom.get("mood_confidence")
            conf_ok = True
            if conf is not None and not isinstance(conf, bool):
                try:
                    conf_ok = float(conf) >= 0.35
                except (TypeError, ValueError):
                    conf_ok = True
            if conf_ok:
                eff_tom_mood = raw_m

        if eff_tom_mood in ELEVATED_TOM_MOODS:
            return True

        dom = _clean_domain(eff_domain)
        sit_norm = (eff_situation or "").strip().lower().replace("ё", "е")

        if dom == "mc":
            if isinstance(mc_state, dict):
                hp = mc_state.get("hp", mc_state.get("health"))
                try:
                    if hp is not None and not isinstance(hp, bool) and float(hp) <= 10.0:
                        return True
                except (TypeError, ValueError):
                    pass
                if mc_state.get("threat") or mc_state.get("hostiles") or mc_state.get("danger"):
                    return True
            if sit_norm and _MC_THREAT_RE.search(sit_norm):
                return True
            return False

        if sit_norm and _RISKY_DIALOGUE_RE.search(sit_norm):
            return True

        return False

    def _fetch_beliefs(self, iid: int, domain: str, beliefs: Any = None) -> list[dict[str, Any]]:
        bs = beliefs if beliefs is not None else self.beliefs
        doms = _domain_candidates(domain)
        if bs is not None and callable(getattr(bs, "top_for", None)):
            rows = list(bs.top_for(iid, domains=doms, limit=16) or [])
            if len(rows) < 6:
                extra = list(bs.top_for(iid, domains=None, limit=12) or [])
                seen = {r.get("id") for r in rows}
                for r in extra:
                    if r.get("id") not in seen:
                        rows.append(r)
                        seen.add(r.get("id"))
            return rows[:20]

        marks = ",".join("?" * len(doms))
        rows = self.store.all(
            f"SELECT * FROM beliefs WHERE instance_id=? AND status='active' AND replaced_by IS NULL "
            f"AND domain IN ({marks}) ORDER BY confidence DESC, evidence DESC, updated DESC LIMIT 16",
            iid, *doms,
        )
        if len(rows) < 6:
            extra = self.store.all(
                "SELECT * FROM beliefs WHERE instance_id=? AND status='active' AND replaced_by IS NULL "
                "ORDER BY confidence DESC, evidence DESC, updated DESC LIMIT 12",
                iid,
            )
            seen = {r["id"] for r in rows}
            for r in extra:
                if r["id"] not in seen:
                    rows.append(r)
                    seen.add(r["id"])
        return rows[:20]

    def _fetch_errors(self, iid: int, domain: str, metacog: Any = None) -> list[dict[str, Any]]:
        mc = metacog if metacog is not None else self.metacog
        doms = set(_domain_candidates(domain))
        if mc is not None and callable(getattr(mc, "recent_errors", None)):
            rows = list(mc.recent_errors(iid, limit=25) or [])
        else:
            rows = self.store.all(
                "SELECT * FROM prediction_errors WHERE instance_id=? ORDER BY ts DESC, id DESC LIMIT 25",
                iid,
            )
        filtered = [r for r in rows if _clean_domain(r.get("domain")) in doms]
        return filtered[:15]

    def simulate_options(
        self,
        iid: int,
        situation: str,
        options: Sequence[str] | None = None,
        domain: str = "dialogue",
        beliefs: Any = None,
        metacog: Any = None,
        tom: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """100% детерминированный zero-LLM оценщик вариантов против BeliefStore и prediction_errors."""
        dom = _clean_domain(domain)
        tom_mood = ""
        if isinstance(tom, dict):
            tom_mood = str(tom.get("inferred_mood") or tom.get("mood") or "").strip().lower()

        clean_opts: list[str] = []
        seen_opt: set[str] = set()
        for raw_o in (options or ()):
            co = _clean_text(str(raw_o or ""), 180)
            nk = norm_text(co)
            if co and nk and nk not in seen_opt:
                seen_opt.add(nk)
                clean_opts.append(co)
        if not clean_opts:
            clean_opts = _default_options(dom, tom_mood=tom_mood)

        sit_clean = _clean_text(situation, 300)
        sit_norm = sit_clean.lower().replace("ё", "е")
        sit_stems = set(content_stems(sit_clean))

        active_beliefs = self._fetch_beliefs(iid, dom, beliefs=beliefs)
        recent_errors = self._fetch_errors(iid, dom, metacog=metacog)

        # Предразбор правил и ошибок по основам Snowball.
        parsed_beliefs: list[dict[str, Any]] = []
        for b in active_beliefs:
            rule = str(b.get("rule") or "")
            r_stems = set(content_stems(rule))
            if not r_stems:
                continue
            neg_stems = _extract_negated_stems(rule)
            pos_stems = r_stems - neg_stems
            is_prohib = bool(neg_stems) or bool(_PROHIBIT_RULE_RE.search(rule.lower().replace("ё", "е")))
            parsed_beliefs.append({
                "rule": rule,
                "conf": _clamp_unit(b.get("confidence"), 0.6),
                "stems": r_stems,
                "neg_stems": neg_stems,
                "pos_stems": pos_stems,
                "is_prohib": is_prohib,
                "sit_rel": len(sit_stems & r_stems) > 0 if sit_stems else False,
            })

        parsed_errors: list[dict[str, Any]] = []
        for e in recent_errors:
            exp = str(e.get("expected") or "")
            act = str(e.get("actual") or "")
            e_stems = set(content_stems(f"{exp} {act}"))
            if not e_stems:
                continue
            parsed_errors.append({
                "expected": exp,
                "actual": act,
                "surprise": _clamp_unit(e.get("surprise"), 0.6),
                "stems": e_stems,
            })

        base_risk = 0.28
        if tom_mood in ELEVATED_TOM_MOODS:
            base_risk += 0.10
        if dom == "mc" and _MC_THREAT_RE.search(sit_norm):
            base_risk += 0.14
        elif dom != "mc" and _RISKY_DIALOGUE_RE.search(sit_norm):
            base_risk += 0.10

        scored: list[dict[str, Any]] = []
        avoid_candidates: list[tuple[float, str]] = []

        for opt in clean_opts:
            opt_norm = opt.lower().replace("ё", "е")
            opt_stems = set(content_stems(opt))
            opt_neg_stems = _extract_negated_stems(opt)
            opt_aff_stems = opt_stems - opt_neg_stems

            risk = base_risk
            reasons: list[str] = []

            # 1. Базовая лексическая эвристика безопасности / риска варианта.
            if dom == "mc":
                if _RISKY_OPTION_MC_RE.search(opt_norm):
                    risk += 0.24
                    reasons.append("рискованный шаг в Minecraft")
                if _SAFE_OPTION_MC_RE.search(opt_norm):
                    risk -= 0.16
                    reasons.append("бережный и безопасный шаг")
            else:
                if _RISKY_OPTION_DIALOGUE_RE.search(opt_norm):
                    risk += 0.26 if tom_mood in ELEVATED_TOM_MOODS else 0.20
                    reasons.append("высокий риск задеть или усилить напряжение")
                if _SAFE_OPTION_DIALOGUE_RE.search(opt_norm):
                    risk -= 0.15
                    reasons.append("спокойный и тактичный тон")

            # 2. Сопоставление с активными убеждениями (BeliefStore).
            for pb in parsed_beliefs:
                conf = pb["conf"]
                sit_mult = 1.25 if pb["sit_rel"] else 1.0

                # Нарушение запрещающего правила: вариант утверждает то, что правило запрещает.
                violated = opt_aff_stems & pb["neg_stems"]
                if violated:
                    pen = min(0.35, (0.18 + 0.08 * len(violated)) * conf * sit_mult)
                    risk += pen
                    reasons.append(f"противоречит уроку: {pb['rule'][:70]}")
                    avoid_candidates.append((pen + conf * 0.3, pb["rule"][:110]))
                    continue

                # Вариант явно избегает запрещённого (совпадение отрицания с запретом правила).
                respected_prohib = opt_neg_stems & pb["neg_stems"]
                if respected_prohib:
                    bonus = min(0.24, (0.14 + 0.05 * len(respected_prohib)) * conf * sit_mult)
                    risk -= bonus
                    reasons.append(f"учитывает урок: {pb['rule'][:70]}")
                    continue

                # Совпадение с позитивным правилом (или не-запрещённой частью правила).
                pos_overlap = opt_aff_stems & pb["pos_stems"]
                if pos_overlap and not (pb["is_prohib"] and not pb["pos_stems"]):
                    if pb["is_prohib"] and len(pos_overlap) >= 2 and not opt_neg_stems:
                        # Правило в целом предостерегающее и вариант совпадает с его темой без смягчения.
                        pen = min(0.22, 0.14 * conf * sit_mult)
                        risk += pen
                        reasons.append(f"осторожно с уроком: {pb['rule'][:70]}")
                        avoid_candidates.append((pen, pb["rule"][:110]))
                    else:
                        bonus = min(0.22, (0.10 + 0.05 * len(pos_overlap)) * conf * sit_mult)
                        risk -= bonus
                        reasons.append(f"согласуется с уроком: {pb['rule'][:70]}")

            # 3. Сопоставление с недавними ошибками предсказания (prediction_errors).
            for pe in parsed_errors:
                ov = opt_aff_stems & pe["stems"]
                if not ov:
                    continue
                ratio = len(ov) / max(1, min(len(opt_aff_stems), len(pe["stems"])))
                if len(ov) >= 2 or ratio >= 0.45:
                    pen = min(0.32, (0.16 + 0.14 * ratio) * pe["surprise"])
                    risk += pen
                    err_hint = f"похоже на прошлую ошибку ({pe['actual'][:55]})"
                    reasons.append(err_hint)
                    avoid_candidates.append((pen + pe["surprise"] * 0.2, opt[:100]))

            clamped_risk = round(max(0.02, min(0.98, risk)), 4)
            score_val = round(max(0.02, min(0.98, 1.0 - clamped_risk)), 4)
            scored.append({
                "option": opt,
                "score": score_val,
                "risk": clamped_risk,
                "reasons": reasons[:4],
            })
            if clamped_risk >= 0.55:
                avoid_candidates.append((clamped_risk, opt[:100]))

        ranked = sorted(scored, key=lambda x: (x["risk"], -x["score"]))
        best = ranked[0]
        best_opt = best["option"]
        overall_risk = round(max(0.0, min(1.0, float(best["risk"]))), 3)

        # Собираем до 3 уникальных вещей, которых лучше избегать.
        avoid_candidates.sort(key=lambda x: -x[0])
        avoid: list[str] = []
        seen_av: set[str] = set()
        for _, item in avoid_candidates:
            c = _clean_text(item, 120)
            nk = norm_text(c)
            if not c or not nk or nk == norm_text(best_opt) or nk in seen_av:
                continue
            seen_av.add(nk)
            avoid.append(c)
            if len(avoid) >= 3:
                break

        if avoid:
            hint = f"Лучше выбрать: {best_opt[:110]}. Избегать: {avoid[0][:90]}."
        else:
            hint = f"Наиболее спокойный и надёжный ход: {best_opt[:140]}."

        return {
            "best_option": best_opt,
            "risk": overall_risk,
            "avoid": avoid,
            "hint": _clean_text(hint, 220),
            "scores": scored,
            "source": "deterministic",
            "domain": dom,
        }

    async def llm_simulate(
        self,
        iid: int,
        mind: Any,
        situation: str,
        options: Sequence[str] | None = None,
        domain: str = "dialogue",
        tom_hint: str = "",
        force: bool = False,
        *,
        tom: dict[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Rate-limited LLM-симуляция (smart, json_mode=True) с откатом на simulate_options."""
        t = self._now(now)
        cog = getattr(mind, "cognition", None) if mind is not None else None
        bs = self.beliefs or getattr(cog, "beliefs", None)
        mc = self.metacog or getattr(cog, "metacog", None)

        det = self.simulate_options(
            iid, situation, options=options, domain=domain, beliefs=bs, metacog=mc, tom=tom
        )

        if not force:
            if self.store is not None and not is_agi_enabled(self.store, "agi.counterfactual"):
                return det
            last_t = self._last_llm.get(iid)
            if last_t is not None and (t - last_t) < self.cooldown_sec:
                return det

        llm = getattr(mind, "llm", None) if mind is not None else None
        if llm is None or not callable(getattr(llm, "chat", None)):
            return det
        if getattr(mind, "offline", False):
            return det

        dom = _clean_domain(domain)
        active_beliefs = self._fetch_beliefs(iid, dom, beliefs=bs)[:8]
        recent_errors = self._fetch_errors(iid, dom, metacog=mc)[:6]

        beliefs_txt = "\n".join(
            f"- [{b['domain']}] {b['rule']} ({float(b.get('confidence', 0.6)):.2f})"
            for b in active_beliefs
        ) or "(нет)"
        errors_txt = "\n".join(
            f"- ожидала: {e['expected']}; вышло: {e['actual']} (surprise={float(e.get('surprise', 0.5)):.2f})"
            for e in recent_errors
        ) or "(нет)"
        opts_list = [s["option"] for s in det["scores"]]
        options_txt = "\n".join(f"- {o}" for o in opts_list) or "(придумай 2–3 естественных варианта)"

        char = getattr(mind, "char", None)
        char_name = char.name if char is not None else "Пур"
        sys_prompt = getattr(prompts, "COUNTERFACTUAL_SYS", _FALLBACK_SYS)
        user_tpl = getattr(prompts, "COUNTERFACTUAL", _FALLBACK_USER)
        user_prompt = user_tpl.format(
            name=char_name,
            situation=_clean_text(situation, 400) or "(не указана)",
            tom=_format_tom(tom, tom_hint),
            beliefs=beliefs_txt,
            errors=errors_txt,
            options=options_txt,
        )

        try:
            raw = await llm.chat(
                "smart",
                [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_prompt}],
                max_tokens=450,
                temperature=0.35,
                json_mode=True,
            )
        except Exception as e:
            log.warning("контрфактическая симуляция #%s: сбой модели (%s) — фоллбек", iid, str(e)[:140])
            return det

        data = parse_json(raw)
        if not isinstance(data, dict) or not data:
            return det

        best_opt = _clean_text(data.get("best_option") or "", 180)
        hint = _clean_text(data.get("hint") or "", 220)
        if (best_opt and is_refusal(best_opt)) or (hint and is_refusal(hint)):
            return det
        if not best_opt and not hint:
            return det

        raw_avoid = data.get("avoid")
        avoid: list[str] = []
        if isinstance(raw_avoid, list):
            for it in raw_avoid:
                c = _clean_text(str(it or ""), 120)
                if c and not is_refusal(c):
                    avoid.append(c)
                if len(avoid) >= 3:
                    break
        elif isinstance(raw_avoid, str) and raw_avoid.strip() and not is_refusal(raw_avoid):
            avoid = [_clean_text(raw_avoid, 120)]

        risk = round(_clamp_unit(data.get("risk"), det["risk"]), 3)
        self._last_llm[iid] = t

        return {
            "best_option": best_opt or det["best_option"],
            "risk": risk,
            "avoid": avoid or det["avoid"],
            "hint": hint or det["hint"],
            "scores": det["scores"],
            "source": "llm",
            "domain": dom,
        }

    async def simulate(
        self,
        iid: int,
        mind: Any,
        situation: str,
        options: Sequence[str] | None = None,
        tom: dict[str, Any] | None = None,
        now: float | None = None,
        *,
        domain: str = "dialogue",
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Совместимый с CounterfactualProto фасад над llm_simulate."""
        if not force and self.store is not None and not is_agi_enabled(self.store, "agi.counterfactual"):
            return None
        return await self.llm_simulate(
            iid,
            mind,
            situation,
            options=options,
            domain=domain,
            tom_hint="",
            force=force,
            tom=tom,
            now=now,
        )

    def render_prompt(
        self,
        result: dict[str, Any] | None,
        max_chars: int = 240,
    ) -> str:
        """Компактный блок предосторожности для Mind.system_prompt() или McGoalExecutor."""
        budget = max(0, int(max_chars))
        if budget < 30 or not isinstance(result, dict) or not result:
            return ""

        hint = _clean_text(result.get("hint") or "", 180)
        best = _clean_text(result.get("best_option") or "", 140)
        raw_avoid = result.get("avoid") or []
        avoid = [_clean_text(str(x), 80) for x in raw_avoid if str(x or "").strip()][:2]
        risk = _clamp_unit(result.get("risk"), 0.0)

        body = hint or best
        if not body and not avoid:
            return ""

        risk_tag = f" (риск {int(round(risk * 100))}%)" if risk >= 0.55 else ""
        prefix = f"МЫСЛЕННАЯ ПРОВЕРКА{risk_tag}: "
        parts: list[str] = []
        if body:
            parts.append(body.rstrip("."))
        if avoid and "избег" not in body.lower():
            parts.append("избегай: " + ", ".join(avoid))

        text = prefix + "; ".join(parts) + "."
        if len(text) > budget:
            text = text[: budget - 1].rstrip(" ;,.") + "…"
        return text
