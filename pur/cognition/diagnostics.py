"""SelfDiagnostics: ежедневная самодиагностика Пур и динамическое масштабирование бюджета.

Агрегирует за последние 24 часа:
- результаты правил `Audit(mind).run(iid, since=now-86400)` (ошибки и странности);
- телеметрию `llm_calls`: общее число вызовов, долю сбоев, всплески 503/таймаутов и
  проблемные модели (`calls >= 3` и `fail_rate >= 0.4`);
- число ошибок предсказания `prediction_errors` за 24 ч;
- успешность активных процедурных навыков `skills`;
- текущее настроение `LifeSim` (`v`, `a`).

Вычисляет динамический `budget_scale` в `[0.25, 1.0]` (снижает фоновую нагрузку при
сбоях/503-всплесках и плавно восстанавливает к `1.0` на здоровых сутках), сохраняет
дневную строку в `diagnostics_log(instance_id, day)` и отдаёт историю `timeline`/`history`.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from .contracts import is_agi_enabled

log = logging.getLogger("cognition.diagnostics")

BUDGET_MIN = 0.25
BUDGET_MAX = 1.0
PROBLEM_MODEL_MIN_CALLS = 3
PROBLEM_MODEL_FAIL_RATE = 0.40

_SPIKE_ERR_RE = re.compile(
    r"(?:\b503\b|\b502\b|\b504\b|\b429\b|\b529\b|таймаут|timeout|timed\s*out|overloaded|unavailable)",
    re.I,
)


def _clamp_scale(val: Any, default: float = 1.0) -> float:
    try:
        if isinstance(val, bool) or val is None:
            return default
        return round(max(BUDGET_MIN, min(BUDGET_MAX, float(val))), 4)
    except (TypeError, ValueError):
        return default


def _parse_models(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str) and raw.strip():
        try:
            v = json.loads(raw)
            if isinstance(v, list):
                return [str(x).strip() for x in v if str(x).strip()]
        except ValueError:
            pass
    return []


def _is_503_or_timeout(err: Any) -> bool:
    if not err:
        return False
    return bool(_SPIKE_ERR_RE.search(str(err)))


def _model_label(model: Any, provider: Any) -> str:
    m = str(model or "").strip()
    p = str(provider or "").strip().lower()
    if not m:
        return "unknown"
    if p and p not in ("main", "stub"):
        return f"{m}@{p}"
    return m


class SelfDiagnostics:
    """Ежедневная самодиагностика и адаптивный бюджет фоновых когнитивных вызовов."""

    def __init__(self, store: Any, clock: Any):
        self.store = store
        self.clock = clock

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def _has_table(self, name: str) -> bool:
        return bool(
            self.store.val(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                name,
            )
        )

    def _row_to_dict(self, row: dict[str, Any]) -> dict[str, Any]:
        d = dict(row)
        d["problem_models"] = _parse_models(d.get("problem_models"))
        d["budget_scale"] = _clamp_scale(d.get("budget_scale"), default=1.0)
        d["llm_fail_rate"] = round(float(d.get("llm_fail_rate") or 0.0), 4)
        d["avg_mood_v"] = round(float(d.get("avg_mood_v") or 0.0), 4)
        d["avg_mood_a"] = round(float(d.get("avg_mood_a") if d.get("avg_mood_a") is not None else 0.3), 4)
        d["skill_success_rate"] = round(float(d.get("skill_success_rate") or 0.0), 4)
        d["audit_errors"] = int(d.get("audit_errors") or 0)
        d["audit_oddities"] = int(d.get("audit_oddities") or 0)
        d["llm_calls"] = int(d.get("llm_calls") or 0)
        d["pred_errors"] = int(d.get("pred_errors") or 0)
        d["ts"] = float(d.get("ts") or 0.0)
        return d

    def _read_mood(self, iid: int, mind: Any) -> tuple[float, float]:
        sim = getattr(mind, "sim", None) if mind is not None else None
        if sim is not None:
            try:
                st = sim.get(iid)
                mood = st.get("mood") if isinstance(st, dict) else None
                if isinstance(mood, dict):
                    return (
                        round(float(mood.get("v", 0.0)), 4),
                        round(float(mood.get("a", 0.3)), 4),
                    )
            except Exception:
                log.debug("не удалось прочитать настроение из sim", exc_info=True)
        try:
            inst_st = self.store.get_state("instances", iid) or {}
            life = inst_st.get("life") if isinstance(inst_st, dict) else None
            mood = life.get("mood") if isinstance(life, dict) else None
            if isinstance(mood, dict):
                return (
                    round(float(mood.get("v", 0.0)), 4),
                    round(float(mood.get("a", 0.3)), 4),
                )
        except Exception:
            pass
        return 0.0, 0.3

    def _compute_budget_scale(
        self,
        prev_scale: float,
        total_calls: int,
        fail_rate: float,
        spike_count: int,
        spike_rate: float,
    ) -> float:
        has_503_spike = total_calls >= 3 and spike_count >= 3 and spike_rate >= 0.35
        if total_calls >= 2 and (fail_rate >= 0.75 or (spike_count >= 3 and spike_rate >= 0.75)):
            return 0.25
        if total_calls >= 2 and (fail_rate >= 0.50 or has_503_spike):
            return 0.35
        if total_calls >= 2 and fail_rate >= 0.30:
            return 0.60
        # Плавное восстановление к 1.0 на стабильных сутках.
        if prev_scale < BUDGET_MAX:
            step = max(0.20, (BUDGET_MAX - prev_scale) * 0.5)
            return _clamp_scale(min(BUDGET_MAX, prev_scale + step), default=1.0)
        return 1.0

    def run_daily(
        self,
        iid: int,
        mind: Any = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Собрать суточные метрики здоровья, пересчитать budget_scale и записать в `diagnostics_log`."""
        t = self._now(now)
        since = t - 86400.0
        day = self.clock.local(t).strftime("%Y-%m-%d")

        # 1. Детерминированный аудит жизни (если передан mind с sim).
        audit_errors = 0
        audit_oddities = 0
        if mind is not None and getattr(mind, "sim", None) is not None:
            try:
                from ..audit import Audit
                report = Audit(mind).run(iid, since=since, until=t)
                for f in report.get("findings") or []:
                    lvl = f.get("level")
                    if lvl in ("ошибка", "противоречие"):
                        audit_errors += 1
                    elif lvl == "странно":
                        audit_oddities += 1
            except Exception:
                log.warning("самодиагностика #%s: ошибка запуска Audit", iid, exc_info=True)

        # 2. Агрегация llm_calls за 24 часа.
        total_calls = 0
        failed_calls = 0
        spike_count = 0
        per_model: dict[str, list[int]] = {}  # label -> [total, failed]
        if self._has_table("llm_calls"):
            call_rows = self.store.all(
                "SELECT model, provider, ok, err FROM llm_calls WHERE ts>=? AND ts<=?",
                since, t,
            )
            total_calls = len(call_rows)
            for r in call_rows:
                ok_flag = bool(int(r["ok"] or 0))
                lbl = _model_label(r.get("model"), r.get("provider"))
                rec = per_model.setdefault(lbl, [0, 0])
                rec[0] += 1
                if not ok_flag:
                    failed_calls += 1
                    rec[1] += 1
                    if _is_503_or_timeout(r.get("err")):
                        spike_count += 1

        llm_fail_rate = round(failed_calls / total_calls, 4) if total_calls else 0.0
        spike_rate = round(spike_count / total_calls, 4) if total_calls else 0.0

        problem_ranked: list[tuple[float, int, str]] = []
        for lbl, (cnt, fails) in per_model.items():
            if cnt >= PROBLEM_MODEL_MIN_CALLS:
                fr = fails / cnt
                if fr >= PROBLEM_MODEL_FAIL_RATE:
                    problem_ranked.append((fr, cnt, lbl))
        problem_ranked.sort(key=lambda x: (-x[0], -x[1], x[2]))
        problem_models = [lbl for _, _, lbl in problem_ranked]

        # 3. Ошибки предсказания за 24 ч.
        pred_errors = 0
        if self._has_table("prediction_errors"):
            pred_errors = int(
                self.store.val(
                    "SELECT COUNT(*) FROM prediction_errors WHERE instance_id=? AND ts>=? AND ts<=?",
                    iid, since, t,
                ) or 0
            )

        # 4. Успешность процедурных навыков.
        skill_success_rate = 0.0
        if self._has_table("skills"):
            sk_row = self.store.one(
                "SELECT COALESCE(SUM(success_count), 0) AS s, COALESCE(SUM(fail_count), 0) AS f "
                "FROM skills WHERE instance_id=? AND status='active'",
                iid,
            )
            if sk_row is not None:
                s = int(sk_row["s"] or 0)
                f = int(sk_row["f"] or 0)
                if s + f > 0:
                    skill_success_rate = round(s / (s + f), 4)

        # 5. Настроение LifeSim.
        avg_mood_v, avg_mood_a = self._read_mood(iid, mind)

        # 6. Расчёт динамического budget_scale с опорой на предыдущие сутки.
        prev_row = self.store.one(
            "SELECT budget_scale FROM diagnostics_log "
            "WHERE instance_id=? AND day<? ORDER BY day DESC, ts DESC, id DESC LIMIT 1",
            iid, day,
        )
        prev_scale = _clamp_scale(prev_row["budget_scale"], default=1.0) if prev_row is not None else 1.0
        scale = self._compute_budget_scale(
            prev_scale, total_calls, llm_fail_rate, spike_count, spike_rate,
        )

        # 7. Короткая сводка по-русски.
        parts = [
            f"LLM: {total_calls} вызовов (сбои {round(llm_fail_rate * 100)}%)",
            f"аудит: {audit_errors} ош. / {audit_oddities} стр.",
            f"бюджет: {scale:.2f}",
        ]
        if problem_models:
            parts.append("проблемные модели: " + ", ".join(problem_models[:3]))
        summary = "; ".join(parts)[:300]

        self.store.run(
            "INSERT INTO diagnostics_log("
            "instance_id, day, audit_errors, audit_oddities, llm_calls, llm_fail_rate, "
            "avg_mood_v, avg_mood_a, pred_errors, skill_success_rate, "
            "budget_scale, problem_models, summary, ts"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(instance_id, day) DO UPDATE SET "
            "audit_errors=excluded.audit_errors, "
            "audit_oddities=excluded.audit_oddities, "
            "llm_calls=excluded.llm_calls, "
            "llm_fail_rate=excluded.llm_fail_rate, "
            "avg_mood_v=excluded.avg_mood_v, "
            "avg_mood_a=excluded.avg_mood_a, "
            "pred_errors=excluded.pred_errors, "
            "skill_success_rate=excluded.skill_success_rate, "
            "budget_scale=excluded.budget_scale, "
            "problem_models=excluded.problem_models, "
            "summary=excluded.summary, "
            "ts=excluded.ts",
            iid, day, audit_errors, audit_oddities, total_calls, llm_fail_rate,
            avg_mood_v, avg_mood_a, pred_errors, skill_success_rate,
            scale, json.dumps(problem_models, ensure_ascii=False), summary, t,
        )

        row = self.store.one(
            "SELECT * FROM diagnostics_log WHERE instance_id=? AND day=?",
            iid, day,
        )
        out = self._row_to_dict(row) if row is not None else {
            "instance_id": int(iid),
            "day": day,
            "audit_errors": audit_errors,
            "audit_oddities": audit_oddities,
            "llm_calls": total_calls,
            "llm_fail_rate": llm_fail_rate,
            "avg_mood_v": avg_mood_v,
            "avg_mood_a": avg_mood_a,
            "pred_errors": pred_errors,
            "skill_success_rate": skill_success_rate,
            "budget_scale": scale,
            "problem_models": problem_models,
            "summary": summary,
            "ts": t,
        }
        out["spike_503_rate"] = spike_rate
        return out

    def collect_daily(
        self,
        iid: int,
        mind: Any,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Алиас контракта `SelfDiagnosticsProto.collect_daily` -> `run_daily`."""
        return self.run_daily(iid, mind, now=now)

    def latest(self, iid: int) -> dict[str, Any] | None:
        """Вернуть последнюю запись самодиагностики для инстанса."""
        row = self.store.one(
            "SELECT * FROM diagnostics_log WHERE instance_id=? "
            "ORDER BY day DESC, ts DESC, id DESC LIMIT 1",
            iid,
        )
        return self._row_to_dict(row) if row is not None else None

    def current_budget_scale(self, iid: int) -> float:
        """Текущий множитель бюджета в `[0.25, 1.0]` (или `1.0`, если записей нет / `agi.auto_budget` выключен)."""
        if not is_agi_enabled(self.store, "agi.auto_budget"):
            return 1.0
        row = self.latest(iid)
        if row is None:
            return 1.0
        return _clamp_scale(row.get("budget_scale"), default=1.0)

    def budget_scale(self, iid: int, now: float | None = None) -> float:
        """Алиас контракта `SelfDiagnosticsProto.budget_scale` -> `current_budget_scale`."""
        return self.current_budget_scale(iid)

    def timeline(self, iid: int, days: int = 7) -> list[dict[str, Any]]:
        """История самодиагностики за последние `days` дней в хронологическом порядке (от старых к новым)."""
        lim = max(0, int(days))
        if lim == 0:
            return []
        rows = self.store.all(
            "SELECT * FROM diagnostics_log WHERE instance_id=? "
            "ORDER BY day DESC, ts DESC, id DESC LIMIT ?",
            iid, lim,
        )
        rows.reverse()
        return [self._row_to_dict(r) for r in rows]

    def history(self, iid: int, days: int = 14) -> list[dict[str, Any]]:
        """Алиас контракта `SelfDiagnosticsProto.history` -> `timeline`."""
        return self.timeline(iid, days=days)
