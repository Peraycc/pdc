"""Манера печати: то, что модель делает плохо, а человек — постоянно.

Включается полем "typing" в карточке персонажа (все значения — вероятности от 0 до 1):
  "typing": {"lowercase": 0.9, "drop_period": 0.95, "typos": 0.04, "fix_typos": 0.4}
- lowercase   — начинать предложения со строчной (модели со временем «выпрямляются»)
- drop_period — не ставить точку в конце сообщения
- typos       — шанс опечатки в сообщении (соседняя клавиша, пропущенная или лишняя буква)
- fix_typos   — шанс, что она заметит опечатку и пришлёт исправление «*слово»
- glitch      — шанс сбоя (для роботов): буква превращается в «█» или слово заикается «п-подожди»
Без поля "typing" текст не меняется.
"""
import random
import re

_ROWS = ["йцукенгшщзхъ", "фывапролджэ", "ячсмитьбю"]
_POS = {ch: (r, i) for r, row in enumerate(_ROWS) for i, ch in enumerate(row)}
_WORD = re.compile(r"[а-яё]{4,}")
_SENTENCE_START = re.compile(r"(^|[.!?…]\s+|\n)([А-ЯЁA-Z])(?=[а-яёa-z\s,.!?)]|$)")


def _neighbors(ch):
    if ch not in _POS:
        return []
    r, i = _POS[ch]
    out = []
    for rr in (r - 1, r, r + 1):
        if 0 <= rr < len(_ROWS):
            for ii in (i - 1, i, i + 1):
                if 0 <= ii < len(_ROWS[rr]) and (rr, ii) != (r, i):
                    out.append(_ROWS[rr][ii])
    return out


def humanize(text, cfg, rnd=random):
    """Регистр и точка в конце — как у человека, который пишет с телефона."""
    if not text or not cfg:
        return text
    if rnd.random() < cfg.get("lowercase", 0):
        # акронимы вроде «ГТА» и «ОК» не трогаем: следом должна идти строчная или конец слова
        text = _SENTENCE_START.sub(lambda m: m.group(1) + m.group(2).lower(), text)
    if rnd.random() < cfg.get("drop_period", 0) and text.endswith(".") and not text.endswith(".."):
        text = text[:-1]
    return text


def _mutate(word, rnd):
    if len(word) < 4:
        return None
    ops = ["swap", "neighbor", "drop", "double"]
    op = rnd.choices(ops, weights=[35, 35, 15, 15])[0]
    i = rnd.randrange(1, len(word) - 1)  # первую и последнюю букву почти не путают
    if op == "swap" and word[i] != word[i + 1]:
        return word[:i] + word[i + 1] + word[i] + word[i + 2:]
    if op == "neighbor":
        nb = _neighbors(word[i])
        if nb:
            return word[:i] + rnd.choice(nb) + word[i + 1:]
    if op == "drop":
        return word[:i] + word[i + 1:]
    return word[:i + 1] + word[i] + word[i + 1:]  # double


def add_typo(text, cfg, rnd=random):
    """(текст с опечаткой, слово для исправления «*слово» или None)."""
    if not cfg or rnd.random() >= cfg.get("typos", 0):
        return text, None
    words = list(_WORD.finditer(text))
    if not words:
        return text, None
    m = rnd.choice(words)
    typo = _mutate(m.group(0), rnd)
    if not typo or typo == m.group(0):
        return text, None
    fix = m.group(0) if rnd.random() < cfg.get("fix_typos", 0.4) else None
    return text[:m.start()] + typo + text[m.end():], fix


_CONSONANTS = set("бвгджзклмнпрстфхцчшщ")


def add_glitch(text, cfg, rnd=random):
    """Сбой прототипа: «пр█вет» или «п-подожди». В памяти остаётся чистый текст."""
    if not cfg or rnd.random() >= cfg.get("glitch", 0):
        return text
    words = list(re.finditer(r"[А-Яа-яЁё]{4,}", text))
    if not words:
        return text
    m = rnd.choice(words)
    w = m.group(0)
    if rnd.random() < 0.35 and w[0].lower() in _CONSONANTS:
        g = f"{w[0]}-{w}"  # заикание
    else:
        i = rnd.randrange(1, len(w) - 1)
        n = 1 if rnd.random() < 0.7 or len(w) < 6 else 2
        g = w[:i] + "█" * n + w[i + n:]
    return text[:m.start()] + g + text[m.end():]
