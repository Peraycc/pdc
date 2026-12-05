"""Погода за её окном — настоящая, по координатам мира (Open-Meteo, без ключа).

Почасовой прогноз на 2 дня назад и 2 вперёд, обновление раз в час, кеш в базе (переживает перезапуск).
Нет сети — климат месяца, чтобы жизнь не останавливалась.
"""
import json
import logging
from datetime import datetime, timezone

import httpx

log = logging.getLogger("weather")
URL = "https://api.open-meteo.com/v1/forecast"
FIELDS = "temperature_2m,precipitation,cloud_cover,wind_speed_10m,snow_depth,weather_code"
REFRESH = 3600

# климат южной окраины Москвы по месяцам: (темп., облачность %, осадки мм/ч в среднем, снег на земле)
CLIMATE = {1: (-7, 80, 0.06, True), 2: (-6, 75, 0.05, True), 3: (-1, 70, 0.05, True), 4: (6, 65, 0.05, False),
           5: (13, 60, 0.07, False), 6: (17, 55, 0.09, False), 7: (19, 55, 0.1, False), 8: (17, 55, 0.1, False),
           9: (11, 65, 0.08, False), 10: (5, 75, 0.08, False), 11: (-1, 85, 0.07, False), 12: (-5, 85, 0.07, True)}

CODES = {0: "ясно", 1: "почти ясно", 2: "переменная облачность", 3: "пасмурно", 45: "туман", 48: "туман с изморозью",
         51: "морось", 53: "морось", 55: "сильная морось", 56: "ледяная морось", 57: "ледяная морось",
         61: "небольшой дождь", 63: "дождь", 65: "ливень", 66: "ледяной дождь", 67: "ледяной дождь",
         71: "небольшой снег", 73: "снег", 75: "снегопад", 77: "снежная крупа", 80: "ливень", 81: "ливень",
         82: "сильный ливень", 85: "снегопад", 86: "сильный снегопад", 95: "гроза", 96: "гроза с градом",
         99: "гроза с градом"}


class Weather:
    def __init__(self, store, clock, lat, lon, offline=False):
        self.store, self.clock, self.lat, self.lon = store, clock, lat, lon
        self.offline = offline
        self.hours = {}       # час (UTC, ts кратный 3600) → dict
        self.fetched = 0.0
        self._load()

    def _load(self):
        raw = self.store.setting("weather.cache")
        if raw:
            try:
                data = json.loads(raw)
                self.hours = {int(k): v for k, v in data.get("hours", {}).items()}
                self.fetched = float(data.get("fetched", 0))
            except ValueError:
                pass

    async def refresh(self, force=False):
        if self.offline or (not force and self.clock.time() - self.fetched < REFRESH):
            return False
        self.fetched = self.clock.time()  # даже при ошибке — не чаще раза в час
        try:
            async with httpx.AsyncClient(timeout=20) as c:
                r = await c.get(URL, params={"latitude": self.lat, "longitude": self.lon, "hourly": FIELDS,
                                             "past_days": 2, "forecast_days": 2, "timezone": "UTC",
                                             "timeformat": "unixtime"})
            h = r.json()["hourly"]
            for i, t in enumerate(h["time"]):
                self.hours[int(t)] = {k: h[k][i] for k in FIELDS.split(",")}
            cut = self.clock.time() - 4 * 86400
            self.hours = {t: v for t, v in self.hours.items() if t > cut}
            self.store.set_setting("weather.cache", json.dumps({"fetched": self.fetched, "hours": self.hours}))
            log.info("погода обновлена: %s", self.describe(self.at(self.clock.time())))
            return True
        except Exception as e:
            log.warning("погода не обновилась (%s) — беру из кеша или климат", str(e)[:120] or type(e).__name__)
            return False

    def at(self, ts):
        """Погода в момент ts: temp, precip (мм/ч), clouds (%), wind (м/с), snow (м), code, real."""
        hour = int(ts // 3600 * 3600)
        v = self.hours.get(hour) or self.hours.get(hour - 3600) or self.hours.get(hour + 3600)
        if v and v.get("temperature_2m") is not None:
            return {"temp": v["temperature_2m"], "precip": v.get("precipitation") or 0.0,
                    "clouds": v.get("cloud_cover") or 0, "wind": (v.get("wind_speed_10m") or 0) / 3.6,
                    "snow": v.get("snow_depth") or 0.0, "code": v.get("weather_code"), "real": True}
        dt = datetime.fromtimestamp(ts, timezone.utc)
        t, clouds, precip, snow = CLIMATE[dt.month]
        return {"temp": t, "precip": precip, "clouds": clouds, "wind": 3.0, "snow": 0.1 if snow else 0.0,
                "code": None, "real": False}

    @staticmethod
    def describe(w):
        parts = [f"{w['temp']:+.0f}°".replace("+0°", "0°")]
        if w.get("code") is not None and w["code"] in CODES:
            parts.append(CODES[w["code"]])
        elif w["precip"] > 0.3:
            parts.append("снег" if w["temp"] < 0 else "дождь")
        elif w["clouds"] < 30:
            parts.append("ясно")
        elif w["clouds"] > 75:
            parts.append("пасмурно")
        if w["wind"] >= 8:
            parts.append("сильный ветер")
        if w["snow"] > 0.02:
            parts.append(f"снега на земле ~{w['snow'] * 100:.0f} см")
        return ", ".join(parts)
