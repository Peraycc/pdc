"""AGI-бенчмарк и сравнение нескольких LLM-моделей для PUR.

    .venv\\Scripts\\python.exe tools\\benchmark.py --models deepseek-v4-flash,deepseek-v4-pro,gpt-6-sol --suite quick --judge gpt-6-sol
    .venv\\Scripts\\python.exe tools\\benchmark.py --suite agi --repeat 2
    .venv\\Scripts\\python.exe tools\\benchmark.py --list --suite agi

Сохраняет отчёты `reports/benchmark-ГГГГММДД-ЧЧММСС.md` и `.json`.
Нужен LLM_API_KEY в .env; Telegram и Discord не нужны.
"""
import argparse
import asyncio
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from pur import config  # noqa: E402
from pur.benchmark import SUITES, run_benchmark  # noqa: E402
from pur.scenarios import load  # noqa: E402


async def _default_models_async() -> list[str]:
    from pur.clock import Clock
    from pur.llm import Gateway
    from pur.store import Store

    out: list[str] = []
    g = Gateway(Store(":memory:"), Clock())
    try:
        for role in ("chat", "smart"):
            chain = g.chain(role)
            if chain:
                m, prov = chain[0]
                full = f"{m}@{prov.name}" if prov.name != "main" else m
                if full not in out:
                    out.append(full)
    finally:
        await g.close()
    if not out and config.LLM_MODEL:
        out.append(config.LLM_MODEL)
    return out


def _print_summary(report: dict) -> None:
    lb = report.get("leaderboard") or []
    print("\n=== ТАБЛИЦА ЛИДЕРОВ (AGI Benchmark) ===")
    if not lb:
        print("Нет результатов.")
        return
    print(f"{'#':>2}  {'Модель':28} {'AGI':>6}  {'Прошло':>9}  {'Судья':>6}  {'JSON%':>5}  {'Ср.с':>5}  {'Сбои':>4}  {'~₽':>6}")
    print("-" * 86)
    for e in lb:
        j_s = f"{e['avg_judge']:.2f}" if e.get("avg_judge") is not None else "  — "
        c_s = f"{e['est_cost_rub']:.2f}" if e.get("est_cost_rub") is not None else "  — "
        p_s = f"{e['passed']}/{e['total']}"
        print(
            f"{e.get('rank', 0):>2}  {e['model'][:28]:28} {e['agi_score']:>6.1f}  "
            f"{p_s:>9}  {j_s:>6}  {e['json_clean_rate']*100:>4.0f}%  "
            f"{e['avg_sec']:>5.1f}  {e['errors_count']:>4}  {c_s:>6}"
        )

    all_cats = sorted({c for e in lb for c in (e.get("categories") or {}).keys()})
    if all_cats:
        print("\n=== РАЗБИВКА ПО КАТЕГОРИЯМ (AGI Score) ===")
        header = f"{'Категория':14}" + "".join(f"  {e['model'][:16]:>16}" for e in lb)
        print(header)
        print("-" * len(header))
        for cat in all_cats:
            row = f"{cat:14}"
            for e in lb:
                cd = (e.get("categories") or {}).get(cat)
                if cd:
                    cell = f"{cd['score']:.0f} ({cd['passed']}/{cd['total']})"
                else:
                    cell = "—"
                row += f"  {cell:>16}"
            print(row)

    rec = report.get("recommendations") or {}
    print("\n=== РЕКОМЕНДАЦИЯ ПО РОЛЯМ ===")
    if rec.get("chat"):
        c = rec["chat"]
        print(f"MODEL_CHAT  = {c['model']}  (индекс {c['score']:.1f}) — {c['reason']}")
    if rec.get("smart"):
        s = rec["smart"]
        print(f"MODEL_SMART = {s['model']}  (индекс {s['score']:.1f}) — {s['reason']}")
    if rec.get("summary"):
        print(f"Итог: {rec['summary']}")

    if report.get("report_md_path"):
        print(f"\nОтчёт (Markdown): {report['report_md_path']}")
    if report.get("report_json_path"):
        print(f"Отчёт (JSON):     {report['report_json_path']}")


async def main() -> int:
    ap = argparse.ArgumentParser(description="AGI-бенчмарк и сравнение LLM-моделей для PUR")
    ap.add_argument("--models", default="", help="модели через запятую (по умолчанию текущие chat и smart из .env)")
    ap.add_argument("--suite", choices=SUITES, default="agi", help="набор сценариев: quick, agi, core, all")
    ap.add_argument("--ids", default="", help="конкретные id сценариев через запятую")
    ap.add_argument("--repeat", type=int, default=1, help="число прогонов каждого сценария на модель")
    ap.add_argument("--judge", default=None, help="единая нейтральная модель-судья (например, gpt-6-sol)")
    ap.add_argument("--world", default=config.WORLD, help="мир/набор сценариев (по умолчанию из .env)")
    ap.add_argument("--no-smart-same", action="store_true", help="не подменять роль smart на тестируемую модель")
    ap.add_argument("--list", action="store_true", help="показать сценарии выбранного набора и выйти")
    ap.add_argument("--log", action="store_true", help="показывать подробный лог ядра")
    a = ap.parse_args()

    logging.basicConfig(level=logging.INFO if a.log else logging.CRITICAL, format="%(name)s: %(message)s")

    scs = load(a.world, suite=a.suite)
    ids_list = [x.strip() for x in a.ids.replace(" ", ",").split(",") if x.strip()] if a.ids else None
    if ids_list:
        scs = [s for s in scs if s["id"] in set(ids_list)]

    if a.list:
        for sc in scs:
            q_mark = " [quick]" if sc.get("quick") else ""
            print(f"{sc['id']:22} {sc.get('suite', 'core'):5} {sc.get('category', 'core'):12} {sc.get('title', '')}{q_mark}")
        print(f"\nВсего в наборе '{a.suite}': {len(scs)}")
        return 0

    if not scs:
        print(f"Нет сценариев для suite={a.suite!r}, ids={ids_list!r}.")
        return 2

    if not config.LLM_API_KEY:
        print("Нет LLM_API_KEY в .env — бенчмарку нужен ключ модели.")
        return 2

    models = [x.strip() for x in a.models.split(",") if x.strip()] if a.models else await _default_models_async()
    if not models:
        print("Не заданы модели (--models) и не найдены MODEL_CHAT/MODEL_SMART в .env.")
        return 2

    print(
        f"Запуск AGI-бенчмарка: моделей {len(models)} ({', '.join(models)}) · "
        f"набор '{a.suite}' ({len(scs)} сц. × {max(1, a.repeat)}) · "
        f"судья: {a.judge or 'smart кандидата'}"
    )

    def on_progress(ev: dict) -> None:
        mark = "✓" if ev.get("ok") else "✗"
        print(f"[{ev['done']:>3}/{ev['total']:<3}] {ev['model']:26} {ev['scenario_id']:22} {mark}", flush=True)

    report = await run_benchmark(
        models,
        suite=a.suite,
        ids=ids_list,
        world=a.world,
        repeat=max(1, a.repeat),
        judge_model=a.judge,
        smart_same=not a.no_smart_same,
        progress_cb=on_progress,
    )
    _print_summary(report)
    lb = report.get("leaderboard") or []
    return 0 if lb and any(e.get("passed", 0) > 0 for e in lb) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
