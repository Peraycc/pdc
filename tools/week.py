"""Прожить неделю её жизни за минуту — без сети и без настоящей модели — и проверить журнал.

    .venv\\Scripts\\python.exe tools\\week.py            (7 дней)
    .venv\\Scripts\\python.exe tools\\week.py --days 14 --seed 3 --days-report
"""
import argparse
import asyncio
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from pur.audit import Audit  # noqa: E402
from pur.bench import day_report, simulate  # noqa: E402


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--days-report", action="store_true", help="расписать каждый день")
    ap.add_argument("--log", action="store_true", help="показывать лог ядра")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO if a.log else logging.CRITICAL, format="%(name)s: %(message)s")
    t0 = time.time()
    mind, life, user, report = await simulate(a.days, a.seed, progress=lambda d: print(f"  {d:%d.%m}…", end="", flush=True))
    print(f"\nпрожито {a.days} дн за {time.time() - t0:.0f} с\n")
    if a.days_report:
        print(day_report(mind, report["from"], report["to"], report["iid"]))
        print()
    print(Audit(mind).text(report))
    bad = [f for f in report["findings"] if f["level"] == "ошибка"]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
