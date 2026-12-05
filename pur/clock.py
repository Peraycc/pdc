"""Часы ядра. Вся логика берёт время только здесь — никаких time.time() в остальном коде.

Так можно прожить неделю за минуту (FakeClock в тестах) и не путаться в часовых поясах.
"""
import asyncio
import time
from datetime import datetime
from zoneinfo import ZoneInfo


class Clock:
    def __init__(self, tz="Europe/Moscow"):
        self.tz = ZoneInfo(tz)

    def time(self) -> float:
        return time.time()

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.time(), self.tz)

    def local(self, ts) -> datetime:
        return datetime.fromtimestamp(ts, self.tz)

    async def sleep(self, seconds):
        await asyncio.sleep(max(0.0, seconds))


class FakeClock(Clock):
    """Время двигается вручную или сном; сон не ждёт по-настоящему."""

    def __init__(self, start: datetime | float, tz="Europe/Moscow"):
        super().__init__(tz)
        self.t = start.timestamp() if isinstance(start, datetime) else float(start)

    def time(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds

    async def sleep(self, seconds):
        self.t += max(0.0, seconds)
        await asyncio.sleep(0)
