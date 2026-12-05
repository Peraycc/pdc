"""Чек-лист запуска: строчка «запуск завершён» и проверка систем (без сети).

    python tests/test_startup.py
"""
import asyncio
import logging
import os
import random
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.update(OWNER_TG="111", TG_ALLOWED_IDS="111", TG_ADMIN_IDS="111", FAST_MODE="0", LLM_API_KEY="x",
                  LICHESS_TOKEN="", STARTUP_PING="1")

from pur import startup  # noqa: E402
from pur.app import build  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.store import Store  # noqa: E402
from test_core import FakeLLM, FakePlatform, NoSearch, msg, settle  # noqa: E402


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


async def main():
    ok = []

    def check(c, w):
        ok.append(bool(c))
        print(("✓ " if c else "✗ ") + w)

    cap = Capture()
    logging.getLogger("start").addHandler(cap)
    logging.getLogger("start").setLevel(logging.INFO)
    clock = FakeClock(datetime(2026, 11, 8, 12, 0, tzinfo=ZoneInfo("Europe/Moscow")))
    store = Store(":memory:")
    tg = FakePlatform("telegram")
    llm = FakeLLM()
    mind, life = build({"telegram": tg}, clock=clock, store=store, llm=llm, search=NoSearch(), rng=random.Random(1))
    await mind.on_incoming(msg("telegram", "111", "111", "привет"))
    await settle(mind, clock)

    items = await startup.check(mind, panel=None, tunnel=None, platform_wait=1)
    names = {x["name"]: x for x in items}
    head = cap.lines[-1].splitlines()[0] if cap.lines else ""
    check(head.startswith("Запуск завершён за") and "✓" in head, f"в логе строчка: «{head}»")
    check(names.get("база", {}).get("status") == "ok" and "миграций" in names["база"]["text"], "база и миграции")
    check(names.get("модель chat", {}).get("status") == "ok" and any(r == "chat" for r, _ in llm.calls),
          f"модель chat проверена запросом: {names.get('модель chat', {}).get('text')}")
    check(names.get("telegram", {}).get("status") == "ok", f"telegram: {names.get('telegram', {}).get('text')}")
    check(names.get("пульт", {}).get("status") == "bad", "пульт не поднят — ✗")
    check(names.get("шахматы", {}).get("status") == "warn" and "LICHESS_TOKEN" in names["шахматы"]["text"],
          "шахматы без токена — ⚠ с причиной")
    check(names.get("жизнь", {}).get("status") == "ok" and "заряд" in names["жизнь"]["text"],
          f"жизнь: {names.get('жизнь', {}).get('text')}")
    check(mind.startup and mind.startup["items"] == items, "итог сохранён для пульта")
    lines = cap.lines[-1].splitlines()
    check(len(lines) == len(items) + 1 and all(l.strip()[0] in "✓⚠✗" for l in lines[1:]), "по строке на систему")

    # модель не отвечает — ✗ и предупреждение
    async def dead(role, messages, **kw):
        raise RuntimeError("ни одна модель не ответила: HTTP 401")
    llm.chat = dead
    items = await startup.check(mind, platform_wait=1)
    bad = {x["name"]: x for x in items}["модель chat"]
    check(bad["status"] == "bad" and "401" in bad["text"], f"сломанная модель видна сразу: {bad['text']}")

    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
