"""Детектор повторов: одни и те же фразы, зачины и робо-детали («кулеры», «экран») в её сообщениях.

Работает в две стороны:
- до ответа — в промпт идёт «ты уже повторялась: …» (avoid);
- после ответа — проверка каждой части (issues): почти дословный повтор недавнего сообщения,
  заезженная фраза, деталь чаще, чем разрешено в карточке, тот же зачин подряд. Mind по ним
  один раз перегенерирует ответ, а оставшиеся повторы-дубли выбрасывает.

Настройки — в карточке персонажа, раздел repeats (всё необязательно):
  repeats:
    window: 30            # сколько её последних сообщений смотреть
    phrase_min: 2         # фраза из 3 слов, встретившаяся в стольких сообщениях, — заезжена
    near: 0.6             # похожесть по словам (Жаккар), выше — почти повтор
    gimmicks:             # детали не чаще раза в every её сообщений
      - {label: кулеры, words: [кулер], every: 15}
"""
import re

from .recall import STOP, WORD, stem

URL = re.compile(r"https?://\S+|www\.\S+|\S+\.(?:com|org|ru|net|io)/\S*", re.I)
OPENER_SKIP = {"а", "и", "ну", "но", "да", "нет", "я", "ты", "он", "это", "не"}


def words(text):
    return WORD.findall(URL.sub(" ", (text or "").lower().replace("ё", "е")))


def content(text):
    """Основы значимых слов по порядку."""
    return [stem(w) for w in words(text) if len(w) >= 3 and w not in STOP and not w.isdigit()]


def norm(text):
    return " ".join(words(text))


def opener(text):
    ws = words(text)
    if len(ws) < 3:  # «ага», «ок» — не зачин
        return None
    w = ws[0]
    return None if w in OPENER_SKIP or len(w) < 3 else w  # «о», «ой», «ну» в начале — не гиммик


def grams(seq, n):
    return {tuple(seq[i:i + n]) for i in range(len(seq) - n + 1)}


def jaccard(a, b):
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if a and b else 0.0


class Repeats:
    def __init__(self, cfg=None):
        cfg = cfg or {}
        self.window = int(cfg.get("window", 30))
        self.phrase_min = int(cfg.get("phrase_min", 2))
        self.near = float(cfg.get("near", 0.6))
        self.gimmicks = []
        for g in cfg.get("gimmicks") or []:
            ws = [str(w).lower().replace("ё", "е") for w in (g.get("words") or [g.get("label", "")]) if w]
            if ws:
                self.gimmicks.append({"label": str(g.get("label") or ws[0]), "words": ws, "every": int(g.get("every", 10))})

    # ---------- что заезжено ----------
    def phrases(self, texts):
        """Фразы из 3 значимых слов, встретившиеся в phrase_min разных сообщениях → как они звучали в последнем."""
        seen, surface = {}, {}
        for t in texts:
            ws = words(t)
            idx = [i for i, w in enumerate(ws) if len(w) >= 3 and w not in STOP and not w.isdigit()]
            seq = [stem(ws[i]) for i in idx]
            for g in grams(seq, 3):
                seen[g] = seen.get(g, 0) + 1
            for k in range(len(seq) - 2):
                surface[tuple(seq[k:k + 3])] = " ".join(ws[idx[k]:idx[k + 2] + 1])
        return {g: surface[g] for g, n in seen.items() if n >= self.phrase_min}

    def gimmick_hits(self, text):
        ws = words(text)
        return [g for g in self.gimmicks if any(w.startswith(p) for w in ws for p in g["words"])]

    def recent_gimmicks(self, texts):
        """Детали, которые уже были в последних every сообщениях (сейчас их лучше не трогать)."""
        out = []
        for g in self.gimmicks:
            if any(g in self.gimmick_hits(t) for t in texts[-g["every"]:]):
                out.append(g)
        return out

    def openers(self, texts, last=4):
        ops = [opener(t) for t in texts[-last:]]
        return {o for o in ops if o and ops.count(o) >= 2}

    def avoid(self, texts):
        """Для промпта: что она уже повторяла (короткий список)."""
        texts = texts[-self.window:]
        out = [f"«{s}»" for s in list(self.phrases(texts).values())[-5:]]
        out += [f"про {g['label']}" for g in self.recent_gimmicks(texts)]
        out += [f"начинать с «{o}»" for o in self.openers(texts)]
        return out

    # ---------- проверка ответа ----------
    def issues(self, text, texts):
        """Повторы в одной части ответа относительно её прошлых сообщений. [] — чисто."""
        texts = texts[-self.window:]
        out = []
        n = norm(text)
        seq = content(text)
        dup = False
        for t in texts:
            if len(n.split()) >= 3 and n == norm(t):
                out.append(f"дословно повторяет «{t[:60]}»")
                dup = True
                break
            other = content(t)
            if len(seq) >= 4 and len(other) >= 4 and jaccard(seq, other) >= self.near:
                out.append(f"почти повторяет «{t[:60]}»")
                dup = True
                break
        if not dup:
            worn = self.phrases(texts)
            for g in grams(seq, 3):
                if g in worn:
                    out.append(f"снова «{worn[g]}»")
                    break
        recent = self.recent_gimmicks(texts)
        for g in self.gimmick_hits(text):
            if g in recent:
                out.append(f"снова про {g['label']}")
        o = opener(text)
        if o and o in [opener(t) for t in texts[-2:]]:
            out.append(f"опять начинает с «{o}»")
        return out

    def check(self, parts, texts):
        """Проверить все части ответа; каждая следующая сверяется и с предыдущими частями. → [(i, issues)]"""
        seen, found = list(texts), []
        for i, p in enumerate(parts):
            iss = self.issues(p, seen)
            if iss:
                found.append((i, iss))
            seen.append(p)
        return found

    @staticmethod
    def is_dup(issues):
        return any(x.startswith(("дословно", "почти")) for x in issues)
