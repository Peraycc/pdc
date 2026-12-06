"""Симуляция жизни (этап M2). Мир живёт без пользователя, по настоящим часам.

Состояние каждой копии её жизни (инстанса) лежит в instances.state["life"]:
место, занятие (с началом, концом, маршрутом и заранее разыгранными событиями), заряд, настроение,
потребности, обязанности, проекты, медиа, день по часам, живая переписка.

step() догоняет время кусками до 15 минут: тратит заряд, двигает потребности и настроение,
срабатывают события, заканчиваются занятия и выбираются новые. Модель здесь не нужна:
«краски» (названия сериалов, новости, записки) дописывает color.Colorist фоном.
"""
import json
import logging
import math
import random
import re
from datetime import timedelta

from ..cognition.contracts import COGNITION_BIAS_KEY, GOAL_BIAS_BOUNDS
from .sky import meteor_shower, moon_label, moon_phase, season, sun_crossings, sun_elevation
from ..textutil import plural
from .weather import Weather

log = logging.getLogger("sim")
CHUNK = 15 * 60
CATCHUP_MAX = 36 * 3600
TIMELINE_KEEP = 8 * 86400   # неделя с запасом — для проверки журнала (pur/audit.py)
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
OUTDOOR = {"fields", "forest", "lake"}
SLOT_RE = re.compile(r"\{(\w+)\}")
FALLBACK = {
    "media": "что-то своё", "news": "что-то про электронику", "note": "«чайник не трогать»",
    "words": "кивнули друг другу и разошлись", "item": "чей-то медиатор", "part": "одной мелкой детали",
    "parcel": "детали", "stranger": "собачника", "topic": "одну тему", "animal": "кто-то", "action": "мелькнул",
    "trap": "ловушка", "days": "пару", "n": "300", "constellation": "Кассиопею", "episodes": "пару",
    "project": "дело", "project_step": "своё", "trap_summary": "ничего особенного", "topic_hint": "",
}
SIGNAL_MODE = {"wifi": "glance", "4g": "glance", "weak": "weak", "none": "none"}
REASONS = {
    "series": "досмотрела серию", "film": "поставила фильм на паузу", "book": "дочитала главу",
    "game": "дошла до сохранения", "hands": "отложила паяльник", "clean": "отложила тряпку",
    "clean_big": "отложила тряпку", "glance": "заглянула в телефон", "weak": "в лесу связь еле ловит — сообщения пришли пачкой",
    "none": "вышла туда, где ловит сеть", "asleep": "проснулась и сняла себя с зарядки",
}


def you_form(name):
    """«гуляет по полю» → «гуляешь по полю»: названия занятий в мире — от третьего лица (для пульта и статуса)."""
    head, sep, rest = (name or "").partition(" ")
    for a, b in (("ется", "ешься"), ("ится", "ишься"), ("ет", "ешь"), ("ит", "ишь")):
        if head.endswith(a) and len(head) > len(a) + 1:
            return (head[:-len(a)] + b + sep + rest).replace("с тобой", "с ним")
    return name


def in_hours(h, rng):
    a, b = rng
    return a <= h < b or a <= h + 24 < b


def as_list(v):
    return v if isinstance(v, list) else [] if v is None else [v]


