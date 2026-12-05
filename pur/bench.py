"""Стенд v2: «прожить неделю за минуту» — всё ядро целиком, без сети и без настоящей модели.

Работает настоящее: часы (поддельные, но всё берёт время у них), жизнь, доступность, чтение сообщений,
инициатива, обещания, рефлексия, дневник, детектор повторов, зрение и слух. Подменены только модель
(WeekLLM — правдоподобные ответы по тому, что в промпте) и мессенджер (запоминает отправленное).
Собеседник — по сценарию (ScriptedUser): утро, обед, вечерний разговор, день без связи, ночное
сообщение, фото, голосовое, дело с датой. В конце — проверка журнала (pur/audit.py).

    python tools/week.py --days 7 --seed 1
"""
import asyncio
import json
import os
import random
import re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
for k, v in (("LLM_API_KEY", "bench"), ("OWNER_TG", "111"), ("TG_ALLOWED_IDS", "111"), ("TG_ADMIN_IDS", "111")):
    os.environ.setdefault(k, v)

from . import prompts  # noqa: E402
from .audit import Audit  # noqa: E402
from .clock import FakeClock  # noqa: E402
from .platforms.base import Incoming, Platform  # noqa: E402
from .store import Store  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")
LIFE_RE = re.compile(r"- сейчас ты ([^;\n,]+)")

HIS = {
    "morning": ["доброе утро", "утро) как спалось?", "привет, я проснулся", "доброе. ты уже встала?"],
    "noon": ["как дела?", "чем занята?", "я на обеде, скучно", "что делаешь?", "смотри, снег пошёл"],
    "evening": ["привет, я дома", "я вернулся", "ну что, как день прошёл?", "фух, наконец-то вечер"],
    "talk": ["а что ты сегодня делала?", "расскажи что-нибудь", "у меня на работе завал", "я сегодня устал",
             "а что ты смотришь сейчас?", "как там твои ловушки?", "миша опять чай пил?", "хаха", "понятно",
             "интересно", "а 03 дома?", "что паяешь?", "погода сегодня мерзкая", "я ужинаю", "ты молодец",
             "а что на завтра планируешь?", "я читал про старые радиоприёмники", "ага", "ну рассказывай"],
    "bye": ["ладно, я спать", "спокойной ночи", "всё, я отключаюсь, завтра рано вставать", "пойду спать, пока"],
    "answer": ["о, круто", "ахах, правда?", "привет) я тут", "ого", "ну ты даёшь"],
}
HER_OPEN = ["", "", "", "ой, ", "слушай, ", "м, ", "ахах, ", "ну ", "о, ", "так, "]
HER_BODY = ["{life} сейчас", "я тут {life}", "звучит тяжело", "ты хоть поел", "у вас тоже снег", "я рада, что ты написал",
            "а я думала, ты занят", "мне нравится, когда ты рассказываешь", "погоди, {life}", "серьёзно",
            "расскажи подробнее", "у меня тоже бывает такое", "а что было дальше", "это смешно", "не знала",
            "миша сегодня опять ворчал", "за окном темнеет рано", "я бы так не смогла", "ну и денёк у тебя",
            "мне бы твоё терпение", "звучит как приключение", "я запомню", "а ты сам как думаешь", "ты устал",
            "интересно, что бы сказала 03", "хорошо, что ты дома", "я пока {life}", "сегодня тихо", "ну рассказывай"]
HER_TAIL = ["", "", "", "?", ")", " =)", "..", " — а у тебя как?", ", кстати"]
SEE = ["кот на подоконнике щурится на снег", "кружка чая и раскрытая тетрадь", "закат над многоэтажками"]


class BenchPlatform(Platform):
    name = "telegram"
    limit = 4000

    def __init__(self, clock):
        super().__init__()
        self.clock = clock
        self.sent, self.n = [], 0

    async def send(self, chat_id, text, reply_to=None, markup=None):
        self.n += 1
        self.sent.append({"ts": self.clock.time(), "chat": chat_id, "text": text})
        return f"b{self.n}"

    def can_react(self, emoji):
        return True

    async def react(self, chat_id, msg_id, emoji):
        return True

    async def download(self, ref):
        return b"\xff\xd8bench"


