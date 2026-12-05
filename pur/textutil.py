"""Мелочи для текста: человеческие промежутки времени, склонения, нарезка длинных сообщений."""
import json
import re

WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
          "августа", "сентября", "октября", "ноября", "декабря"]


def human_gap(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} сек"
    m = seconds // 60
    if m < 60:
        return f"{m} мин"
    h = m // 60
    if h < 3 and m % 60 >= 5:
        return f"{h} ч {m % 60} мин"
    h = round(m / 60)
    if h < 24:
        return f"{h} ч"
    return f"{round(h / 24)} дн"


def ago(seconds):
    return "только что" if seconds < 15 else f"{human_gap(seconds)} назад"


def plural(n, one, few, many):
    n = abs(n) % 100
    if 11 <= n <= 14:
        return many
    return one if n % 10 == 1 else few if 2 <= n % 10 <= 4 else many


def date_line(dt):
    return f"{WEEKDAYS[dt.weekday()]}, {dt.day} {MONTHS[dt.month - 1]} {dt.year} года, {dt:%H:%M}"


def day_label(dt):
    return f"{dt.day} {MONTHS[dt.month - 1]}"


def split_text(text, limit):
    """Режет длинный текст: по абзацам, строкам, предложениям, пробелам."""
    text = text or ""
    out = []
    while len(text) > limit:
        cut = -1
        for sep in ("\n\n", "\n", ". ", "! ", "? ", " "):
            cut = text.rfind(sep, limit // 2, limit)
            if cut != -1:
                cut += len(sep)
                break
        if cut <= 0:
            cut = limit
        out.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text or not out:
        out.append(text)
    return out


def parse_json(raw):
    """Первый JSON-объект из ответа модели (умеет ```json-обёртки и текст вокруг)."""
    if not raw:
        return None
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    start = raw.find("{")
    if start == -1:
        return None
    depth, in_str, esc = 0, False, False
    for i in range(start, len(raw)):
        ch = raw[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                chunk = raw[start:i + 1]
                for attempt in (chunk, re.sub(r",\s*([}\]])", r"\1", chunk)):
                    try:  # strict=False: модели пишут переносы строк прямо внутри строк
                        v = json.loads(attempt, strict=False)
                        return v if isinstance(v, dict) else None
                    except ValueError:
                        continue
                return None
    return None
