"""Сценарии разговоров с настоящей моделью (из .env) — проверка «на живую» без Telegram.

    .venv\\Scripts\\python.exe tools\\scenarios.py                 все сценарии из scenarios\\pur01.yaml
    .venv\\Scripts\\python.exe tools\\scenarios.py kot crisis      только эти
    .venv\\Scripts\\python.exe tools\\scenarios.py --repeat 3      каждый по 3 раза (модель случайна)
    .venv\\Scripts\\python.exe tools\\scenarios.py --list          список сценариев

Отчёт с перепиской — в reports\\scenarios-ДАТА.md. Нужна сеть и ключ модели; Telegram не нужен.
"""
import argparse
import asyncio
import logging
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from pur import config  # noqa: E402
from pur.benchmark import SUITES  # noqa: E402
from pur.scenarios import Runner, load, report_md  # noqa: E402


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--world", default=config.WORLD)
    ap.add_argument("--suite", choices=SUITES, default=None, help="набор сценариев: quick, agi, core, all")
    ap.add_argument("--chat", default=None, help="переопределить модель chat")
    ap.add_argument("--smart", default=None, help="переопределить модель smart")
    ap.add_argument("--judge", default=None, help="нейтральная модель-судья")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--log", action="store_true", help="показывать лог ядра")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO if a.log else logging.CRITICAL, format="%(name)s: %(message)s")
    scs = load(a.world, suite=a.suite)
    if a.list:
        for sc in scs:
            print(f"{sc['id']:22} {sc.get('suite', 'core'):5} {sc.get('category', 'core'):12} {sc.get('title', '')}")
        return 0
    if a.ids:
        scs = [s for s in scs if s["id"] in a.ids]
    if not config.LLM_API_KEY:
        print("Нет LLM_API_KEY в .env — сценариям нужна настоящая модель.")
        return 2
    runner = Runner(chat_model=a.chat, smart_model=a.smart, judge_model=a.judge)
    results = []
    for sc in scs:
        for k in range(a.repeat):
            print(f"{sc['id']:10} {sc.get('title', '')[:50]:50} ", end="", flush=True)
            try:
                r = await runner.run(sc)
            except Exception as e:
                r = {"id": sc["id"], "title": sc.get("title", sc["id"]), "ok": False, "checks": [(False, f"сбой: {e}")],
                     "dialog": "", "judge": None, "took": 0, "calls": 0}
            results.append(r)
            print(("✓" if r["ok"] else "✗") + f" {r['took']:.0f} с")
            for ok, what in r["checks"]:
                if not ok:
                    print(f"           ✗ {what}")
    from pur.llm import Gateway
    from pur.clock import Clock
    from pur.store import Store
    st_m = Store(":memory:")
    if a.chat:
        st_m.set_setting("model.chat", a.chat)
    if a.smart:
        st_m.set_setting("model.smart", a.smart)
    g = Gateway(st_m, Clock())
    models = ", ".join(f"{role}: {g.chain(role)[0][0]}" for role in ("chat", "smart", "vision"))
    if a.judge:
        models += f", judge: {a.judge}"
    await g.close()
    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    path = out / f"scenarios-{datetime.now():%Y%m%d-%H%M}.md"
    path.write_text(report_md(results, models), encoding="utf-8")
    passed = sum(r["ok"] for r in results)
    print(f"\nпрошло {passed} из {len(results)} · модели: {models}\nотчёт с перепиской: {path}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