class WeekLLM:
    """Правдоподобная «модель»: отвечает по блоку о её жизни, рефлексия и дневник — по шаблону."""

    def __init__(self, rng):
        self.rng = rng
        self.calls, self.stats_rows = [], []
        self.loop_said = False
        self.now_ts = 0

    def chain(self, role):
        class P:
            name = "bench"
        return [("bench-" + role, P())]

    def stats(self, since):
        return []

    async def close(self):
        pass

    async def transcribe(self, data, filename, mime, language=""):
        self.calls.append(("audio", None))
        return "короче я сегодня наконец закрыл проект, представляешь"

    async def chat(self, role, messages, **kw):
        self.calls.append((role, messages))
        await asyncio.sleep(0)
        if role == "vision":
            return self.rng.choice(SEE)
        if role == "smart":
            p = messages[-1]["content"] if isinstance(messages[-1]["content"], str) else ""
            if "ИЗВЕСТНЫЕ ФАКТЫ" in p:
                loops = []
                if "экзамен" in p and not self.loop_said:
                    self.loop_said = True
                    when = (datetime.fromtimestamp(self.now_ts, TZ) + timedelta(days=2)).strftime("%Y-%m-%d")
                    loops = [{"text": "экзамен по физике", "when": when, "ask": "как сдал физику"}]
                return json.dumps({"summary": "Болтали про день, он устаёт на работе.", "mood": "тепло",
                                   "facts": [], "loops": loops, "people": {}, "bond": 1}, ensure_ascii=False)
            if "дневник" in p:
                return self.rng.choice(["Сегодня был тихий день. Он вечером писал, и стало теплее.",
                                        "Возилась с паяльником, потом болтали. Хороший день.",
                                        "За окном снег. Он устал на работе, я старалась его развеселить."])
            if "шахматная память" in p:
                return "Играет осторожно."
            return "{}"
        sysp = messages[0]["content"]
        m = LIFE_RE.search(sysp)
        life = (m.group(1) if m else "сижу у себя").strip().lower()[:60]
        situation = "СЕЙЧАС:" in sysp
        last = messages[-1]["content"] if messages[-1]["role"] == "user" else ""
        bare = re.sub(r"^(\[[^\]]*\]\s*|\([^)]*\)\s*)+", "", last).strip().lower()
        if not situation and bare in ("ага", "понятно", "хаха") and self.rng.random() < 0.5:
            return json.dumps({"thought": "", "decision": "react", "reaction": "👍", "messages": []})
        n = 1 + (self.rng.random() < 0.35)
        body = [b for b in HER_BODY if "{life}" not in b or self.rng.random() < 0.25]
        texts = [(self.rng.choice(HER_OPEN) + self.rng.choice(body) + self.rng.choice(HER_TAIL)).format(life=life)
                 for _ in range(n)]
        if situation:
            texts = [self.rng.choice(["слушай, ", "эй, ", "", "о, ", "ты тут? "]) + self.rng.choice(
                [f"я тут {life}", "вспомнила про тебя", "у меня тут новости", "как ты там?", "ты как, живой?",
                 "смотри, что было", "проснулась уже", "соскучилась немного"]) + self.rng.choice(["", ")", "?", ". у тебя как?"])]
        acts = []
        beat = re.search(r"\(метка ([\w-]+)\)", sysp)
        if beat and "действие story с этой меткой" in sysp and self.rng.random() < 0.7:
            acts.append({"type": "story", "id": beat.group(1)})
            texts = ["слушай, хочу кое-что рассказать о себе"]
        if not situation and self.rng.random() < 0.04:
            acts.append({"type": "promise", "minutes": 20, "text": "дописать ему, чем кончилось"})
        return json.dumps({"thought": "отвечу", "decision": "reply", "messages": [{"text": t} for t in texts],
                           "actions": acts}, ensure_ascii=False)


class ScriptedUser:
    """Он: пишет по распорядку дня и иногда отвечает на её «первые» сообщения."""

    def __init__(self, mind, plat, clock, rng, start, days):
        self.mind, self.plat, self.clock, self.rng = mind, plat, clock, rng
        self.n = 0
        self.plan = self.make_plan(start, days)
        self.session = None          # вечерний разговор: сколько реплик осталось
        self.seen_sent = 0
        self.log = []

    def make_plan(self, start, days):
        rng, out = self.rng, []
        silent_day = rng.randrange(1, max(2, days))
        for d in range(days):
            day = start + timedelta(days=d)
            if d == silent_day:
                continue  # день без него
            if rng.random() < 0.7:
                out.append((day.replace(hour=8, minute=rng.randrange(10, 55)), "morning", None))
            if rng.random() < 0.4:
                out.append((day.replace(hour=13, minute=rng.randrange(0, 50)), "noon", None))
            if rng.random() < 0.9:
                out.append((day.replace(hour=rng.randrange(19, 22), minute=rng.randrange(0, 59)), "evening", None))
        sp = start + timedelta(days=min(2, days - 1))
        out.append((sp.replace(hour=2, minute=30) + timedelta(days=1), "night", "ты спишь?"))
        out.append(((start + timedelta(days=min(1, days - 1))).replace(hour=20, minute=10), "fact",
                    "кстати, в пятницу у меня экзамен по физике, переживаю"))
        out.append(((start + timedelta(days=min(3, days - 1))).replace(hour=13, minute=20), "photo", None))
        out.append(((start + timedelta(days=min(4, days - 1))).replace(hour=20, minute=40), "voice", None))
        return sorted((t.timestamp(), k, txt) for t, k, txt in out)

    def incoming(self, text, media=None, atts=None):
        self.n += 1
        return Incoming(platform="telegram", chat_id="111", chat_kind="dm", chat_title="Алекс", user_id="111",
                        user_name="Алекс", text=text, msg_id=f"u{self.n}", media=media or [], attachments=atts or [])

    async def say(self, text, **kw):
        self.log.append((self.clock.time(), text or kw.get("media", [""])[0]))
        await self.mind.on_incoming(self.incoming(text, **kw))

    async def step(self, now):
        while self.plan and self.plan[0][0] <= now:
            _, kind, txt = self.plan.pop(0)
            if kind == "photo":
                await self.say("смотри", media=["фото"], atts=[{"kind": "image", "label": "фото", "ref": "p1", "mime": "image/jpeg"}])
            elif kind == "voice":
                await self.say("", media=["голосовое 0:07"], atts=[{"kind": "voice", "label": "голосовое 0:07", "ref": "v1",
                                                                   "duration": 7}])
            else:
                await self.say(txt or self.rng.choice(HIS[kind]))
                if kind == "evening":
                    self.session = {"left": self.rng.randrange(4, 11), "wait_from": now}
        # её новые сообщения
        new = self.plat.sent[self.seen_sent:]
        self.seen_sent = len(self.plat.sent)
        if new:
            if self.session:
                self.session["reply_at"] = now + self.rng.uniform(40, 200)
            elif self.rng.random() < 0.7 and self.clock.local(now).hour in range(8, 24):
                self.session = {"left": self.rng.randrange(1, 4), "reply_at": now + self.rng.uniform(5, 50) * 60, "answer": True}
        s = self.session
        if s and s.get("reply_at") and now >= s["reply_at"]:
            s["reply_at"] = None
            s["left"] -= 1
            if s["left"] <= 0:
                await self.say(self.rng.choice(HIS["bye"]) if self.clock.local(now).hour >= 21 else "ладно, побежал")
                self.session = None
            else:
                await self.say(self.rng.choice(HIS["answer"] if s.pop("answer", False) else HIS["talk"]))
        elif s and not s.get("reply_at") and now - s.get("wait_from", now) > 3 * 3600:
            self.session = None  # она так и не ответила — он ушёл


