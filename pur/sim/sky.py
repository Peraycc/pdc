"""Небо без внешних библиотек: высота солнца (NOAA, точность ~1°), фаза луны, звездопады, сезоны."""
import math
from datetime import datetime, timezone

SYNODIC = 29.530588853
NEW_MOON_REF = datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc).timestamp()


def sun_elevation(ts, lat, lon):
    """Высота солнца над горизонтом в градусах."""
    dt = datetime.fromtimestamp(ts, timezone.utc)
    doy = dt.timetuple().tm_yday
    hour = dt.hour + dt.minute / 60 + dt.second / 3600
    g = 2 * math.pi / 365 * (doy - 1 + (hour - 12) / 24)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                       - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    tst = hour * 60 + eqtime + 4 * lon
    ha = math.radians(tst / 4 - 180)
    la = math.radians(lat)
    cos_zen = math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)
    return 90 - math.degrees(math.acos(max(-1.0, min(1.0, cos_zen))))


def sun_crossings(day_start_ts, lat, lon, level=-0.833, step=300):
    """(восход, закат) за сутки от day_start_ts — моменты, когда солнце пересекает level."""
    rise = sset = None
    prev = sun_elevation(day_start_ts, lat, lon)
    for k in range(1, 86400 // step + 1):
        t = day_start_ts + k * step
        e = sun_elevation(t, lat, lon)
        if prev < level <= e and rise is None:
            rise = t - step * (e - level) / (e - prev)
        elif prev >= level > e and sset is None:
            sset = t - step * (prev - level) / (prev - e)
        prev = e
    return rise, sset


def moon_phase(ts):
    """0 — новолуние, 0.5 — полнолуние."""
    return ((ts - NEW_MOON_REF) / 86400 / SYNODIC) % 1.0


def moon_label(phase):
    if phase < 0.04 or phase > 0.96:
        return "новолуние"
    if 0.46 < phase < 0.54:
        return "полнолуние"
    return "растущая луна" if phase < 0.5 else "убывающая луна"


def meteor_shower(dt, showers):
    """Звездопад, если сегодня в пределах span дней от пика."""
    for s in showers or []:
        m, d = (int(x) for x in s["peak"].split("-"))
        try:
            peak = dt.replace(month=m, day=d, hour=0, minute=0, second=0, microsecond=0)
        except ValueError:
            continue
        for shift in (-1, 0, 1):  # пики у границы года
            p = peak.replace(year=peak.year + shift)
            if abs((dt - p).total_seconds()) <= (s.get("span", 1) + 0.5) * 86400:
                return s
    return None


def season(month, seasons):
    for name, months in (seasons or {}).items():
        if month in months:
            return name
    return "autumn"