class LifeSim:
    def __init__(self, world, store, clock, weather=None, rng=None, bond_of=None):
        self.world, self.store, self.clock = world, store, clock
        loc = world["world"].get("location") or {}
        self.lat, self.lon = float(loc.get("lat", 55.55)), float(loc.get("lon", 37.55))
        self.weather = weather or Weather(store, clock, self.lat, self.lon, offline=True)
        self.rng = rng or random.Random()
        self.bond_of = bond_of or (lambda iid: 20.0)   # отношение владельца — для базового настроения
        self.on_event = None        # callback(iid, event_row) — краски, инициатива (M4)
        self.on_media = None        # callback(iid, kind) — выбрать новый сериал/книгу/игру
        self._event_listeners = []
        self._activity_listeners = []
        self._sun_cache = {}
        self._bond = 20.0
        self._iid = None

    def add_event_listener(self, cb):
        """Добавить синхронного слушателя событий симуляции: cb(iid, event_row)."""
        if cb and cb not in self._event_listeners:
            self._event_listeners.append(cb)

    def add_activity_listener(self, cb):
        """Добавить синхронного слушателя завершённых занятий: cb(iid, act, st)."""
        if cb and cb not in self._activity_listeners:
            self._activity_listeners.append(cb)

    def _cognition_bias(self, iid=None):
        """Совещательные смещения от GoalManager из корневого ключа instances.state['cognition_bias']."""
        iid = iid if iid is not None else self._iid
        if iid is None:
            return {}
        raw = self.store.get_state("instances", iid).get(COGNITION_BIAS_KEY)
        return raw if isinstance(raw, dict) else {}

    # ================= данные мира =================
    @property
    def acts(self):
        return {a["id"]: a for a in self.world["activities"].get("activities", [])}

    @property
    def evts(self):
        return {e["id"]: e for e in self.world["events"].get("events", [])}

    @property
    def body(self):
        return (self.world.character.get("sim") or {}).get("body", {})

    @property
    def simcfg(self):
        return self.world.character.get("sim") or {}

    def place(self, pid):
        return (self.world["world"].get("places") or {}).get(pid, {"name": pid})

    def signal(self, pid):
        return self.place(pid).get("signal", "none")

    def path_min(self, a, b):
        for x, y, m in self.world["world"].get("paths", []):
            if {x, y} == {a, b}:
                return m
        return 5

    def walk_home(self, pid):
        """Минут до дома по графу мест."""
        order = ["house", "fields", "forest", "lake"]
        if pid not in order:
            return 1
        i = order.index(pid)
        return sum(self.path_min(order[k], order[k + 1]) for k in range(i))

    # ================= время, свет, люди =================
    def local(self, ts):
        return self.clock.local(ts)

    def hour(self, ts):
        d = self.local(ts)
        return d.hour + d.minute / 60

    def day_type(self, ts):
        wd = DAYS[self.local(ts).weekday()]
        for k, days in (self.world["world"].get("calendar") or {}).get("day_types", {}).items():
            if wd in days:
                return k
        return "studio_on"

    def day_key(self, ts):
        """Её «сутки» начинаются в 5 утра: ночь после полуночи — ещё вчерашний вечер."""
        return (self.local(ts) - timedelta(hours=5)).strftime("%Y-%m-%d")

    def sun_times(self, ts):
        d = self.local(ts).replace(hour=0, minute=0, second=0, microsecond=0)
        key = d.date().isoformat()
        if key not in self._sun_cache:
            rise, sset = sun_crossings(d.timestamp(), self.lat, self.lon)
            _, dark = sun_crossings(d.timestamp(), self.lat, self.lon, level=float(
                (self.world["world"].get("light") or {}).get("dark_sun_below", -12)))
            if len(self._sun_cache) > 30:
                self._sun_cache.clear()
            self._sun_cache[key] = (rise, sset, dark)
        return self._sun_cache[key]

    def daylight(self, ts):
        return sun_elevation(ts, self.lat, self.lon) > -0.833

    def dark(self, ts):
        return sun_elevation(ts, self.lat, self.lon) < float((self.world["world"].get("light") or {}).get("dark_sun_below", -12))

    def studio_busy(self, ts):
        """В студии люди (Миша, музыканты) — туда она не ходит."""
        return self.day_type(ts) == "studio_on" and 10.5 <= self.hour(ts) < 20.5

    def p03_home(self, ts):
        return not self.studio_busy(ts)

    def misha_here(self, ts):
        return self.studio_busy(ts)

    def heavy_rain(self, w):
        return w["precip"] >= float((self.world["world"].get("weather") or {}).get("heavy_rain_mm_h", 4))

    def lake_ice(self, ts, w=None):
        d = self.local(ts)
        md = d.strftime("%m-%d")
        rng = (self.world["world"].get("calendar") or {}).get("lake_ice") or {"from": "11-25", "to": "04-10"}
        in_window = md >= rng["from"] or md <= rng["to"]
        return in_window and (w or self.weather.at(ts))["temp"] < 3

    def mood_base(self):
        return self.world.character.stage(self._bond).get("mood_base") or {"valence": 0.0, "arousal": 0.5}

    def mood_label(self, mood):
        """Метка настроения: зона из карточки, а между зонами — ближайшая («ровно» — только если зон нет)."""
        v, a = mood["v"], mood["a"]
        labels = [x for x in (self.simcfg.get("mood") or {}).get("labels", []) if x.get("name") != "ровно"]
        best, dist = "ровно", 9.0
        for lab in labels:
            dv = max(lab["valence"][0] - v, 0, v - lab["valence"][1])
            da = max(lab["arousal"][0] - a, 0, a - lab["arousal"][1])
            d = (dv * dv + da * da) ** 0.5
            if d < dist:
                best, dist = lab["name"], d
        return best if dist < 0.25 else "ровно"

    # ================= состояние =================
    def get(self, iid):
        self._iid = iid
        st = self.store.get_state("instances", iid).get("life")
        if not st:
            st = self.fresh(iid, self.clock.time())
            self.save(iid, st)
        return st

    def save(self, iid, st):
        self.store.patch_state("instances", iid, life=st)

    def fresh(self, iid, now):
        b = self.body
        needs = {k: float(v.get("start", 0.3)) for k, v in (self.simcfg.get("needs") or {}).items()}
        base = self.world.character.stage(self.bond_of(iid)).get("mood_base") or {"valence": 0, "arousal": 0.5}
        st = {"t": now, "place": "room01", "act": None, "charge": float(b.get("charge_start", 80)),
              "mood": {"v": float(base.get("valence", 0)), "a": float(base.get("arousal", 0.5))},
              "needs": needs, "last": {}, "duties": {"clean_toggle": True, "traps_next": now + self.rng.uniform(0.3, 1.5) * 86400,
                                                     "big_last": now - 3 * 86400},
              "projects": {}, "media": {}, "timeline": [], "chat_until": 0, "marks": {}, "logs": {}, "rand": 0}
        for pid, init in ((self.world["projects"] or {}).get("initial_state") or {}).items():
            self.project_start(st, pid, now, at_step=init.get("step"))
            if init.get("step") == "wait":
                st["projects"][pid]["wait_until"] = now + self.rng.uniform(1, 4) * 86400
        log.info("жизнь #%s начата: %s", iid, self.local(now).strftime("%d.%m %H:%M"))
        return st

    # ================= главный шаг =================
    def step(self, iid, until=None):
        """Догнать жизнь до момента until (по умолчанию — сейчас). Возвращает новые события."""
        self._iid = iid
        self._bond = self.bond_of(iid)
        st = self.get(iid)
        now = until or self.clock.time()
        if now - st["t"] > CATCHUP_MAX:  # ядро долго не работало — жизнь «продолжилась» без подробностей
            log.info("жизнь #%s: перерыв %.0f ч — начинаю с текущего момента", iid, (now - st["t"]) / 3600)
            if st.get("act"):
                self.finish(iid, st, st["act"]["end"], silent=True)
            st["t"], st["act"] = now - 60, None
            st["charge"] = max(st["charge"], 60.0)
        new_events = []
        guard = 0
        while st["t"] < now - 0.5 and guard < 5000:
            guard += 1
            if not st.get("act"):
                self.start_next(iid, st, st["t"])
            act = st["act"]
            nxt = min([now, act["end"], st["t"] + CHUNK] + [e[0] for e in act.get("ev", []) if e[0] > st["t"]])
            hour_edge = (math.floor(st["t"] / 3600) + 1) * 3600
            nxt = min(nxt, hour_edge)
            if nxt <= st["t"]:
                nxt = st["t"] + 1
            self.advance(st, st["t"], nxt)
            st["t"] = nxt
            for e in [e for e in act.get("ev", []) if e[0] <= st["t"]]:
                act["ev"].remove(e)
                row = self.fire(iid, st, e[1], e[0], e[2] if len(e) > 2 else {})
                if row:
                    new_events.append(row)
            new_events += self.check_body(iid, st)
            if st["t"] >= hour_edge - 0.5:
                new_events += self.hourly(iid, st, st["t"])
            if st.get("act") and st["t"] >= st["act"]["end"] - 0.5:
                new_events += self.finish(iid, st, st["t"])
        if not st.get("act"):
            self.start_next(iid, st, st["t"])
        st["place"] = self.place_at(st, st["t"])
        self.save(iid, st)
        return new_events

    # ================= непрерывное =================
    def advance(self, st, t0, t1):
        hours = (t1 - t0) / 3600
        if hours <= 0:
            return
        act = st["act"] or {}
        a = self.acts.get(act.get("id"), {})
        chatting = st.get("chat_until", 0) > t0 and act.get("id") != "sleep"
        if chatting and act.get("id") not in ("chat", "chess"):  # занятие на паузе: конец и события сдвигаются
            act["end"] += t1 - t0
            act["ev"] = [[e[0] + (t1 - t0)] + e[1:] for e in act.get("ev", [])]
            act["route"] = [[p, s + (t1 - t0) if s >= t0 else s, e + (t1 - t0) if e >= t0 else e]
                            for p, s, e in act.get("route", [])]
            act["paused"] = act.get("paused", 0) + (t1 - t0)
        if chatting:
            drain = 3.0
            needs_use = {"social": 0.6}
        else:
            drain = float(a.get("drain", self.body.get("drain_idle", 3)))
            needs_use = a.get("needs") or {}
        place = self.place_at(st, t0)
        if drain > 0 and place in OUTDOOR:
            temp = self.weather.at(t0)["temp"]
            for c in sorted(self.body.get("cold", []), key=lambda c: c["below"]):
                if temp < c["below"]:
                    drain *= c["mult"]
                    break
        st["charge"] = max(0.0, min(100.0, st["charge"] - drain * hours))
        asleep = act.get("id") == "sleep"
        for k, cfg in (self.simcfg.get("needs") or {}).items():
            grow = 0.0 if asleep else float(cfg.get("grow_per_h", 0.03))  # во сне ни по кому не скучает
            v = st["needs"].get(k, 0.3) + grow * hours - float(needs_use.get(k, 0)) * hours
            st["needs"][k] = max(0.0, min(1.0, v))
        base = self.mood_base()
        rate = float((self.simcfg.get("mood") or {}).get("return_per_h", 0.08))
        if act.get("id") == "sleep":
            rate *= 3  # за ночь эмоции улягутся
        k = 1 - math.exp(-rate * hours)
        st["mood"]["v"] += (float(base.get("valence", 0)) - st["mood"]["v"]) * k
        st["mood"]["a"] += (float(base.get("arousal", 0.5)) - st["mood"]["a"]) * k

    def shift_mood(self, st, mood):
        if not mood:
            return
        st["mood"]["v"] = max(-1.0, min(1.0, st["mood"]["v"] + float(mood.get("valence", 0))))
        st["mood"]["a"] = max(0.0, min(1.0, st["mood"]["a"] + float(mood.get("arousal", 0))))

    def check_body(self, iid, st):
        """Заряд упал до критического: снаружи — разворачивается домой, дома — бросает дело."""
        act = st["act"]
        crit = float(self.body.get("critical", 15))
        if not act or st["charge"] >= crit or act["id"] in ("sleep", "recharge") or act.get("returning"):
            return []
        act["returning"] = True
        place = self.place_at(st, st["t"])
        if place in OUTDOOR:
            back = self.walk_home(place) * 60
            act["end"] = st["t"] + back
            act["route"] = [[place, st["t"], st["t"] + back * 0.5], ["fields", st["t"] + back * 0.5, st["t"] + back]]
            act["ev"] = []
            row = self.fire(iid, st, "low_charge_return", st["t"], {})
            return [row] if row else []
        act["end"] = st["t"]
        return []

    # ================= выбор занятия =================
    def start_next(self, iid, st, t):
        self._iid = iid
        h = self.hour(t)
        chat_on = st.get("chat_until", 0) > t
        sleep = self.acts.get("sleep", {})
        s_from, s_to = (sleep.get("when") or {}).get("hours", [1, 9])
        shift = float((self.world["day"].get("fixed") or [{}])[0].get("may_shift_h", 1))
        if in_hours(h, [s_from, s_to - 0.25]):  # проснулась в 8:50 — это уже утро, а не «доспать»
            late = in_hours(h, [s_from, s_from + shift])
            if not (chat_on and late):
                wake = self.local(t).replace(hour=int(s_to), minute=0, second=0, microsecond=0)
                if wake.timestamp() <= t:
                    wake += timedelta(days=1)
                # уже встала под утро (разговор, партия) — за час до подъёма обратно не ложится
                up_early = st.get("prev") not in (None, "sleep") and wake.timestamp() - t < 75 * 60
                if not up_early:
                    return self.begin(iid, st, "sleep", t, wake.timestamp() + self.rng.uniform(-10, 15) * 60, place="room01")
        crit = float(self.body.get("critical", 15))
        if st["charge"] < crit:  # почти села — на зарядку в любое время
            return self.begin(iid, st, "recharge", t, t + self.rng.uniform(30, 45) * 60, place="room01")
        if chat_on:  # переписывается — занятие «переписка» до конца живого разговора
            return self.begin(iid, st, "chat", t, st["chat_until"], place=self.place_at(st, t) if st["place"] not in OUTDOOR else "room01")
        duty = self.duty(st, t)
        if duty:
            return self.begin(iid, st, duty[0], t, t + duty[1] * 60)
        cands = self.candidates(st, t, iid=iid)
        if not cands:
            return self.begin(iid, st, "idle", t, t + self.rng.uniform(10, 25) * 60, place="room01")
        ids, ws = zip(*cands)
        aid = self.rng.choices(ids, ws)[0]
        a = self.acts[aid]
        dmin, dmax = a.get("duration", [30, 60])
        if aid == "series":
            eps = self.rng.choice([1, 1, 2, 2, 3])
            dur = eps * self.rng.uniform(23, 27)
        else:
            eps = None
            dur = self.rng.uniform(dmin, dmax)
        end = t + dur * 60
        end = min(end, self.cap(st, t, aid))
        if end - t < 10 * 60:
            end = t + 10 * 60
        return self.begin(iid, st, aid, t, end, extra={"episodes": eps} if eps else None)

    def cap(self, st, t, aid):
        """Не начинать дело, которое съест сон, уборку или выйдет за светлое время."""
        caps = []
        d = self.local(t)
        sleep_at = d.replace(hour=1, minute=0, second=0, microsecond=0)
        if sleep_at.timestamp() <= t:
            sleep_at += timedelta(days=1)
        caps.append(sleep_at.timestamp() + (40 * 60 if aid in ("film", "game", "stars") else 0))
        if self.clean_due(st, t):
            c = d.replace(hour=21, minute=0, second=0, microsecond=0).timestamp()
            if c > t + 15 * 60:
                caps.append(c)
        a = self.acts.get(aid, {})
        if (a.get("when") or {}).get("daylight"):
            _, sset, _ = self.sun_times(t)
            if sset and sset > t:
                caps.append(sset)
        return min(caps)

    def clean_due(self, st, t):
        du = st["duties"]
        return (self.day_type(t) == "studio_on" and du.get("clean_toggle", True)
                and du.get("clean_day") != self.day_key(t))

    def duty(self, st, t):
        """Обязанность, если пора: (занятие, минут)."""
        h = self.hour(t)
        du = st["duties"]
        w = self.weather.at(t)
        acts = self.acts
        if self.clean_due(st, t) and 21 <= h < 23 and not self.studio_busy(t):
            du["clean_day"] = self.day_key(t)
            du["clean_toggle"] = False
            return "clean", self.rng.uniform(*acts["clean"].get("duration", [50, 70]))
        if self.day_type(t) == "studio_off" and 11 <= h < 16:
            dow = DAYS[self.local(t).weekday()]
            gap = (t - du.get("big_last", 0)) / 86400
            if (dow == "sun" and gap > 4) or (dow == "wed" and gap > 9):
                du["big_last"] = t
                return "clean_big", self.rng.uniform(*acts["clean_big"].get("duration", [120, 180]))
        tr = acts.get("traps", {})
        if t >= du.get("traps_next", 0) and in_hours(h, (tr.get("when") or {}).get("hours", [10.5, 16])):
            need = float((tr.get("when") or {}).get("charge_min", 55))
            _, sset, _ = self.sun_times(t)
            light_left = (sset - t) / 60 if sset else 0
            dmin = (tr.get("duration") or [120, 200])[0]
            if self.heavy_rain(w) or not self.daylight(t) or light_left < dmin * 0.8:
                return None
            if st["charge"] < need:
                if st["charge"] < 90 and self.acts.get("recharge") and in_hours(h, self.acts["recharge"]["when"]["hours"]):
                    return "recharge", self.rng.uniform(25, 45)
                return None
            days = self.rng.uniform(2, 3)
            if self.day_type(t + days * 86400) == "studio_on" and self.day_type(t + (days + 1) * 86400) == "studio_off":
                days += 1  # следующий поход — в выходной студии, когда 03 дома
            du["traps_next"] = t + days * 86400
            dur = min(self.rng.uniform(*tr.get("duration", [120, 200])), max(light_left - 5, dmin))
            return "traps", dur
        return None

    def candidates(self, st, t, iid=None):
        h = self.hour(t)
        dtype = self.day_type(t)
        block = next((b for b in (self.world["day"].get("blocks") or {}).get(dtype, []) if in_hours(h, b["hours"])), {})
        w = self.weather.at(t)
        mood = self.mood_label(st["mood"])
        p03 = self.p03_home(t)
        b = self.body
        bias = self._cognition_bias(iid)
        goal_bias = bias.get("goal_bias") if isinstance(bias.get("goal_bias"), dict) else {}
        lo_mult, hi_mult = GOAL_BIAS_BOUNDS
        out = []
        sky = None
        for aid, a in self.acts.items():
            if a.get("trigger") in ("external", "duty"):
                continue
            wh = a.get("when") or {}
            if "hours" in wh and not in_hours(h, wh["hours"]):
                continue
            if wh.get("days") and wh["days"] != dtype:
                continue
            if wh.get("daylight") and not self.daylight(t):
                continue
            if wh.get("dark") and not self.dark(t):
                continue
            if "clouds_max" in wh and w["clouds"] > wh["clouds_max"]:
                continue
            if wh.get("no_precip") and w["precip"] > 0.1:
                continue
            if wh.get("not_heavy_rain") and self.heavy_rain(w):
                continue
            if st["charge"] < float(wh.get("charge_min", 0)):
                continue
            last = st["last"].get(aid)
            if last and (t - last) / 3600 < float(a.get("cooldown_h", 0)):
                continue
            if block.get("stay") and a.get("route"):
                continue
            if a.get("needs_project") and not self.project_for(st, a["needs_project"], t, iid=iid):
                continue
            wgt = float(a.get("weight", 0.5)) * float((block.get("boost") or {}).get(aid, 1))
            if p03 and a.get("p03_home"):
                wgt *= float(a["p03_home"])
            wgt *= float((a.get("mood_weight") or {}).get(mood, 1))
            if aid == "recharge":
                want, low = float(b.get("recharge_want", 50)), float(b.get("low", 30))
                if st["charge"] >= want:
                    continue
                wgt = 6.0 if st["charge"] < low else 1.5 + (want - st["charge"]) / 10
            if aid == "stars":
                sky = sky or self.sky_state(t)
                sw = a.get("sky_weight") or {}
                if sky["moon"] == "полнолуние":
                    wgt *= sw.get("full_moon", 0.5)
                elif sky["moon"] == "новолуние":
                    wgt *= sw.get("new_moon", 1.2)
                if sky["shower"]:
                    wgt *= sw.get("meteor_shower", 3)
            # потребности: чем сильнее, тем привлекательнее то, что её закрывает
            for k, use in (a.get("needs") or {}).items():
                if use > 0:
                    wgt *= 1 + 1.5 * st["needs"].get(k, 0) * min(use / 0.3, 1.5)
            if st.get("prev") == aid:
                wgt *= 0.3
            # однообразие надоедает: каждый раз сегодня — вдвое меньше желания
            today = self.day_key(t)
            n_today = sum(1 for x in st.get("timeline", []) if x[2] == aid and self.day_key(x[0]) == today)
            wgt *= 0.5 ** n_today
            # совещательное смещение от активных целей (строго после всех жёстких фильтров)
            entry = goal_bias.get(aid)
            if isinstance(entry, dict):
                try:
                    if float(entry.get("until", 0) or 0) > t:
                        mult = float(entry.get("mult", 1.0))
                        if math.isfinite(mult):
                            wgt *= max(lo_mult, min(hi_mult, mult))
                except (TypeError, ValueError):
                    pass
            if wgt > 0:
                out.append((aid, wgt))
        return out

    def begin(self, iid, st, aid, t, end, place=None, extra=None):
        self._iid = iid
        a = self.acts.get(aid, {"id": aid, "name": aid})
        p03 = self.p03_home(t)
        if not place:
            places = as_list(a.get("place")) or ["room01"]
            if "house" in places and p03:
                places = [p for p in places if p != "house"] or ["room01"]
            place = self.rng.choice(places) if len(places) > 1 and self.rng.random() < 0.4 else places[0]
            if place == "here":
                place = "room01"
        act = {"id": aid, "name": a.get("name", aid), "start": t, "end": end, "place": place, "ev": [], "paused": 0}
        if extra:
            act.update(extra)
        if a.get("route"):
            act["route"] = self.route_plan(a["route"], place, t, end)
        else:
            act["route"] = [[place, t, end]]
        need = a.get("needs_project")
        if need:
            pid = self.project_for(st, need, t, iid=iid)
            if pid:
                act["project"] = pid
                act["step_name"] = (self.project_step(pid, st["projects"][pid]["step"]) or {}).get("name", "")
        if aid in ("series", "film", "book", "game"):
            self.ensure_media(iid, st, aid)
        st["act"] = act
        st["last"][aid] = t
        self.plan_events(iid, st, act)
        return act

    def route_plan(self, route, main, t, end):
        legs = [self.path_min(route[i], route[i + 1]) * 60 for i in range(len(route) - 1)]
        travel = sum(legs)
        inner = route[1:-1]
        dwell_places = [p for p in inner if p != "fields"] or inner or [main]
        dwell = max(0, (end - t) - travel) / max(1, len(dwell_places))
        plan, cur = [], t
        for i, p in enumerate(route):
            stay = dwell if (p in dwell_places and 0 < i < len(route) - 1) else 0
            if stay:
                plan.append([p, cur, cur + stay])
                cur += stay
            if i < len(legs):
                nxt = route[i + 1]
                plan.append([nxt, cur, cur + legs[i]])
                cur += legs[i]
        if plan:
            plan[-1][2] = end
        return [x for x in plan if x[2] > x[1]]

    def place_at(self, st, t):
        act = st.get("act")
        if not act:
            return st.get("place", "room01")
        for p, s, e in act.get("route", []):
            if s <= t < e:
                return p
        return act.get("place") if act.get("place") not in OUTDOOR else "house"

    def doing_at(self, iid, t):
        """Что она делала и где была в момент t (по дню и текущему занятию): {"id", "text", "place"} или None."""
        st = self.get(iid)
        act = st.get("act")
        if act and act.get("start", 0) <= t < act.get("end", 0) + 1:
            return {"id": act["id"], "text": act.get("name") or act["id"], "place": self.place_at(st, t)}
        for x in reversed(st.get("timeline", [])):
            if x[0] <= t < x[1]:
                place = x[4] if len(x) > 4 else "room01"
                for p, s0, e0 in (x[5] if len(x) > 5 else []):
                    if s0 <= t < e0:
                        place = p
                        break
                return {"id": x[2], "text": x[3], "place": place}
        return None

    # ================= события =================
    def req_ok(self, req, t, st, place=None):
        if not req:
            return True
        w = self.weather.at(t)
        if "months" in req and self.local(t).month not in req["months"]:
            return False
        if "temp_below" in req and not w["temp"] < req["temp_below"]:
            return False
        if "wind_above" in req and not w["wind"] > req["wind_above"]:
            return False
        if req.get("snow_ground") and w["snow"] <= 0.01:
            return False
        if req.get("lake_ice") and not self.lake_ice(t, w):
            return False
        if req.get("daylight") and not self.daylight(t):
            return False
        if req.get("dark") and not self.dark(t):
            return False
        if "p03_home" in req and bool(req["p03_home"]) != self.p03_home(t):
            return False
        if "place" in req and (place or self.place_at(st, t)) != req["place"]:
            return False
        if "hours" in req and not in_hours(self.hour(t), req["hours"]):
            return False
        return True

    def plan_events(self, iid, st, act):
        """Заранее разыгрывает, что случится по ходу занятия, и когда."""
        a = self.acts.get(act["id"], {})
        dur_h = (act["end"] - act["start"]) / 3600
        sky = self.sky_state(act["start"]) if act["id"] == "stars" else None
        for eid in a.get("events", []) or []:
            ev = self.evts.get(eid)
            if not ev:
                continue
            if ev.get("per") == "trap":
                self.plan_traps(st, act, ev)
                continue
            chance = float(ev.get("chance", 0))
            if ev.get("per") == "hour":
                chance = 1 - (1 - chance) ** max(dur_h, 0.1)
            if self.day_type(act["start"]) == "studio_off":
                chance *= float(ev.get("studio_off_mult", 1))
            if sky and sky["shower"]:
                chance *= float((ev.get("sky_mult") or {}).get("meteor_shower", 1))
            if self.rng.random() >= min(chance, 1):
                continue
            req = ev.get("requires") or {}
            want_place = req.get("place")
            spans = [(s, e) for p, s, e in act["route"] if not want_place or p == want_place] or [(act["start"], act["end"])]
            s, e = self.rng.choice(spans)
            ts = self.rng.uniform(s + (e - s) * 0.1, s + (e - s) * 0.9)
            if self.req_ok(req, ts, st, place=self.place_at({"act": act}, ts)):
                act["ev"].append([ts, eid, {}])
        act["ev"].sort(key=lambda e: e[0])

    def installed_traps(self, st):
        out = []
        for tr in self.world["world"].get("traps", []):
            proj = tr.get("from_project")
            if proj and not (st["projects"].get(proj) or {}).get("done"):
                continue
            out.append(tr)
        return out

    def plan_traps(self, st, act, ev):
        for tr in self.installed_traps(st):
            spans = [(s, e) for p, s, e in act["route"] if p == tr["place"]]
            if not spans:
                continue
            s, e = spans[0] if tr["place"] != "forest" else self.rng.choice(spans)
            ts = self.rng.uniform(s, max(s + 1, e))
            opts = [o for o in ev.get("outcomes", []) if self.req_ok(o.get("requires"), ts, st)]
            if not opts:
                continue
            o = self.rng.choices(opts, [x["weight"] for x in opts])[0]
            act["ev"].append([ts, o["event"], {"trap": tr["name"], "spot": tr.get("spot")}])

    def fire(self, iid, st, eid, ts, data):
        ev = self.evts.get(eid)
        if not ev:
            return None
        slots = dict(data or {})
        sig = ev.get("significance", 1)
        if isinstance(sig, list):
            sig = self.rng.randint(sig[0], sig[1])
        pick = ev.get("pick")
        if pick == "fauna":
            animals = self.pick_fauna(ts, slots.get("spot"), k=self.rng.randint(*ev.get("count", [1, 1])))
            if not animals:
                return self.fire(iid, st, "trap_empty", ts, data)
            slots["animal"] = animals[0]["name"]
            slots["action"] = self.rng.choice(animals[0].get("actions") or ["мелькнул"])
            if len(animals) > 1:
                slots["action"] += "; ещё в кадре: " + " и ".join(a["name"] for a in animals[1:])
            sig = max(a.get("significance", 2) for a in animals)
        elif pick == "fauna_tracks":
            animals = [a for a in self.fauna(ts) if a.get("tracks")]
            if animals:
                slots["animal"] = self.rng.choices(animals, [a.get("weight", 1) for a in animals])[0]["name"]
        elif pick == "strangers":
            slots["stranger"] = self.pick_stranger(ts)
        elif pick == "sky_constellation":
            sk = self.world["sky"].get("constellations") or {}
            pool = (sk.get("always") or []) + (sk.get(season(self.local(ts).month, (self.world["world"].get("calendar") or {}).get("seasons"))) or [])
            slots["constellation"] = self.rng.choice(pool) if pool else "Кассиопею"
        if eid == "meteor" and self.sky_state(ts)["shower"]:
            sig = 3
        act = st.get("act") or {}
        if act.get("project"):
            p = st["projects"].get(act["project"], {})
            step = self.project_step(act["project"], p.get("step"))
            slots.setdefault("project_step", (step or {}).get("name", ""))
            slots.setdefault("project", self.project_def(act["project"]).get("name", ""))
            slots.setdefault("topic", (step or {}).get("name", ""))
        if act.get("id") in ("series", "film", "book", "game"):
            m = st["media"].get(act["id"]) or {}
            if m.get("title"):
                slots.setdefault("media", m["title"])
        if eid == "study_click":  # «наконец поняла» — один раз на тему, дальше она её уже знает
            clicked = st.setdefault("logs", {}).setdefault("clicked", [])
            topic = slots.get("topic") or act.get("step_name") or ""
            if topic in clicked:
                return None
            clicked.append(topic)
            del clicked[:-30]
        slots.setdefault("days", str(self.rng.randint(2, 3)))
        slots.setdefault("n", str(self.rng.choice([140, 300, 512, 800])))
        text = ev.get("text", eid)
        need = [s for s in SLOT_RE.findall(text) if s not in slots]
        self.shift_mood(st, ev.get("mood"))
        for k, v in (ev.get("needs") or {}).items():
            st["needs"][k] = max(0.0, min(1.0, st["needs"].get(k, 0) + v))
        if ev.get("charge"):
            st["charge"] = max(0.0, st["charge"] + float(ev["charge"]))
        effects = ev.get("effects") or []
        if "end_activity" in effects and act:
            place = self.place_at(st, ts)
            act["end"] = ts + (self.walk_home(place) * 60 if place in OUTDOOR else 60)
            act["ev"] = [e for e in act.get("ev", []) if e[0] <= ts]
        if act.get("project"):
            if "project_wait" in effects:
                st["projects"][act["project"]]["wait_until"] = ts + self.rng.uniform(3, 6) * 86400
                st["projects"][act["project"]]["wait_part"] = True
            if "project_fail" in effects:
                p = st["projects"][act["project"]]
                p["done_h"] = p.get("done_h", 0) * 0.5
        return self.record(iid, ts, eid, self.place_at(st, ts), text, slots, need, sig, ev)

    def record(self, iid, ts, kind, place, text, slots, need, sig, ev=None):
        ev = ev or {}
        data = {"slots": slots, "need": need, "tell": ev.get("tell", ""), "color": bool(ev.get("color")) or bool(need),
                "template": text}
        rendered = self.render(text, slots)
        rid = self.store.run("INSERT INTO events(instance_id, ts, kind, place, text, data, significance, source, told) "
                             "VALUES(?,?,?,?,?,?,?,?,0)", iid, ts, kind, place, rendered,
                             json.dumps(data, ensure_ascii=False), int(sig), "sim")
        row = {"id": rid, "instance_id": iid, "ts": ts, "kind": kind, "place": place, "text": rendered,
               "significance": int(sig), "data": data}
        log.info("жизнь #%s [%s] %s", iid, self.local(ts).strftime("%d.%m %H:%M"), rendered)
        if self.on_event:
            try:
                self.on_event(iid, row)
            except Exception:
                log.exception("on_event")
        for cb in list(self._event_listeners):
            if cb is self.on_event:
                continue
            try:
                cb(iid, row)
            except Exception:
                log.exception("event_listener")
        return row

    @staticmethod
    def render(text, slots):
        return SLOT_RE.sub(lambda m: str(slots.get(m.group(1)) or FALLBACK.get(m.group(1), "…")), text)

    def fauna(self, ts):
        f = self.world["fauna"]
        month = self.local(ts).month
        out = []
        for a in f.get("fauna", []):
            months = a.get("months")
            if isinstance(months, str):
                months = f.get(months) or []
            if month in (months or []):
                out.append(a)
        return out

    def pick_fauna(self, ts, spot, k=1):
        pool = [a for a in self.fauna(ts) if not spot or spot in (a.get("spots") or [])]
        out = []
        for _ in range(k):
            pool2 = [a for a in pool if a not in out]
            if not pool2:
                break
            out.append(self.rng.choices(pool2, [float(a.get("weight", 1)) for a in pool2])[0])
        return out

    def pick_stranger(self, ts):
        month = self.local(ts).month
        for n in self.world["npcs"].get("npcs", []):
            if n.get("id") == "strangers":
                opts = [k for k, v in (n.get("seasons") or {}).items() if v == "all" or month in (v or [])]
                if opts:
                    kind = self.rng.choice(opts)
                    return {"грибники": "грибника", "лыжники": "лыжника", "собачники": "собачника"}.get(kind, kind)
        return "собачника"

    def sky_state(self, ts):
        dt = self.local(ts)
        ph = moon_phase(ts)
        shower = meteor_shower(dt, self.world["sky"].get("meteor_showers"))
        return {"moon": moon_label(ph), "phase": ph, "shower": shower["name"] if shower else ""}

    # ================= раз в час и раз в день =================
    def hourly(self, iid, st, t):
        out = []
        h = self.hour(t)
        day = self.day_key(t)
        marks = st.setdefault("marks", {})
        if marks.get("day") != day:  # новые сутки: итоги вчерашних обязанностей
            if marks.get("day") and marks.get("clean_due") and st["duties"].get("clean_day") != marks["day"]:
                miss = next((d for d in self.world["day"].get("duties", []) if d.get("activity") == "clean"), {})
                self.shift_mood(st, (miss.get("missed") or {}).get("mood"))
                act0 = st.get("act") or {}
                when = act0["end"] + self.rng.uniform(3, 15) * 60 if act0.get("id") == "sleep" else t  # спит — заметит, когда проснётся
                out.append(self.record(iid, when, "clean_missed", "room01", "не успела убрать студию — неспокойно",
                                       {}, [], 2, {"tell": "low"}))
            marks.clear()
            marks["day"] = day
            # уборка — через рабочий день студии: после дня с уборкой следующий рабочий день — без неё
            last_clean = st["duties"].get("clean_day")
            if self.day_type(t) == "studio_on":
                prev_work = self.prev_work_day(t)
                st["duties"]["clean_toggle"] = last_clean != prev_work
            marks["clean_due"] = self.clean_due(st, t)
        dtype = self.day_type(t)
        act = st.get("act") or {}
        # утро рабочего дня: ждёт, пока 03 уйдёт
        if dtype == "studio_on" and in_hours(h, [9, 10.5]) and not marks.get("p03_wait") and act.get("id") != "sleep":
            marks["p03_wait"] = True
            if self.rng.random() < 0.4:
                r = self.fire(iid, st, "p03_wait_door", self.back(st, t, 5, 50), {})
                out += [r] if r else []
        # записка от Миши (раз в день, рабочий день)
        if dtype == "studio_on" and in_hours(h, [12, 20]) and not marks.get("misha_note"):
            marks["misha_note"] = True
            if self.rng.random() < 0.08:
                r = self.fire(iid, st, "misha_note", self.back(st, t, 5, 55), {})
                out += [r] if r else []
        # столкнулась с 03 в доме
        if self.place_at(st, t) == "house" and self.p03_home(t) and self.rng.random() < 0.04:
            r = self.fire(iid, st, "p03_bump", self.back(st, t, 1, 30), {})
            out += [r] if r else []
        # посылки: Миша приносит в рабочие часы студии
        if self.misha_here(t):
            for pid, p in st["projects"].items():
                if not p.get("done") and p.get("wait_until") and t >= p["wait_until"]:
                    ts = self.back(st, t, 5, 55)
                    out += self.parcel(iid, st, pid, ts if self.misha_here(ts) else t)
        return [r for r in out if r]

    def back(self, st, t, a, b):
        """Момент «недавно» для события, замеченного на границе часа: не раньше начала текущего занятия
        (иначе событие попадёт в сон или в прошлое занятие)."""
        start = (st.get("act") or {}).get("start", t)
        return max(t - self.rng.uniform(a, b) * 60, min(t, start + 60))

    def prev_work_day(self, t):
        for k in range(1, 8):
            tt = t - k * 86400
            if self.day_type(tt) == "studio_on":
                return self.day_key(tt)
        return ""

    # ================= конец занятия =================
    def finish(self, iid, st, t, silent=False):
        act = st.get("act")
        if not act:
            return []
        out = []
        a = self.acts.get(act["id"], {})
        self.shift_mood(st, a.get("mood"))
        worked_h = max(0.0, (min(t, act["end"]) - act["start"] - act.get("paused", 0)) / 3600)
        if act.get("project") and not silent:
            out += self.project_progress(iid, st, act["project"], worked_h, t)
        if act["id"] == "series" and not silent:
            out += self.media_progress(iid, st, "series", act.get("episodes") or 1, t)
        elif act["id"] in ("book", "game") and not silent:
            out += self.media_progress(iid, st, act["id"], 1, t)
        elif act["id"] == "film" and not silent:
            m = st["media"].get("film") or {}
            act["media_title"] = m.get("title")
            st["media"]["film"] = {"title": None, "pending": True}  # следующий фильм — новый
            st["media"]["film_last"] = m.get("title")
        if act["id"] == "traps" and not silent:
            out += self.traps_done(iid, st, t)
        if act["id"] == "stars":
            st["logs"]["stars"] = st["logs"].get("stars", 0) + 1
        tl = st.setdefault("timeline", [])
        route = [r for r in act.get("route", []) if r[0] != act["place"] or len(act.get("route", [])) > 1]
        tl.append([act["start"], min(t, act["end"]) if not silent else act["end"], act["id"],
                   self.past(st, act, a), act["place"], [[p, round(s), round(e)] for p, s, e in route]])
        st["timeline"] = [x for x in tl if x[1] > t - TIMELINE_KEEP]
        st["prev"] = act["id"]
        st["act"] = None
        if not silent and self._activity_listeners:
            for cb in list(self._activity_listeners):
                try:
                    cb(iid, act, st)
                except Exception:
                    log.exception("activity_listener")
        return [r for r in out if r]

    def past(self, st, act, a):
        """Как занятие звучит в рассказе о дне: «паяла: собрать плату», «посмотрела 2 серии: …»."""
        tpl = a.get("log") or act.get("name", act["id"])
        slots = {"project_step": act.get("step_name"), "result": act.get("result")}
        m = st["media"].get(act["id"]) or {}
        title = act.get("media_title") or (m.get("title") if isinstance(m, dict) else None)
        if act["id"] == "series":
            n = act.get("episodes") or 1
            head = f"посмотрела {n} {plural(n, 'серию', 'серии', 'серий')}"
            return f"{head}: {title}" if title else head
        if title:
            slots["media"] = title
        full = SLOT_RE.sub(lambda mm: str(slots.get(mm.group(1)) or mm.group(0)), tpl)
        if "{" in full:  # не всё известно — без подробностей
            full = tpl.split(":")[0].strip()
        return full

    def traps_done(self, iid, st, t):
        out = []
        p = st["projects"].get("trap4")
        if p and not p.get("done") and p.get("step") == "install":
            # ставила у озера — значит, там и тогда, а не когда вернулась домой
            seg = [r for r in (st.get("act") or {}).get("route", []) if r[0] == "lake" and r[2] <= t + 1]
            ts = seg[-1][2] - self.rng.uniform(2, 8) * 60 if seg else t
            out += self.project_next(iid, st, "trap4", max(ts, seg[-1][1] if seg else ts))
        return out

    # ================= проекты =================
    def project_def(self, pid):
        for p in (self.world["projects"] or {}).get("projects", []):
            if p["id"] == pid:
                return p
        return {}

    def project_steps(self, pid):
        d = self.project_def(pid)
        if d.get("chapters"):
            return [dict(c, activity=d.get("activity")) for c in d["chapters"]]
        return d.get("steps", [])

    def project_step(self, pid, sid):
        return next((s for s in self.project_steps(pid) if s["id"] == sid), None)

    def project_start(self, st, pid, t, at_step=None):
        steps = self.project_steps(pid)
        if not steps:
            return
        sid = at_step or steps[0]["id"]
        step = self.project_step(pid, sid) or steps[0]
        st["projects"][pid] = {"step": step["id"], "done_h": 0.0, "need_h": self.need_h(step), "fails": 0, "started": t}
        if step.get("wait_days"):
            st["projects"][pid]["wait_until"] = t + self.rng.uniform(*step["wait_days"]) * 86400

    def need_h(self, step):
        h = step.get("hours")
        return self.rng.uniform(*h) if isinstance(h, list) else float(h or 0)

    def project_for(self, st, activity, t, iid=None):
        """Проект, шаг которого делается в этом занятии сейчас (не ждёт посылку)."""
        self.maybe_new_projects(st, t)
        bias = self._cognition_bias(iid)
        preferred = str(bias.get("goal_project") or "").strip()
        best = None
        for pid, p in st["projects"].items():
            if p.get("done") or (p.get("wait_until") and t < p["wait_until"]) or p.get("wait_until"):
                continue
            step = self.project_step(pid, p["step"])
            if not step or step.get("activity") != activity:
                continue
            req = step.get("requires") or {}
            if "p03_home" in req and bool(req["p03_home"]) != self.p03_home(t):
                continue
            if preferred and pid == preferred:
                return pid
            if best is None or p.get("last", 0) < st["projects"][best].get("last", 0):
                best = pid
        return best

    def maybe_new_projects(self, st, t):
        for d in (self.world["projects"] or {}).get("projects", []):
            pid = d["id"]
            if pid in st["projects"]:
                continue
            start = d.get("start")
            if start == "pool":
                busy = any(not p.get("done") and (self.project_step(k, p["step"]) or {}).get("activity") == "solder"
                           for k, p in st["projects"].items())
                if not busy and self.rng.random() < 0.3:
                    self.project_start(st, pid, t)
            elif isinstance(start, dict):
                after = start.get("after") or []
                if all((st["projects"].get(x) or {}).get("done") for x in after):
                    if start.get("requires_log") and not st["logs"].get(start["requires_log"]):
                        continue
                    self.project_start(st, pid, t)

    def project_progress(self, iid, st, pid, hours, t):
        p = st["projects"].get(pid)
        if not p or p.get("done"):
            return []
        p["done_h"] = p.get("done_h", 0) + hours
        p["last"] = t
        if p["done_h"] < p.get("need_h", 0):
            return []
        step = self.project_step(pid, p["step"]) or {}
        if step.get("fail") and self.rng.random() < float(step["fail"]):
            p["fails"] = p.get("fails", 0) + 1
            p["done_h"] = p["need_h"] * 0.4
            if step.get("on_fail"):
                p["step"] = step["on_fail"]
                p["done_h"] = 0.0
                p["need_h"] = self.need_h(self.project_step(pid, step["on_fail"]) or {})
            r = self.fire(iid, st, "solder_stuck", t, {"project_step": step.get("name", ""),
                                                        "project": self.project_def(pid).get("name", "")})
            return [r] if r else []
        return self.project_next(iid, st, pid, t)

    def project_next(self, iid, st, pid, t):
        out = []
        p = st["projects"][pid]
        d = self.project_def(pid)
        steps = self.project_steps(pid)
        idx = next((i for i, s in enumerate(steps) if s["id"] == p["step"]), -1)
        cur = steps[idx] if idx >= 0 else {}
        if cur and not cur.get("wait_days") and not cur.get("instant"):
            if d.get("chapters"):
                out.append(self.record(iid, t, "chapter_done", "room01", f"дочитала главу «{cur['name']}» — {d.get('name', '')}",
                                       {}, [], 2))
            elif cur.get("activity") == "solder":
                out.append(self.fire(iid, st, "solder_ok", t, {"project_step": cur.get("name", ""), "project": d.get("name", "")}))
            elif cur.get("activity") == "traps":
                out.append(self.record(iid, t, "trap_installed", "lake", f"поставила свою ловушку у озера — {d.get('name', '')}",
                                       {}, [], 4))
        if idx + 1 >= len(steps):
            p["done"] = True
            p["done_ts"] = t
            sig = (d.get("done") or {}).get("significance", 3)
            r = self.fire(iid, st, "project_done", t, {"project": d.get("name", pid)})
            if r:
                self.store.run("UPDATE events SET significance=? WHERE id=?", int(sig), r["id"])
                r["significance"] = int(sig)
            out.append(r)
            self.maybe_new_projects(st, t)
            return [r for r in out if r]
        nxt = steps[idx + 1]
        p.update(step=nxt["id"], done_h=0.0, need_h=self.need_h(nxt), wait_until=None)
        p.pop("wait_part", None)
        if nxt.get("instant"):
            out.append(self.record(iid, t, "ordered", "room01", f"заказала детали — {d.get('name', '')}", {}, [], 2))
            out += self.project_next(iid, st, pid, t)
        elif nxt.get("wait_days"):
            p["wait_until"] = t + self.rng.uniform(*nxt["wait_days"]) * 86400
        return [r for r in out if r]

    def parcel(self, iid, st, pid, t):
        p = st["projects"][pid]
        d = self.project_def(pid)
        what = "недостающая деталь" if p.get("wait_part") else "детали"
        r = self.record(iid, t, "misha_parcel", "house", f"на крыльце посылка — {what} для «{d.get('name', pid)}»",
                        {}, [], 3, self.evts.get("misha_parcel"))
        self.shift_mood(st, (self.evts.get("misha_parcel") or {}).get("mood"))
        if p.get("wait_part"):
            p["wait_until"] = None
            p.pop("wait_part", None)
            return [r]
        return [r] + self.project_next(iid, st, pid, t)

    # ================= медиа =================
    def ensure_media(self, iid, st, kind):
        m = st["media"].get(kind)
        if not m or m.get("done"):
            st["media"][kind] = {"title": None, "pending": True, "ep": 0, "total": None, "sessions": 0}
            if self.on_media:
                try:
                    self.on_media(iid, kind)
                except Exception:
                    log.exception("on_media")

    def media_progress(self, iid, st, kind, n, t):
        m = st["media"].get(kind) or {}
        m["ep"] = m.get("ep", 0) + n
        m["sessions"] = m.get("sessions", 0) + 1
        total = m.get("total") or {"series": 12, "book": 14, "game": 8}.get(kind, 10)
        if m["ep"] >= total:
            m["done"] = True
            name = {"series": "сериал", "book": "книгу", "game": "игру"}[kind]
            title = m.get("title") or f"{name}"
            kid = {"series": "series_finale"}.get(kind)
            if kid:
                r = self.fire(iid, st, kid, t, {"media": title})
            else:
                r = self.record(iid, t, f"{kind}_done", "room01", f"{'дочитала' if kind == 'book' else 'прошла'} {title}",
                                {"media": title}, [], 3)
            return [r] if r else []
        return []

    # ================= переписка и доступность =================
    def external(self, iid, aid, minutes, extra=None):
        """Занятие извне (партия на Lichess): текущее дело откладывается, это — до release."""
        now = self.clock.time()
        self.step(iid, now)
        st = self.get(iid)
        act = st.get("act")
        if act and act["id"] == aid:
            return act
        if act:
            self.finish(iid, st, now)
        act = self.begin(iid, st, aid, now, now + minutes * 60, place="room01", extra=extra)
        st["place"] = "room01"
        self.save(iid, st)
        log.info("жизнь #%s: %s", iid, act["name"])
        return act

    def release(self, iid, aid, result=None):
        """Занятие извне закончилось — дальше её обычная жизнь."""
        now = self.clock.time()
        st = self.get(iid)
        act = st.get("act")
        if not act or act["id"] != aid:
            return
        act["end"] = min(act["end"], now)
        if result:
            act["result"] = result
        self.save(iid, st)
        self.step(iid, now + 1)

    def begin_chat(self, iid, now, minutes=None):
        """Живая переписка: занятие на паузе до конца разговора (+5–10 мин тишины)."""
        st = self.get(iid)
        mins = minutes if minutes is not None else self.rng.uniform(5, 10)
        st["chat_until"] = max(st.get("chat_until", 0), now + mins * 60)
        self.save(iid, st)

    # Когда она смотрит в телефон, разыгрывается заранее — один раз на занятие — и хранится в его состоянии
    # (act["checks"], act["draws"]). Поэтому пульт и настоящая доставка видят одно и то же время,
    # а «увидит через 9 мин» честно убывает, а не прыгает при каждом обновлении (до 8 ноября кубик бросался заново).
    WARM_MIN = 20          # минут после живой переписки она поглядывает в телефон чаще
    WARM_K = 0.4           # …во столько раз чаще

    def _draw(self, act, key, lo, hi):
        d = act.setdefault("draws", {})
        if key not in d:
            d[key] = self.rng.uniform(lo, hi)
            self._dirty = True
        return d[key]

    def _next_check(self, act, key, lo, hi, now, start):
        """Ближайший момент ≥ now, когда она заглянет в телефон: расписание от start с шагом lo…hi минут."""
        sch = act.setdefault("checks", {})
        times = sch.get(key) or [start]
        n0 = len(times)
        while times[-1] < now:
            times.append(times[-1] + max(self.rng.uniform(lo, hi), 0.25) * 60)
        nxt = next(t for t in times if t >= now)
        kept = [t for t in times if t >= now - 3600][-8:]
        if len(times) != n0 or kept != sch.get(key):
            sch[key] = kept
            self._dirty = True
        return nxt

    def availability(self, iid, now):
        """Когда она увидит новое сообщение: (момент, причина, режим).

        Если к этому моменту она по маршруту окажется там, где связи нет (из леса — к озеру),
        увидит, только когда снова поймает связь."""
        self._dirty = False
        st = self.get(iid)
        at, reason, mode = self._availability(iid, now, st)
        if mode not in ("asleep", "none", "chat", "free"):
            act = st.get("act") or {}
            route = act.get("route", [])
            for i, (p, s, e) in enumerate(route):
                if s - 5 * 60 <= at < e and self.signal(p) == "none":  # за 5 минут до глуши ответить уже не успеет
                    for p2, s2, e2 in route[i + 1:]:
                        if self.signal(p2) != "none":
                            at, reason, mode = s2 + self._draw(act, f"none:{s2:.0f}", 1, 4) * 60, REASONS["none"], "none"
                            break
                    else:
                        at, reason, mode = act.get("end", at), REASONS["none"], "none"
                    break
        if self._dirty and st.get("act"):
            self.save(iid, st)
        return at, reason, mode

    def _availability(self, iid, now, st=None):
        st = st if st is not None else self.get(iid)
        if st.get("chat_until", 0) > now:
            return now, "", "chat"
        act = st.get("act") or {}
        a = self.acts.get(act.get("id"), {})
        chat = a.get("chat") or {}
        mode = chat.get("mode", "free")
        place = self.place_at(st, now)
        if mode == "by_place":
            mode = SIGNAL_MODE.get(self.signal(place), "glance")
        sig = self.signal(place)
        if sig == "none" and mode != "asleep":
            mode = "none"
        elif sig == "weak" and mode not in ("asleep", "none"):
            mode = "weak"
        lo, hi = chat.get("check", [1, 3])
        end = act.get("end", now)
        start = act.get("start", now)
        if mode == "asleep":
            return end + self._draw(act, "asleep", 5, 25) * 60, REASONS["asleep"], mode
        if mode == "none":
            for p, s, e in act.get("route", []):
                if s > now and self.signal(p) != "none":
                    return s + self._draw(act, f"none:{s:.0f}", 1, 4) * 60, REASONS["none"], mode
            return end, REASONS["none"], mode
        # только что переписывались — поглядывает в телефон чаще (кроме «до конца серии/главы»)
        warm_from = st.get("chat_until", 0)
        warm = mode != "after" and warm_from and now < warm_from + self.WARM_MIN * 60
        key = f"{mode}{':w' if warm else ''}"
        if warm:
            lo, hi, start = max(lo * self.WARM_K, 0.5), max(hi * self.WARM_K, 1), max(start, warm_from)
        if mode == "weak":
            return self._next_check(act, key, 3, 25, now, start), REASONS["weak"], mode
        if mode == "after":
            if act["id"] == "series":
                ep_len = (end - act["start"]) / max(1, act.get("episodes") or 1)
                k = math.floor((now - act["start"]) / ep_len) + 1
                at = min(end, act["start"] + k * ep_len)
            else:
                at = min(end, self._next_check(act, key, lo, hi, now, start))
            return at + self._draw(act, f"after:{at:.0f}", 0, 2) * 60, REASONS.get(act["id"], "освободилась"), mode
        if mode == "hands":
            return min(end, self._next_check(act, key, lo, hi, now, start)), REASONS.get(act["id"], REASONS["hands"]), mode
        if mode == "glance":
            return min(end, self._next_check(act, key, lo, hi, now, start)), REASONS["glance"], mode
        return self._next_check(act, key, lo * 0.5, hi * 0.5, now, start), "", "free"

    def asleep(self, iid):
        return (self.get(iid).get("act") or {}).get("id") == "sleep"

    # ================= описание для промпта, пульта и статуса =================
    def snapshot(self, iid):
        st = self.get(iid)
        now = st["t"]
        act = st.get("act") or {}
        w = self.weather.at(now)
        rise, sset, dark = self.sun_times(now)
        place = self.place_at(st, now)
        mood = self.mood_label(st["mood"])
        projects = []
        for pid, p in st["projects"].items():
            if p.get("done"):
                continue
            d = self.project_def(pid)
            step = self.project_step(pid, p["step"]) or {}
            if p.get("wait_until"):
                state = "ждёт посылку" + (" с недостающей деталью" if p.get("wait_part") else "")
            else:
                pct = int(100 * p.get("done_h", 0) / p["need_h"]) if p.get("need_h") else 0
                state = f"{step.get('name', '')} ({min(pct, 99)}%)"
            projects.append({"id": pid, "name": d.get("name", pid), "state": state, "step": step.get("name", ""),
                             "fails": p.get("fails", 0)})
        media = {}
        for k in ("series", "book", "game"):
            m = st["media"].get(k)
            if m and not m.get("done"):
                media[k] = {"title": m.get("title"), "ep": m.get("ep", 0), "total": m.get("total")}
        today = self.day_key(now)
        timeline = [x for x in st.get("timeline", []) if self.day_key(x[0]) == today]
        return {
            "t": now, "place": place, "place_name": self.place(place).get("name", place), "signal": self.signal(place),
            "act": act.get("id"), "act_name": act.get("name", ""), "act_start": act.get("start"), "act_end": act.get("end"),
            "chatting": st.get("chat_until", 0) > now, "episodes": act.get("episodes"), "project": act.get("project"),
            "charge": round(st["charge"], 1), "mood": mood, "mood_v": round(st["mood"]["v"], 2),
            "mood_a": round(st["mood"]["a"], 2), "needs": {k: round(v, 2) for k, v in st["needs"].items()},
            "weather": Weather.describe(w), "weather_real": w["real"], "temp": w["temp"],
            "daylight": self.daylight(now), "dark": self.dark(now), "sunrise": rise, "sunset": sset, "dark_from": dark,
            "p03_home": self.p03_home(now), "misha": self.misha_here(now), "studio_day": self.day_type(now) == "studio_on",
            "projects": projects, "media": media, "timeline": timeline, "sky": self.sky_state(now),
            "traps_next": st["duties"].get("traps_next"),
        }

    def describe(self, iid):
        """Строки блока «Твоя жизнь сейчас» для промпта."""
        s = self.snapshot(iid)
        loc = self.local
        b = self.body
        lines = []
        light = "светло" if s["daylight"] else ("совсем темно" if s["dark"] else "сумерки")
        sun = ""
        if s["sunrise"] and s["sunset"]:
            sun = f" (восход {loc(s['sunrise']):%H:%M}, закат {loc(s['sunset']):%H:%M})"
        lines.append(f"за окном: {s['weather']}, {light}{sun}")
        place = s["place_name"]
        if s["act"] == "sleep":
            lines.append(f"ты спишь на ночной зарядке в {place if s['place'] != 'room01' else 'своей комнате'}")
        else:
            act = s["act_name"]
            extra = ""
            m = None
            if s["act"] in ("series", "book", "game", "film"):
                m = self.get(iid)["media"].get(s["act"]) or {}
                if m.get("title"):
                    extra = f": «{m['title']}»"
                    if s["act"] == "series" and m.get("total"):
                        extra += f", {m.get('ep', 0) + 1}-я серия из {m['total']}"
            if s["project"]:
                p = next((p for p in s["projects"] if p["id"] == s["project"]), None)
                if p:
                    extra = f": {p['name']} — {p['step']}"
            left = (s["act_end"] - s["t"]) / 60 if s["act_end"] else 0
            tail = f", ещё ~{left:.0f} мин" if 3 <= left <= 240 else ""
            if s["chatting"] and s["act"] != "chat":
                lines.append(f"ты отвлеклась от дела ({act}{extra}) на переписку; потом вернёшься к нему")
            elif s["act"] == "chat":
                lines.append(f"ты сейчас просто переписываешься, место: {place}")
            else:
                lines.append(f"сейчас ты {you_form(act)}{extra}{tail}; где: {place} (связь: {self.signal(s['place'])})")
        ch = s["charge"]
        note = ""
        if ch < float(b.get("critical", 15)):
            note = " — почти села, срочно на зарядку"
        elif ch < float(b.get("low", 30)):
            note = " — хочется на зарядку, отвечаешь короче"
        elif ch < float(b.get("recharge_want", 50)):
            note = " — скоро надо подзарядиться"
        lines.append(f"заряд: {ch:.0f}%{note}")
        lines.append(f"настроение: {s['mood']}")
        who = []
        who.append("03 в студии" if not s["p03_home"] else "03 дома — в коридор лишний раз не выходишь")
        who.append("Миша в студии" if s["misha"] else "Миши нет")
        lines.append("рядом: " + ", ".join(who))
        if s["projects"]:
            lines.append("твои дела: " + "; ".join(f"{p['name']} — {p['state']}" for p in s["projects"]))
        med = []
        for k, m in s["media"].items():
            if m.get("title"):
                w = {"series": "смотришь", "book": "читаешь", "game": "играешь в"}[k]
                med.append(f"{w} «{m['title']}»" + (f" ({m['ep']} из {m['total']} серий)" if k == "series" and m.get("total") else ""))
        if med:
            lines.append("сейчас: " + ", ".join(med))
        if s["timeline"]:
            lines.append("сегодня до этого: " + "; ".join(
                f"{loc(x[0]):%H:%M}–{loc(x[1]):%H:%M} {x[3]}" for x in s["timeline"][-7:]))
        if s["needs"].get("social", 0) > 0.75:
            lines.append("ты соскучилась по разговору")
        if s["needs"].get("rest", 0) > 0.8:
            lines.append("ты устала")
        if s["act"] == "stars" or (s["dark"] and s["sky"]["shower"]):
            sky = s["sky"]
            lines.append(f"небо: {sky['moon']}" + (f", сейчас звездопад {sky['shower']}" if sky["shower"] else ""))
        return lines

    def presence(self, iid):
        """(статус, текст) для Discord."""
        s = self.snapshot(iid)
        if s["act"] == "sleep":
            return "idle", "на ночной зарядке"
        if s["signal"] == "none":
            return "idle", f"{s['act_name']} · нет связи"
        if s["chatting"] or s["act"] == "chat":
            return "online", "переписывается"
        status = "dnd" if (self.acts.get(s["act"], {}).get("chat") or {}).get("mode") in ("after", "hands") else "online"
        return status, s["act_name"]
