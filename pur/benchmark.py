"""Multi-Model AGI Benchmark Engine для PUR.

Позволяет сравнивать несколько LLM-моделей на одних и тех же когнитивных сценариях
(с единым нейтральным судьёй `judge_model`), считать композитный AGI Score (0..100),
разбивку по категориям, рекомендовать лучшую пару `MODEL_CHAT` + `MODEL_SMART` и
сохранять отчёты в `reports/benchmark-YYYYMMDD-HHMMSS.{md,json}`.
"""
from __future__ import annotations

import inspect
import json
import logging
import re
import statistics
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .scenarios import ROOT, Runner, load

log = logging.getLogger("benchmark")

SUITES: tuple[str, ...] = ("quick", "agi", "core", "all")

_REPORT_NAME_RE = re.compile(r"^benchmark-\d{8}-\d{6}(?:-\d+)?(?:\.json)?$")

# Ориентировочная стоимость на RelayModels / OpenAI-совместимых шлюзах: (вход ₽/1M, выход ₽/1M).
RELAY_PRICES_RUB_PER_1M: dict[str, tuple[float, float]] = {
    "deepseek-v4-flash": (18.0, 54.0),
    "deepseek-v4-pro": (60.0, 180.0),
    "deepseek-chat": (25.0, 75.0),
    "deepseek-reasoner": (55.0, 210.0),
    "gpt-6-sol": (150.0, 600.0),
    "gpt-5-mini": (25.0, 150.0),
    "gpt-5": (125.0, 1000.0),
    "gpt-4o-mini": (15.0, 60.0),
    "gpt-4o": (250.0, 1000.0),
    "claude-sonnet-4": (300.0, 1500.0),
    "claude-3.5-sonnet": (300.0, 1500.0),
    "gemini-2.5-flash": (15.0, 60.0),
    "gemini-2.5-pro": (125.0, 1000.0),
    "qwen-2.5-72b": (35.0, 90.0),
    "qwen3-235b": (45.0, 140.0),
}

_CHAT_CATEGORIES: tuple[str, ...] = ("tom", "affect", "core", "beliefs", "narrative", "prospective")
_SMART_CATEGORIES: tuple[str, ...] = ("tools", "epistemic", "reasoning", "system2", "learning", "metacog", "goals")


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def estimate_cost_rub(model: str | None, prompt_tokens: int, completion_tokens: int) -> float | None:
    """Оценить примерную стоимость прогона в рублях на RelayModels, если модель есть в справочнике."""
    if not model:
        return None
    base = str(model).strip().split("@", 1)[0].strip().lower()
    if not base:
        return None
    rate = RELAY_PRICES_RUB_PER_1M.get(base)
    if rate is None:
        for key, pair in sorted(RELAY_PRICES_RUB_PER_1M.items(), key=lambda kv: -len(kv[0])):
            if base.startswith(key):
                rate = pair
                break
    if rate is None:
        return None
    in_rub, out_rub = rate
    cost = (max(0, int(prompt_tokens)) * in_rub + max(0, int(completion_tokens)) * out_rub) / 1_000_000.0
    return round(cost, 4)


