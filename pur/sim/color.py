"""Краски жизни: то, что правила не придумают, дописывает модель (роль smart), фоном.

- какой сериал, книгу, игру, фильм она начала — только реально существующие, по её вкусам (tastes.yaml);
- новость дня — настоящая, через поиск по её темам;
- записка Миши, что нашла в студии, какой детали не хватило — коротко и в духе её мира.

Пока модель не ответила (или не смогла), в журнале стоит запасная формулировка — жизнь не ждёт.
"""
import asyncio
import json
import logging
import random

from ..textutil import parse_json
from .engine import LifeSim

log = logging.getLogger("color")
MAX_PER_HOUR = 30
KIND_RU = {"series": ("новый сериал или аниме", "смотреть", "серий в сезоне (или всего, если сезон один), до 26"),
           "film": ("новый фильм", "посмотреть", None),
           "book": ("новую книгу", "читать", "глав (примерно)"),
           "game": ("новую игру", "играть", "вечеров, чтобы пройти (5–15)")}
SLOT_HINT = {
    "note": "текст короткой записки от Миши (звукорежиссёр, ворчливый и добрый, пьёт много чая), в кавычках «…»",
    "words": "чем кончилось столкновение с Мишей — пара слов",
    "item": "что она нашла в студии звукозаписи при уборке (мелкая вещь, конкретно)",
    "part": "какой детали не хватило (конкретная радиодеталь, в родительном падеже)",
    "topic": "тема из книги, на которой она застряла или которую поняла",
}