async def simulate(days=7, seed=1, start=None, step=60, progress=None):
    """Прожить days дней. → (mind, life, user, report)."""
    from .app import build
    os.environ.update(OWNER_TG="111", TG_ALLOWED_IDS="111", TG_ADMIN_IDS="111", FAST_MODE="0")
    random.seed(seed)  # паузы и стиль ответа в ядре — из общего random: неделя должна повторяться
    start = start or datetime(2026, 11, 9, 7, 0, tzinfo=TZ)
    clock = FakeClock(start)
    store = Store(":memory:")
    plat = BenchPlatform(clock)
    llm = WeekLLM(random.Random(seed + 100))
    mind, life = build({"telegram": plat}, clock=clock, store=store, llm=llm, search=None, rng=random.Random(seed))
    mind.search = None
    store.set_setting("fast", "0")  # неделя — всегда обычный режим, даже если в .env FAST_MODE=1
    mind.senses.ffmpeg = None
    user = ScriptedUser(mind, plat, clock, random.Random(seed + 7), start, days)
    end = start.timestamp() + days * 86400
    t = start.timestamp()
    last_day = None
    while t < end:
        t += step
        clock.t = max(clock.t, t)
        llm.now_ts = clock.t
        await user.step(clock.t)
        await life.tick()
        for _ in range(60):  # дать задачам доработать (паузы и «печатает» двигают часы сами)
            await asyncio.sleep(0)
            if not any(not x.done() for x in mind.tasks):
                break
        day = clock.local(clock.t).date()
        if progress and day != last_day:
            last_day = day
            progress(day)
    for _ in range(400):
        await asyncio.sleep(0)
    iid = store.val("SELECT id FROM instances ORDER BY id LIMIT 1")
    report = Audit(mind).run(iid, since=start.timestamp(), until=clock.time())
    report["iid"] = iid
    return mind, life, user, report


def day_report(mind, since, until, iid=None):
    """Как прошёл каждый её день: занятия и сколько переписывались."""
    loc = mind.clock.local
    iid = iid or mind.store.val("SELECT id FROM instances ORDER BY id LIMIT 1")
    tl = Audit(mind).timeline(iid, until)
    msgs = mind.store.all("SELECT role, content, ts FROM messages ORDER BY id")
    lines = []
    d = loc(since).date()
    while datetime.combine(d, datetime.min.time(), TZ).timestamp() < until:
        a = datetime.combine(d, datetime.min.time(), TZ).timestamp()
        b = a + 86400
        acts = [x for x in tl if x[0] < b and x[1] > a and x[1] - x[0] >= 20 * 60]
        his = sum(1 for m in msgs if m["role"] == "user" and a <= m["ts"] < b)
        her = sum(1 for m in msgs if m["role"] == "assistant" and a <= m["ts"] < b)
        lines.append(f"\n{d:%a %d.%m}: он {his}, она {her} сообщений")
        for x in acts:
            lines.append(f"  {loc(max(x[0], a)):%H:%M}–{loc(min(x[1], b)):%H:%M} {x[3]}")
        d += timedelta(days=1)
    return "\n".join(lines)


__all__ = ["simulate", "day_report", "WeekLLM", "ScriptedUser", "prompts"]
