"""Тик ядра: раз в полминуты двигает её жизнь и решает, что пора сделать.

- симуляция жизни каждой копии (sim.engine), погода раз в час;
- сообщения, которые она «увидела» (закончила серию, вышла к полю, проснулась) — ответ;
- обещания и «отвечу позже»; обещание не уйдёт, пока у неё нет связи или она спит;
- повтор после сбоя модели или платформы, перечитка зависших сообщений;
- статус в Discord по занятию; рефлексия после разговора; дневник, когда ложится спать.
"""
import asyncio
import logging

from . import prompts
from .clock import FakeClock

log = logging.getLogger("life")
TICK = 30
REREAD_AFTER = 3 * 60


class Life:
    def __init__(self, mind):
        self.mind = mind
        self.store, self.clock = mind.store, mind.clock
        self.prev_act = {}       # инстанс → занятие на прошлом тике
        self.presence = None
        self._desktop_busy = set()

    async def run(self):
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("ошибка в тике")
            await self.clock.sleep(TICK)

    async def tick(self):
        mind = self.mind
        sim = mind.sim
        now = self.clock.time()
        if sim:
            try:
                await sim.weather.refresh()
            except Exception:
                log.exception("погода")
            for inst in self.store.all("SELECT id FROM instances"):
                iid = inst["id"]
                sim.step(iid)
                act = (sim.get(iid).get("act") or {}).get("id")
                was = self.prev_act.get(iid)
                if act == "sleep" and was not in (None, "sleep") and mind.memory:
                    mind.spawn(self.diary(iid))
                self.prev_act[iid] = act
            await self.update_presence()
        desktop = getattr(mind, "desktop", None)
        if (
            desktop is not None
            and not isinstance(self.clock, FakeClock)
            and desktop.is_enabled()
            and desktop.auto_interval_sec() >= 30
        ):
            for inst in self.store.all("SELECT id FROM instances"):
                iid = inst["id"]
                if iid in self._desktop_busy or mind.asleep(iid):
                    continue
                active_chat = self._has_active_chat(iid)
                if active_chat:
                    continue
                self._desktop_busy.add(iid)
                try:
                    mind.spawn(self._run_desktop_tick(iid, active_chat, now))
                except Exception:
                    self._desktop_busy.discard(iid)
                    raise
        if getattr(mind, "cognition", None):
            try:
                mind.cognition.tick(now)
            except Exception:
                log.exception("когниция")
        if getattr(mind, "initiative", None):
            try:
                await mind.initiative.tick(now)
            except Exception:
                log.exception("инициатива")
        # обещания и «отвечу позже»
        for t in self.store.all("SELECT * FROM tasks WHERE status='open' AND due<=? ORDER BY due", now):
            iid = t["instance_id"]
            if t["kind"] == "promise":
                if sim and not mind.fast:
                    at, reason, mode = sim.availability(iid, now)
                    if mode in ("asleep", "none") or (mode == "weak" and at - now > 120):
                        self.store.run("UPDATE tasks SET due=? WHERE id=?", at, t["id"])
                        log.info("обещание «%s» — позже: %s", t["text"], reason)
                        continue
                self.store.run("UPDATE tasks SET status='done' WHERE id=?", t["id"])
                log.info("выполняет обещание: %s", t["text"])
                mind.spawn(mind.speak(t["conv_id"], prompts.PROMISE_DUE.format(text=t["text"])))
            elif t["kind"] == "later":
                self.store.run("UPDATE tasks SET status='done' WHERE id=?", t["id"])
                mind.patch_conv(t["conv_id"], later_until=0)
                mind.spawn(self._reply(t["conv_id"], nudged=True,
                                       situation=prompts.LATER_DONE.format(why=t["text"] or "была занята")))
            else:
                self.store.run("UPDATE tasks SET status='done' WHERE id=?", t["id"])
        for c in self.store.all("SELECT id, kind FROM convs"):
            cid = c["id"]
            st = mind.conv_state(cid)
            busy = cid in mind.waiters or mind.lock(cid).locked()
            unanswered = mind.last_user_id(cid) > st.get("answered_id", 0)
            if st.get("check_at"):
                if st["check_at"] <= now and not busy:
                    if unanswered:
                        mind.spawn(self._reply(cid))
                    else:
                        mind.patch_conv(cid, check_at=None, check_reason=None, check_mode=None)
                continue
            if st.get("retry_at") and st["retry_at"] <= now:
                mind.patch_conv(cid, retry_at=None)
                mind.spawn(self._reply(cid))
                continue
            if (unanswered and not busy and st.get("later_until", 0) <= now and not st.get("retry_at")
                    and now - st.get("last_user_ts", now) > REREAD_AFTER):
                if c["kind"] == "dm":
                    if mind.schedule_read(cid):
                        log.info("сообщение в разговоре %s висит без ответа — перечитывает", cid)
                        mind.spawn(self._reply(cid))
                else:
                    mind.patch_conv(cid, answered_id=mind.last_user_id(cid))
        if mind.memory:
            for cid in mind.memory.due_sessions():
                mind.memory.maybe_reflect(cid, session_over=True)

    async def _reply(self, cid, **kw):
        async with self.mind.lock(cid):
            await self.mind.reply(cid, **kw)

    def _has_active_chat(self, iid):
        mind = self.mind
        for c in self.store.all("SELECT id FROM convs WHERE instance_id=?", iid):
            cid = c["id"]
            w = mind.waiters.get(cid)
            if w is not None and not (callable(getattr(w, "done", None)) and w.done()):
                return True
            if mind.lock(cid).locked():
                return True
            if mind.active(cid):
                return True
        return False

    async def _run_desktop_tick(self, iid, active_chat, now):
        try:
            desktop = getattr(self.mind, "desktop", None)
            if desktop is not None:
                await desktop.auto_tick(iid, asleep=False, active_chat=active_chat, now=now)
        except Exception:
            log.exception("desktop auto_tick")
        finally:
            self._desktop_busy.discard(iid)

    async def update_presence(self):
        mind = self.mind
        iid = mind.owner_instance()
        if not iid or not mind.sim:
            return
        status, text = ("online", "") if mind.fast else mind.sim.presence(iid)
        if (status, text) == self.presence:
            return
        self.presence = (status, text)
        for p in mind.platforms.values():
            try:
                await p.set_presence(status, text)
            except Exception as e:
                log.warning("статус на %s не поменялся: %s", p.name, e)

    async def diary(self, iid):
        st = self.store.get_state("instances", iid)
        since = st.get("diary_ts") or self.clock.time() - 86400
        try:
            if await self.mind.memory.write_diary(iid, since):
                self.store.patch_state("instances", iid, diary_ts=self.clock.time())
        except Exception:
            log.exception("дневник не записался")
        if getattr(self.mind, "cognition", None) and hasattr(self.mind.memory, "consolidate"):
            try:
                await self.mind.memory.consolidate(iid, since)
            except Exception:
                log.exception("консолидация памяти не удалась")
        await asyncio.sleep(0)