class Colorist:
    def __init__(self, mind, sim: LifeSim):
        self.mind, self.sim = mind, sim
        self.store, self.llm, self.clock = mind.store, mind.llm, mind.clock
        self.sem = asyncio.Semaphore(1)
        self.calls = []
        sim.on_event = self.on_event
        sim.on_media = self.on_media

    def budget(self):
        now = self.clock.time()
        self.calls = [t for t in self.calls if now - t < 3600]
        if len(self.calls) >= MAX_PER_HOUR:
            return False
        self.calls.append(now)
        return True

    # ---------- хуки симуляции ----------
    def on_media(self, iid, kind):
        self.mind.spawn(self._run(self.pick_media, iid, kind))

    def on_event(self, iid, row):
        data = row.get("data") or {}
        if data.get("need") or (data.get("color") and row["significance"] >= 3) or row["kind"] == "news_item":
            self.mind.spawn(self._run(self.color_event, iid, row["id"]))

    async def _run(self, fn, *args):
        async with self.sem:
            try:
                await fn(*args)
            except Exception as e:
                log.warning("краски: %s", str(e)[:200])

    # ---------- медиа ----------
    async def pick_media(self, iid, kind):
        st = self.sim.get(iid)
        m = st["media"].get(kind) or {}
        if m.get("title") or not self.budget():
            return
        tastes = self.sim.world["tastes"]
        what, verb, count = KIND_RU[kind]
        likes = (tastes.get("media") or {}) if kind in ("series", "film") else (tastes.get(kind + "s") or {})
        seen = [x for x in st.get("media_history", [])][-25:]
        prompt = (f"Персонаж: {self.mind.char.name} — {str(self.mind.char.get('bio', ''))[:500]}\n"
                  f"Она хочет начать {verb} {what}. Её вкусы: {json.dumps(likes, ensure_ascii=False)}.\n"
                  f"Уже было (не повторять): {', '.join(seen) or 'ничего'}.\n"
                  f"Выбери одно реально существующее, известное произведение (название — как его знают в России). "
                  f"Верни только JSON: {{\"title\": \"название\"" + (f", \"total\": число — {count}" if count else "") + "}")
        raw = await self.llm.chat("smart", [{"role": "user", "content": prompt}], max_tokens=300, temperature=0.9)
        data = parse_json(raw) or {}
        title = str(data.get("title") or "").strip().strip("«»\"")[:80]
        if not title:
            return
        st = self.sim.get(iid)
        m = st["media"].setdefault(kind, {})
        m["title"] = title
        m.pop("pending", None)
        try:
            total = int(data.get("total") or 0)
        except (TypeError, ValueError):
            total = 0
        if total:
            m["total"] = max(1, min(total, 60))
        st.setdefault("media_history", []).append(title)
        st["media_history"] = st["media_history"][-40:]
        self.sim.save(iid, st)
        log.info("жизнь #%s: %s — «%s»%s", iid, what, title, f" ({total})" if total else "")
        # события, которые ждали название
        for e in self.store.all("SELECT id FROM events WHERE instance_id=? AND data LIKE '%\"media\"%' AND ts>?",
                                iid, self.clock.time() - 86400):
            await self.color_event(iid, e["id"], only_media=True)

    # ---------- события ----------
    async def color_event(self, iid, eid, only_media=False):
        row = self.store.one("SELECT * FROM events WHERE id=?", eid)
        if not row:
            return
        try:
            data = json.loads(row["data"] or "{}")
        except ValueError:
            return
        slots, need = data.get("slots") or {}, list(data.get("need") or [])
        tpl = data.get("template") or row["text"]
        st = self.sim.get(iid)
        if "media" in need:
            kind = next((k for k in ("series", "film", "book", "game") if (st["media"].get(k) or {}).get("title")
                         and k in (row["kind"] + " " + tpl)), None)
            act_kind = {"series_cliffhanger": "series", "series_finale": "series", "film_loved": "film",
                        "film_sad_end": "film", "game_beat_hard": "game", "game_rage": "game"}.get(row["kind"], kind)
            title = (st["media"].get(act_kind) or {}).get("title") if act_kind else None
            if act_kind == "film" and not title:
                title = st["media"].get("film_last")
            if title:
                slots["media"] = title
                need.remove("media")
        if only_media and need:
            return self._save(row, data, tpl, slots, need)
        if row["kind"] == "news_item" and "news" in need and self.budget():
            news = await self.news()
            if news:
                slots["news"] = news
                need.remove("news")
        rest = [s for s in need if s in SLOT_HINT or s not in ("media", "news")]
        if rest and self.budget():
            ask = "\n".join(f'"{s}": {SLOT_HINT.get(s, "короткая конкретная деталь")}' for s in rest)
            prompt = (f"Ты дописываешь деталь к записи в журнале жизни персонажа. {self.mind.char.name} — "
                      f"{str(self.mind.char.get('bio', ''))[:400]}\n"
                      f"Её мир: дом на краю города рядом со студией звукозаписи, поле, еловый лес, пайка и электроника.\n"
                      f"Запись: «{tpl}». Заполни поля коротко (до 10 слов), конкретно, по-русски:\n{ask}\n"
                      f"Верни только JSON с этими полями.")
            got = parse_json(await self.llm.chat("smart", [{"role": "user", "content": prompt}], max_tokens=300,
                                                 temperature=0.9)) or {}
            for s in rest:
                v = str(got.get(s) or "").strip()
                if v:
                    slots[s] = v[:120]
                    need.remove(s)
        elif not need and data.get("color") and row["significance"] >= 3 and not data.get("detail") and self.budget():
            prompt = (f"Запись в журнале жизни персонажа {self.mind.char.name}: «{row['text']}». "
                      f"Допиши одну короткую живую деталь (до 8 слов), без повторов, по-русски. Верни JSON {{\"detail\": \"…\"}}")
            got = parse_json(await self.llm.chat("smart", [{"role": "user", "content": prompt}], max_tokens=120)) or {}
            detail = str(got.get("detail") or "").strip().rstrip(".")
            if detail:
                data["detail"] = detail[:100]
        self._save(row, data, tpl, slots, need)

    def _save(self, row, data, tpl, slots, need):
        data["slots"], data["need"] = slots, need
        text = LifeSim.render(tpl, slots) + (f" — {data['detail']}" if data.get("detail") else "")
        if text != row["text"] or need != json.loads(row["data"] or "{}").get("need"):
            self.store.run("UPDATE events SET text=?, data=? WHERE id=?", text, json.dumps(data, ensure_ascii=False), row["id"])
            if text != row["text"]:
                log.info("краски: %s", text)

    async def news(self):
        topics = self.sim.world["tastes"].get("news_topics") or ["электроника"]
        topic = random.choice(topics)
        search = self.mind.search
        if not search:
            return None
        month = self.clock.now().strftime("%m.%Y")
        results = await search.find(f"{topic} новости {month}")
        if not results:
            return None
        prompt = (f"Вот результаты поиска новостей по теме «{topic}»:\n{results[:3000]}\n\n"
                  f"Выбери одну настоящую свежую новость и перескажи её одной строкой (10–20 слов), по-русски, "
                  f"как её запомнил бы любопытный человек. Не выдумывай. Верни JSON {{\"news\": \"…\"}}")
        got = parse_json(await self.llm.chat("smart", [{"role": "user", "content": prompt}], max_tokens=200,
                                             temperature=0.3)) or {}
        n = str(got.get("news") or "").strip()
        return n[:200] or None