def _extract_result_metrics(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Подсчитать базовые агрегаты для списка результатов (всей модели или одной категории)."""
    total = len(results)
    if total == 0:
        return {
            "agi_score": 0.0,
            "passed": 0,
            "total": 0,
            "pass_rate": 0.0,
            "det_passed": 0,
            "det_total": 0,
            "det_pass_rate": 0.0,
            "avg_judge": None,
            "json_clean_rate": 0.0,
            "avg_sec": 0.0,
            "p50_sec": 0.0,
            "error_rate": 0.0,
            "errors_count": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "components": {"judge": 0.0, "rules": 0.0, "json": 0.0, "speed_reliability": 0.0},
        }

    passed = sum(1 for r in results if r.get("ok"))
    det_passed = 0
    det_total = 0
    judge_scores: list[float] = []
    json_rates: list[float] = []
    took_list: list[float] = []
    error_scenarios = 0
    errors_count = 0
    prompt_tokens = 0
    completion_tokens = 0

    for r in results:
        checks = r.get("checks") or []
        det_checks = [(bool(ok), str(w)) for ok, w in checks if not str(w).startswith("судья:")]
        judge_checks = [(bool(ok), str(w)) for ok, w in checks if str(w).startswith("судья:")]

        errs = r.get("errors") or []
        crashed_empty = bool(errs) and r.get("calls") == 0

        if det_checks:
            if crashed_empty:
                det_total += len(det_checks)
            else:
                det_passed += sum(1 for ok, _ in det_checks if ok)
                det_total += len(det_checks)
        elif r.get("checks_total"):
            if crashed_empty:
                det_total += int(r.get("checks_total") or 1)
            else:
                det_passed += int(r.get("checks_passed") or 0)
                det_total += int(r.get("checks_total") or 0)
        else:
            det_passed += 0 if crashed_empty else (1 if r.get("ok") else 0)
            det_total += 1

        j_val: float | None = None
        raw_js = r.get("judge_score")
        if raw_js is not None and not isinstance(raw_js, bool):
            try:
                j_val = _clamp(float(raw_js), 0.0, 5.0)
            except (TypeError, ValueError):
                j_val = None
        elif isinstance(r.get("judge"), dict) and r["judge"].get("score") is not None:
            raw_v = r["judge"]["score"]
            if not isinstance(raw_v, bool):
                try:
                    j_val = _clamp(float(raw_v), 0.0, 5.0)
                except (TypeError, ValueError):
                    j_val = None
        elif judge_checks:
            j_val = 5.0 if all(ok for ok, _ in judge_checks) else 0.0

        if j_val is not None:
            judge_scores.append(j_val)

        if errs:
            error_scenarios += 1
            errors_count += len(errs)

        if "json_clean_rate" in r and r["json_clean_rate"] is not None:
            try:
                json_rates.append(_clamp(float(r["json_clean_rate"]), 0.0, 1.0))
            except (TypeError, ValueError):
                json_rates.append(0.0 if errs else 1.0)
        else:
            json_rates.append(0.0 if errs else (1.0 if r.get("ok") else 0.0))

        try:
            took_list.append(max(0.0, float(r.get("took") or 0.0)))
        except (TypeError, ValueError):
            took_list.append(0.0)

        prompt_tokens += max(0, int(r.get("prompt_tokens") or 0))
        completion_tokens += max(0, int(r.get("completion_tokens") or 0))

    det_rate = det_passed / max(1, det_total)
    avg_json_clean = sum(json_rates) / max(1, len(json_rates))
    avg_sec = sum(took_list) / max(1, len(took_list))
    p50_sec = float(statistics.median(took_list)) if took_list else 0.0
    error_rate = error_scenarios / max(1, total)
    speed_factor = _clamp(1.0 - max(0.0, avg_sec - 4.0) / 40.0, 0.2, 1.0)

    if judge_scores:
        raw_avg_judge = sum(judge_scores) / len(judge_scores)
        avg_judge: float | None = round(raw_avg_judge, 2)
        judge_pts = (raw_avg_judge / 5.0) * 45.0
        rules_pts = det_rate * 35.0
    else:
        avg_judge = None
        judge_pts = 0.0
        rules_pts = det_rate * 80.0

    json_pts = avg_json_clean * 10.0
    speed_rel_pts = (1.0 - error_rate) * speed_factor * 10.0
    agi_score = round(_clamp(judge_pts + rules_pts + json_pts + speed_rel_pts, 0.0, 100.0), 2)

    return {
        "agi_score": agi_score,
        "passed": passed,
        "total": total,
        "pass_rate": round(passed / max(1, total), 4),
        "det_passed": det_passed,
        "det_total": det_total,
        "det_pass_rate": round(det_rate, 4),
        "avg_judge": avg_judge,
        "json_clean_rate": round(avg_json_clean, 4),
        "avg_sec": round(avg_sec, 2),
        "p50_sec": round(p50_sec, 2),
        "error_rate": round(error_rate, 4),
        "errors_count": errors_count,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "components": {
            "judge": round(judge_pts, 2),
            "rules": round(rules_pts, 2),
            "json": round(json_pts, 2),
            "speed_reliability": round(speed_rel_pts, 2),
        },
    }


def compute_model_score(results: list[dict[str, Any]], model: str | None = None) -> dict[str, Any]:
    """Вычислить композитный AGI Score (0..100), метрики и разбивку по категориям для одной модели."""
    overall = _extract_result_metrics(results)
    by_cat: dict[str, list[dict[str, Any]]] = {}
    for r in results:
        cat = str(r.get("category") or "core").strip() or "core"
        by_cat.setdefault(cat, []).append(r)

    categories: dict[str, dict[str, Any]] = {}
    for cat in sorted(by_cat.keys()):
        cm = _extract_result_metrics(by_cat[cat])
        categories[cat] = {
            "passed": cm["passed"],
            "total": cm["total"],
            "score": cm["agi_score"],
            "avg_judge": cm["avg_judge"],
        }

    overall["score"] = overall["agi_score"]
    overall["categories"] = categories
    overall["est_cost_rub"] = estimate_cost_rub(model, overall["prompt_tokens"], overall["completion_tokens"])
    return overall


def _avg_category_score(entry: dict[str, Any], names: tuple[str, ...], fallback: float) -> float:
    cats = entry.get("categories") or {}
    vals = [float(cats[c]["score"]) for c in names if c in cats and cats[c].get("score") is not None]
    if vals:
        return sum(vals) / len(vals)
    return float(fallback)


def recommend_roles(leaderboard: list[dict[str, Any]]) -> dict[str, Any]:
    """Подобрать оптимальных победителей для ролей `chat` и `smart` с понятным обоснованием на русском."""
    if not leaderboard:
        return {
            "chat": None,
            "smart": None,
            "summary": "Нет завершённых результатов для рекомендации ролей.",
        }

    def _chat_metric(entry: dict[str, Any]) -> float:
        err = _clamp(float(entry.get("error_rate") or 0.0), 0.0, 1.0)
        agi = float(entry.get("agi_score") or 0.0)
        cat_s = _avg_category_score(entry, _CHAT_CATEGORIES, agi)
        avg_sec = max(0.0, float(entry.get("avg_sec") or 0.0))
        raw_speed = _clamp(1.0 - max(0.0, avg_sec - 2.0) / 25.0, 0.15, 1.0) * 100.0
        eff_speed = raw_speed * (1.0 - err)
        json_s = _clamp(float(entry.get("json_clean_rate") or 0.0), 0.0, 1.0) * 100.0
        rel_s = (1.0 - err) * 100.0
        score = (0.45 * cat_s + 0.25 * eff_speed + 0.15 * json_s + 0.15 * rel_s) * (1.0 - 0.5 * err)
        return round(score, 2)

    def _smart_metric(entry: dict[str, Any]) -> float:
        err = _clamp(float(entry.get("error_rate") or 0.0), 0.0, 1.0)
        agi = float(entry.get("agi_score") or 0.0)
        cat_s = _avg_category_score(entry, _SMART_CATEGORIES, agi)
        avg_j = entry.get("avg_judge")
        judge_s = (_clamp(float(avg_j), 0.0, 5.0) / 5.0 * 100.0) if avg_j is not None else agi
        rel_s = (1.0 - err) * 100.0
        score = (0.45 * cat_s + 0.30 * judge_s + 0.15 * rel_s + 0.10 * agi) * (1.0 - 0.5 * err)
        return round(score, 2)

    chat_scored = [(_chat_metric(e), float(e.get("agi_score") or 0.0), -float(e.get("avg_sec") or 0.0), e) for e in leaderboard]
    chat_scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    chat_val, _, _, chat_win = chat_scored[0]

    smart_scored = [(_smart_metric(e), float(e.get("agi_score") or 0.0), -float(e.get("error_rate") or 0.0), e) for e in leaderboard]
    smart_scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    smart_val, _, _, smart_win = smart_scored[0]

    chat_json_pct = round(float(chat_win.get("json_clean_rate") or 0.0) * 100.0)
    chat_rel_pct = round((1.0 - float(chat_win.get("error_rate") or 0.0)) * 100.0)
    chat_reason = (
        f"Лучший баланс скорости ({float(chat_win.get('avg_sec') or 0.0):.1f} с), "
        f"живого общения/эмпатии, чистоты JSON ({chat_json_pct}%) и стабильности ({chat_rel_pct}%)."
    )

    smart_judge = smart_win.get("avg_judge")
    judge_txt = f"{smart_judge:.2f}/5" if smart_judge is not None else "без судьи"
    smart_rel_pct = round((1.0 - float(smart_win.get("error_rate") or 0.0)) * 100.0)
    smart_reason = (
        f"Лидер по сложным AGI-задачам (инструменты, эпистемика, рассуждения, обучение), "
        f"оценке судьи ({judge_txt}) и безошибочности ({smart_rel_pct}%)."
    )

    if chat_win["model"] == smart_win["model"]:
        summary = (
            f"Обе роли уверенно забирает {chat_win['model']} "
            f"(AGI Score {chat_win['agi_score']:.1f}/100, {chat_win['avg_sec']:.1f} с)."
        )
    else:
        summary = (
            f"Оптимальная связка: MODEL_CHAT={chat_win['model']} "
            f"(быстрый и естественный диалог, {chat_win['avg_sec']:.1f} с) + "
            f"MODEL_SMART={smart_win['model']} "
            f"(сильные рассуждения и когниция, AGI Score {smart_win['agi_score']:.1f}/100)."
        )

    return {
        "chat": {
            "model": chat_win["model"],
            "score": chat_val,
            "agi_score": chat_win["agi_score"],
            "avg_sec": chat_win["avg_sec"],
            "json_clean_rate": chat_win["json_clean_rate"],
            "reason": chat_reason,
        },
        "smart": {
            "model": smart_win["model"],
            "score": smart_val,
            "agi_score": smart_win["agi_score"],
            "avg_judge": smart_win["avg_judge"],
            "error_rate": smart_win["error_rate"],
            "reason": smart_reason,
        },
        "summary": summary,
    }


def render_benchmark_md(report: dict[str, Any]) -> str:
    """Сформировать человекочитаемый Markdown-отчёт сравнения моделей."""
    lines: list[str] = []
    created = report.get("created_at", "")
    suite = report.get("suite", "agi")
    judge_m = report.get("judge_model") or "smart-модель кандидата"
    cancelled = report.get("cancelled", False)

    lines.append(f"# AGI-бенчмарк моделей PUR — {created}")
    lines.append("")
    lines.append(
        f"- **Набор сценариев:** `{suite}` ({report.get('scenarios_count', 0)} сценариев × {report.get('repeat', 1)})"
    )
    lines.append(f"- **Нейтральный судья:** `{judge_m}`")
    lines.append(f"- **Модели:** {', '.join(f'`{m}`' for m in (report.get('models') or []))}")
    if cancelled:
        lines.append(
            f"- **Статус:** остановлен досрочно ({report.get('completed_steps', 0)} из {report.get('total_steps', 0)} шагов)"
        )
    lines.append("")

    # 1. Таблица лидеров
    lines.append("## Таблица лидеров")
    lines.append("")
    lines.append("| # | Модель | AGI Score | Прошло | Судья | JSON% | Средн. с | p50 с | Сбои | Токены (in/out) | ~₽ |")
    lines.append("|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    leaderboard = report.get("leaderboard") or []
    for e in leaderboard:
        j_str = f"{e['avg_judge']:.2f}/5" if e.get("avg_judge") is not None else "—"
        cost_str = f"{e['est_cost_rub']:.2f}" if e.get("est_cost_rub") is not None else "—"
        tok_str = f"{e.get('prompt_tokens', 0)}/{e.get('completion_tokens', 0)}"
        lines.append(
            f"| {e.get('rank', '-')} | `{e['model']}` | **{e['agi_score']:.1f}** | "
            f"{e['passed']}/{e['total']} ({e['pass_rate'] * 100:.0f}%) | {j_str} | "
            f"{e['json_clean_rate'] * 100:.0f}% | {e['avg_sec']:.1f} | {e['p50_sec']:.1f} | "
            f"{e['errors_count']} | {tok_str} | {cost_str} |"
        )
    lines.append("")

    # 2. Рекомендации по ролям
    rec = report.get("recommendations") or {}
    lines.append("## Рекомендации по ролям")
    lines.append("")
    if rec.get("chat"):
        c = rec["chat"]
        lines.append(f"- **MODEL_CHAT:** `{c['model']}` (индекс {c['score']:.1f}) — {c['reason']}")
    if rec.get("smart"):
        s = rec["smart"]
        lines.append(f"- **MODEL_SMART:** `{s['model']}` (индекс {s['score']:.1f}) — {s['reason']}")
    if rec.get("summary"):
        lines.append("")
        lines.append(f"> {rec['summary']}")
    lines.append("")

    # 3. Разбивка по категориям
    all_cats = sorted({cat for e in leaderboard for cat in (e.get("categories") or {}).keys()})
    if all_cats and leaderboard:
        lines.append("## Разбивка по категориям")
        lines.append("")
        hdr = "| Категория | " + " | ".join(f"`{e['model']}`" for e in leaderboard) + " |"
        sep = "|---|" + "|".join("---:" for _ in leaderboard) + "|"
        lines.append(hdr)
        lines.append(sep)
        for cat in all_cats:
            cells = []
            for e in leaderboard:
                cd = (e.get("categories") or {}).get(cat)
                if not cd:
                    cells.append("—")
                else:
                    cells.append(f"{cd['score']:.0f} ({cd['passed']}/{cd['total']})")
            lines.append(f"| `{cat}` | " + " | ".join(cells) + " |")
        lines.append("")

    # 4. Матрица сценарий × модель
    matrix = report.get("matrix") or []
    models_order = [e["model"] for e in leaderboard] or list(report.get("models") or [])
    if matrix and models_order:
        lines.append("## Матрица сценариев")
        lines.append("")
        hdr = "| Сценарий | Категория | " + " | ".join(f"`{m}`" for m in models_order) + " |"
        sep = "|---|---|" + "|".join(":---:" for _ in models_order) + "|"
        lines.append(hdr)
        lines.append(sep)
        for row in matrix:
            cells = []
            for m in models_order:
                cell = (row.get("models") or {}).get(m)
                if not cell:
                    cells.append("—")
                else:
                    icon = "✅" if cell.get("ok") else "❌"
                    js = cell.get("judge_score")
                    j_part = f" {js:.1f}/5" if js is not None else ""
                    err_part = " ⚠" if cell.get("errors") else ""
                    cells.append(f"{icon}{j_part}{err_part}")
            lines.append(f"| `{row['id']}` | `{row.get('category', 'core')}` | " + " | ".join(cells) + " |")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _compact_result(r: dict[str, Any]) -> dict[str, Any]:
    failed = [what for ok, what in (r.get("checks") or []) if not ok]
    judge = r.get("judge") if isinstance(r.get("judge"), dict) else None
    return {
        "id": r.get("id", ""),
        "title": r.get("title", ""),
        "suite": r.get("suite", "core"),
        "category": r.get("category", "core"),
        "ok": bool(r.get("ok")),
        "checks_passed": int(r.get("checks_passed") or 0),
        "checks_total": int(r.get("checks_total") or 0),
        "judge_score": r.get("judge_score"),
        "judge_why": str(judge.get("why", ""))[:240] if judge else "",
        "took": round(float(r.get("took") or 0.0), 2),
        "calls": int(r.get("calls") or 0),
        "actions_used": list(r.get("actions_used") or []),
        "json_clean_rate": round(float(r.get("json_clean_rate") or 0.0), 4),
        "prompt_tokens": int(r.get("prompt_tokens") or 0),
        "completion_tokens": int(r.get("completion_tokens") or 0),
        "errors": list(r.get("errors") or [])[:5],
        "failed_checks": failed[:8],
    }


def _unique_report_stem(out_dir: Path, now_dt: datetime) -> str:
    base = f"benchmark-{now_dt:%Y%m%d-%H%M%S}"
    if not (out_dir / f"{base}.json").exists() and not (out_dir / f"{base}.md").exists():
        return base
    idx = 2
    while (out_dir / f"{base}-{idx}.json").exists() or (out_dir / f"{base}-{idx}.md").exists():
        idx += 1
    return f"{base}-{idx}"


async def run_benchmark(
    models: list[str],
    *,
    suite: str = "agi",
    ids: list[str] | None = None,
    world: str = "pur01",
    repeat: int = 1,
    judge_model: str | None = None,
    smart_same: bool = True,
    llm_factory=None,
    progress_cb=None,
    cancel_check=None,
    save_dir: Path | bool | None = None,
    reply_timeout: int = 180,
    seed: int | None = None,
) -> dict[str, Any]:
    """Прогнать выбранные модели на наборе сценариев и собрать сводный AGI-отчёт."""
    clean_models: list[str] = []
    for m in models or []:
        ms = str(m or "").strip()
        if ms and ms not in clean_models:
            clean_models.append(ms)

    scs = load(world=world, suite=suite)
    if ids:
        wanted = [str(x).strip() for x in ids if str(x).strip()]
        wanted_set = set(wanted)
        scs = [s for s in scs if s["id"] in wanted_set]

    rep_n = max(1, int(repeat or 1))
    total_steps = len(clean_models) * len(scs) * rep_n
    done = 0
    cancelled = False
    per_model: dict[str, list[dict[str, Any]]] = {m: [] for m in clean_models}
    judge_clean = (judge_model or "").strip() or None

    for model_name in clean_models:
        if callable(cancel_check) and cancel_check():
            cancelled = True
            break
        runner = Runner(
            llm_factory=llm_factory,
            reply_timeout=reply_timeout,
            seed=seed,
            chat_model=model_name,
            smart_model=model_name if smart_same else None,
            judge_model=judge_clean,
        )
        for sc in scs:
            if callable(cancel_check) and cancel_check():
                cancelled = True
                break
            for _ in range(rep_n):
                if callable(cancel_check) and cancel_check():
                    cancelled = True
                    break
                t0 = time.time()
                try:
                    res = await runner.run(sc)
                except Exception as e:
                    err_txt = str(e)[:200]
                    log.warning("бенчмарк %s / %s упал: %s", model_name, sc["id"], err_txt)
                    res = {
                        "id": sc["id"],
                        "title": sc.get("title", sc["id"]),
                        "suite": sc.get("suite", "core"),
                        "category": sc.get("category", "core"),
                        "ok": False,
                        "checks": [(False, f"сбой: {err_txt}")],
                        "checks_passed": 0,
                        "checks_total": 1,
                        "dialog": "",
                        "judge": None,
                        "judge_score": 0 if sc.get("judge") else None,
                        "took": time.time() - t0,
                        "calls": 0,
                        "actions_used": [],
                        "json_clean_rate": 0.0,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "errors": [err_txt],
                    }
                per_model[model_name].append(res)
                done += 1
                if callable(progress_cb):
                    ev = {
                        "done": done,
                        "total": total_steps,
                        "model": model_name,
                        "scenario_id": sc["id"],
                        "ok": bool(res.get("ok")),
                    }
                    try:
                        out_cb = progress_cb(ev)
                        if inspect.isawaitable(out_cb):
                            await out_cb
                    except Exception:
                        log.exception("ошибка в progress_cb бенчмарка")
            if cancelled:
                break
        if cancelled:
            break

    leaderboard: list[dict[str, Any]] = []
    for m in clean_models:
        runs = per_model.get(m) or []
        if not runs:
            continue
        scored = compute_model_score(runs, model=m)
        entry = {"model": m, **scored}
        leaderboard.append(entry)

    leaderboard.sort(
        key=lambda e: (
            -float(e.get("agi_score") or 0.0),
            -float(e.get("pass_rate") or 0.0),
            float(e.get("avg_sec") or 0.0),
        )
    )
    for idx, entry in enumerate(leaderboard, 1):
        entry["rank"] = idx

    recommendations = recommend_roles(leaderboard)

    matrix: list[dict[str, Any]] = []
    for sc in scs:
        sid = sc["id"]
        row_m: dict[str, Any] = {}
        for m in clean_models:
            runs = [r for r in per_model.get(m, []) if r["id"] == sid]
            if not runs:
                continue
            ok_n = sum(1 for r in runs if r.get("ok"))
            j_vals = [float(r["judge_score"]) for r in runs if r.get("judge_score") is not None]
            row_m[m] = {
                "ok": ok_n == len(runs),
                "passed": ok_n,
                "total": len(runs),
                "judge_score": round(sum(j_vals) / len(j_vals), 2) if j_vals else None,
                "took": round(sum(float(r.get("took") or 0.0) for r in runs) / len(runs), 2),
                "errors": sum(len(r.get("errors") or []) for r in runs),
            }
        matrix.append({
            "id": sid,
            "title": sc.get("title", sid),
            "suite": sc.get("suite", "core"),
            "category": sc.get("category", "core"),
            "models": row_m,
        })

    now_dt = datetime.now()
    compact_details = {
        m: [_compact_result(r) for r in per_model.get(m, [])]
        for m in clean_models
        if per_model.get(m)
    }

    report: dict[str, Any] = {
        "name": f"benchmark-{now_dt:%Y%m%d-%H%M%S}",
        "created_at": now_dt.isoformat(timespec="seconds"),
        "world": world,
        "suite": suite,
        "repeat": rep_n,
        "models": clean_models,
        "judge_model": judge_clean,
        "smart_same": bool(smart_same),
        "cancelled": cancelled,
        "completed_steps": done,
        "total_steps": total_steps,
        "scenarios_count": len(scs),
        "leaderboard": leaderboard,
        "recommendations": recommendations,
        "matrix": matrix,
        "details": compact_details,
        "report_md_path": None,
        "report_json_path": None,
    }

    if save_dir is not False:
        out_dir = Path(save_dir) if save_dir is not None else (ROOT / "reports")
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = _unique_report_stem(out_dir, now_dt)
        report["name"] = stem
        md_path = out_dir / f"{stem}.md"
        json_path = out_dir / f"{stem}.json"
        report["report_md_path"] = str(md_path)
        report["report_json_path"] = str(json_path)
        md_text = render_benchmark_md(report)
        md_path.write_text(md_text, encoding="utf-8")
        json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    return report


def _resolve_reports_dir(reports_dir: Path | None = None) -> Path:
    return (Path(reports_dir) if reports_dir is not None else (ROOT / "reports")).resolve()


def _validate_report_filename(name: Any) -> str | None:
    if not isinstance(name, str):
        return None
    clean = name.strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean or "\x00" in clean:
        return None
    if not _REPORT_NAME_RE.match(clean):
        return None
    return clean if clean.endswith(".json") else f"{clean}.json"


def list_saved_reports(reports_dir: Path | None = None, limit: int = 10) -> list[dict[str, Any]]:
    """Вернуть список сохранённых JSON-отчётов бенчмарка (от новых к старым)."""
    lim = max(0, int(limit))
    if lim == 0:
        return []
    base = _resolve_reports_dir(reports_dir)
    if not base.exists() or not base.is_dir():
        return []

    files = [
        p for p in base.glob("benchmark-*.json")
        if p.is_file() and not p.is_symlink() and _REPORT_NAME_RE.match(p.name)
    ]
    files.sort(key=lambda p: p.name, reverse=True)

    out: list[dict[str, Any]] = []
    for p in files:
        if len(out) >= lim:
            break
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        lb = data.get("leaderboard") or []
        top = lb[0] if lb and isinstance(lb[0], dict) else {}
        stem = p.stem
        out.append({
            "name": stem,
            "filename": p.name,
            "created_at": data.get("created_at", ""),
            "suite": data.get("suite", ""),
            "models": list(data.get("models") or []),
            "judge_model": data.get("judge_model"),
            "top_model": top.get("model"),
            "top_score": top.get("agi_score"),
            "cancelled": bool(data.get("cancelled")),
            "has_md": (base / f"{stem}.md").is_file(),
            "path": str(p),
        })
    return out


def load_saved_report(name: str, reports_dir: Path | None = None) -> dict[str, Any] | None:
    """Безопасно загрузить сохранённый JSON-отчёт по имени (жёсткая защита от path traversal)."""
    filename = _validate_report_filename(name)
    if not filename:
        return None
    base = _resolve_reports_dir(reports_dir)
    if not base.exists() or not base.is_dir():
        return None
    target = base / filename
    try:
        resolved = target.resolve(strict=True)
    except OSError:
        return None
    if resolved.parent != base or not resolved.is_file() or target.is_symlink():
        return None
    try:
        data = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


__all__ = [
    "SUITES",
    "RELAY_PRICES_RUB_PER_1M",
    "estimate_cost_rub",
    "compute_model_score",
    "recommend_roles",
    "render_benchmark_md",
    "run_benchmark",
    "list_saved_reports",
    "load_saved_report",
]
