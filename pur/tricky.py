"""Мост к Tricky Towers (плагин PurBridge на http://127.0.0.1:7777).

Опрашивает /state и /events?since=N:
- даёт ядру живой контекст текущей партии (режим, высоты башен, заклинания, силу бота, ульту/бочки/пушки);
- позволяет модели управлять ботом и механиками прямо из ответа (действие tricky);
- показывает ответы Пур поверх экрана игры через /say (Toast);
- по окончании матча пишет результат в журнал жизни, обновляет счёт, прибавляет bond и даёт реплику.
"""
import asyncio
import logging

import httpx

from . import config, prompts

log = logging.getLogger("tricky")

MODES_RU = {
    "RaceGameMode": "гонка",
    "SurvivalGameMode": "выживание",
    "PuzzleGameMode": "головоломка",
    "EndlessPuzzleGameMode": "бесконечная головоломка",
}

EVENT_RU = {
    "barrel_boom": "взрыв бочки",
    "ult": "ульта наклона",
    "topple": "обвал на соседа",
    "cannon": "выстрел пушки",
    "kaz": "перехват КАЗ",
    "pur_spell": "особое заклинание",
}


class TrickyTowers:
    def __init__(self, mind, base_url=None):
        self.mind = mind
        self.store, self.clock = mind.store, mind.clock
        self.url = (base_url or config.TRICKY_URL).rstrip("/")
        self.client = httpx.AsyncClient(timeout=2.5)
        self.online = False
        self.version = ""
        self.state = {}
        self.in_match = False
        self.last_seq = 0
        self.match_events = []
        self.match_logged = False
        self.match_max_lead = 0.0
        self.match_min_lead = 0.0
        self.match_peak_pur_h = 0.0
        self.last_after_ts = 0.0
        self._task = None
        self._stop = asyncio.Event()

    async def start(self):
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._poll_loop(), name="tricky")

    async def stop(self):
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self.client.aclose()

    async def _get(self, path, params=None):
        r = await self.client.get(self.url + path, params=params)
        r.raise_for_status()
        return r.json()

    async def _poll_loop(self):
        while not self._stop.is_set():
            try:
                await self.poll_once()
                wait = 1.5
            except asyncio.CancelledError:
                raise
            except Exception:
                if self.online:
                    log.info("Tricky Towers: игра закрыта или PurBridge недоступен")
                self.online = False
                self.in_match = False
                self.state = {}
                wait = 8.0
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass

    async def poll_once(self):
        if not self.online:
            info = await self._get("/info")
            self.version = str(info.get("version") or "")
            ev = await self._get("/events", {"since": 999999999})
            self.last_seq = int(ev.get("last") or 0)
            self.online = True
            log.info("Tricky Towers на связи (PurBridge %s, %s)", self.version or "?", self.url)

        st = await self._get("/state")
        if isinstance(st, dict) and not st.get("error"):
            self.state = st
        ev_data = await self._get("/events", {"since": self.last_seq})
        self.last_seq = int(ev_data.get("last") or self.last_seq)
        events = ev_data.get("events") or []
        await self._process(events)

    def _players(self):
        st = self.state or {}
        games = st.get("games") or []
        slot = (st.get("device") or {}).get("slot")
        pur_g = None
        opp_g = None
        for g in games:
            is_pur = bool(slot and (g.get("id") == slot or g.get("controllerId") == slot))
            if is_pur and pur_g is None:
                pur_g = g
            elif opp_g is None:
                opp_g = g
        return pur_g, opp_g

    @staticmethod
    def _height(g) -> float:
        if not g:
            return 0.0
        h = g.get("height")
        if h is None:
            h = (g.get("data") or {}).get("towerHeight")
        try:
            return float(h or 0.0)
        except (TypeError, ValueError):
            return 0.0

    def _reset_match_tracking(self):
        self.match_events = []
        self.match_max_lead = 0.0
        self.match_min_lead = 0.0
        self.match_peak_pur_h = 0.0

    async def _process(self, events):
        games = (self.state or {}).get("games") or []
        if not games:
            self.in_match = False
            self.match_logged = False
            self._reset_match_tracking()
            return

        if not self.in_match:
            self.in_match = True
            self.match_logged = False
            self._reset_match_tracking()

        won_from_ev = None
        for e in events:
            et = e.get("type")
            det = str(e.get("detail") or "")
            if et == "victory_show" and det in ("won", "lost"):
                won_from_ev = (det == "won")
            elif et in EVENT_RU:
                lbl = EVENT_RU[et] + (f" ({det})" if det else "")
                if lbl not in self.match_events:
                    self.match_events.append(lbl)
            elif et == "mode":
                self.match_logged = False
                self._reset_match_tracking()

        pur_g, opp_g = self._players()
        if pur_g is not None:
            pur_h = self._height(pur_g)
            if pur_h > self.match_peak_pur_h:
                self.match_peak_pur_h = pur_h
            if opp_g is not None:
                lead = pur_h - self._height(opp_g)
                if lead > self.match_max_lead:
                    self.match_max_lead = lead
                if lead < self.match_min_lead:
                    self.match_min_lead = lead

        all_done = all(g.get("finished") for g in games)
        total_bricks = sum(int((g.get("data") or {}).get("bricksPlaced") or 0) for g in games)
        if not self.match_logged and (won_from_ev is not None or (all_done and total_bricks >= 6)):
            self.match_logged = True
            await self._on_match_end(won_from_ev)

    async def _on_match_end(self, won_flag):
        pur_g, opp_g = self._players()
        if not pur_g:
            return
        pur_h = self._height(pur_g)
        opp_h = self._height(opp_g)
        if won_flag is None and opp_g is not None:
            won_flag = pur_h >= opp_h
        mode_raw = ((self.state or {}).get("mode") or {}).get("type") or ""
        mode_ru = MODES_RU.get(mode_raw, mode_raw or "партия")

        if opp_g is not None:
            outcome = "выиграла Пур" if won_flag else "выиграл соперник"
            summary = f"сыграли в Tricky Towers ({mode_ru}): {outcome}, {pur_h:.1f} м против {opp_h:.1f} м"
        else:
            summary = f"сыграла в Tricky Towers ({mode_ru}), высота башни {pur_h:.1f} м"

        iid = self.mind.owner_instance()
        owner_id = self.mind.ident.owner_id()
        lost_after_lead = bool(
            opp_g is not None
            and won_flag is False
            and (self.match_max_lead >= 3.0 or (self.match_max_lead >= 2.0 and (self.match_peak_pur_h - pur_h) >= 4.0))
        )
        won_from_behind = bool(
            opp_g is not None
            and won_flag is True
            and self.match_min_lead <= -3.0
        )

        if iid:
            self.store.run(
                "INSERT INTO events(instance_id, ts, kind, text, significance, source, told) VALUES(?,?,?,?,?,?,1)",
                iid, self.mind.now(), "tricky", summary, 2, "tricky"
            )
            st = self.store.get_state("instances", iid)
            sc = dict(st.get("tricky_score") or {"her": 0, "his": 0})
            modes = dict(st.get("tricky_modes") or {})
            mode_key = mode_raw or "unknown"
            ms = dict(modes.get(mode_key) or {"her": 0, "his": 0, "upsets_lost": 0, "upsets_won": 0})
            if opp_g is not None:
                if won_flag:
                    sc["her"] = sc.get("her", 0) + 1
                    ms["her"] = ms.get("her", 0) + 1
                else:
                    sc["his"] = sc.get("his", 0) + 1
                    ms["his"] = ms.get("his", 0) + 1
                if lost_after_lead:
                    ms["upsets_lost"] = ms.get("upsets_lost", 0) + 1
                if won_from_behind:
                    ms["upsets_won"] = ms.get("upsets_won", 0) + 1
                modes[mode_key] = ms
                self.store.patch_state("instances", iid, tricky_score=sc, tricky_modes=modes)
            if owner_id:
                self.mind.add_bond(iid, owner_id, 0.8, "tricky")
            if self.mind.sim and opp_g is not None:
                try:
                    sim_st = self.mind.sim.get(iid)
                    if lost_after_lead:
                        dv, da = -0.12, 0.08
                    elif won_from_behind:
                        dv, da = 0.14, 0.08
                    else:
                        dv, da = (0.08 if won_flag else -0.06), 0.03
                    sim_st["mood"]["v"] = max(-1.0, min(1.0, sim_st["mood"]["v"] + dv))
                    sim_st["mood"]["a"] = max(0.0, min(1.0, sim_st["mood"]["a"] + da))
                    self.mind.sim.save(iid, sim_st)
                except Exception:
                    log.exception("Tricky Towers: ошибка коррекции настроения sim")
            self._record_cognition(
                iid, owner_id, mode_ru, pur_h, opp_h, opp_g, won_flag, lost_after_lead, won_from_behind
            )
        log.info("Tricky Towers: %s", summary)

        now = self.mind.now()
        if owner_id and (self.mind.fast or now - self.last_after_ts >= 90):
            conv = self.store.one("SELECT id FROM convs WHERE instance_id=? AND kind='dm' AND user_id=?", iid, owner_id)
            if conv and self.mind.target_chat(conv["id"]):
                self.last_after_ts = now
                highlights = ", ".join(self.match_events[-4:]) if self.match_events else "без особых происшествий"
                sit = prompts.TRICKY_AFTER.format(summary=summary, highlights=highlights)
                self.mind.spawn(self.mind.speak(conv["id"], sit))

    def _record_cognition(self, iid, owner_id, mode_ru, pur_h, opp_h, opp_g, won_flag, lost_after_lead, won_from_behind):
        cog = getattr(self.mind, "cognition", None)
        if cog is None or not iid or opp_g is None:
            return
        try:
            metacog = getattr(cog, "metacog", None)
            beliefs = getattr(cog, "beliefs", None)
            now = self.mind.now()
            collapsed = (self.match_peak_pur_h - pur_h) >= 4.0

            if lost_after_lead:
                expected_txt = (
                    f"удержать преимущество в Tricky Towers ({mode_ru}, макс. перевес +{self.match_max_lead:.1f} м, "
                    f"пик башни {self.match_peak_pur_h:.1f} м)"
                )
                actual_txt = f"проиграла после перевеса (финал {pur_h:.1f} м против {opp_h:.1f} м)"
                lesson = (
                    f"В Tricky Towers ({mode_ru}) при большом перевесе по высоте не рисковать устойчивостью башни "
                    f"и укреплять основу раньше"
                )
                surprise = min(1.0, 0.6 + min(0.35, max(0.0, self.match_max_lead - 3.0) * 0.05))
                if metacog is not None and hasattr(metacog, "record_error"):
                    metacog.record_error(
                        iid,
                        "tricky",
                        expected_txt,
                        actual_txt,
                        surprise=surprise,
                        lesson_text=lesson,
                        about_user_id=owner_id,
                        now=now,
                    )
                elif beliefs is not None and hasattr(beliefs, "add_or_reinforce"):
                    beliefs.add_or_reinforce(iid, "tricky", lesson, confidence=0.62, about_user_id=owner_id, now=now)
            elif won_from_behind:
                expected_txt = f"догонять из отставания в Tricky Towers ({mode_ru}, мин. разрыв {self.match_min_lead:.1f} м)"
                actual_txt = f"вырвала победу с отставания (финал {pur_h:.1f} м против {opp_h:.1f} м)"
                lesson = (
                    f"В Tricky Towers ({mode_ru}) даже при сильном отставании спокойная устойчивая кладка "
                    f"и вовремя применённые заклинания позволяют переломить матч"
                )
                surprise = min(1.0, 0.55 + min(0.35, max(0.0, -self.match_min_lead - 3.0) * 0.05))
                if metacog is not None and hasattr(metacog, "record_error"):
                    metacog.record_error(
                        iid,
                        "tricky",
                        expected_txt,
                        actual_txt,
                        surprise=surprise,
                        lesson_text=lesson,
                        about_user_id=owner_id,
                        now=now,
                    )
                elif beliefs is not None and hasattr(beliefs, "add_or_reinforce"):
                    beliefs.add_or_reinforce(iid, "tricky", lesson, confidence=0.6, about_user_id=owner_id, now=now)
            elif not won_flag and collapsed and beliefs is not None and hasattr(beliefs, "add_or_reinforce"):
                lesson = (
                    f"В Tricky Towers ({mode_ru}) резкий обвал башни с {self.match_peak_pur_h:.1f} м до {pur_h:.1f} м "
                    f"стоит предотвращать более широким фундаментом"
                )
                beliefs.add_or_reinforce(iid, "tricky", lesson, confidence=0.58, about_user_id=owner_id, now=now)
        except Exception:
            log.exception("Tricky Towers: ошибка обновления когнитивных уроков")

    async def toast(self, text: str) -> bool:
        if not self.online or not text:
            return False
        try:
            await self._get("/say", {"text": " ".join(str(text).split())[:140]})
            return True
        except Exception:
            return False

    async def exec_action(self, action: dict) -> bool:
        if not self.online:
            return False
        cmd = str(action.get("cmd") or "").strip().lower()
        try:
            if cmd == "skill":
                params = {}
                if action.get("value") is not None:
                    val = max(0.05, min(1.0, float(action["value"])))
                    params["skill"] = f"{val:.2f}"
                if "adaptive" in action:
                    params["adaptive"] = "1" if action["adaptive"] else "0"
                await self._get("/bot", params)
            elif cmd == "bot":
                params = {}
                if "on" in action:
                    params["on"] = "1" if action["on"] else "0"
                if action.get("spells") in ("auto", "manual", "off"):
                    params["spells"] = action["spells"]
                await self._get("/bot", params)
            elif cmd == "spell":
                kind = "dark" if str(action.get("kind") or "").lower() == "dark" else "light"
                await self._get("/spell", {"kind": kind})
            elif cmd == "ult":
                params = {"slot": str(action.get("slot") or "pur")}
                if action.get("dir") in ("left", "right", "auto"):
                    params["dir"] = action["dir"]
                await self._get("/ult", params)
            elif cmd == "topple":
                params = {}
                if "on" in action:
                    params["on"] = "1" if action["on"] else "0"
                if action.get("push") in ("pur", "other"):
                    params["push"] = action["push"]
                if action.get("target") in ("side", "tallest", "random"):
                    params["target"] = action["target"]
                await self._get("/topple", params)
            elif cmd == "barrel":
                params = {}
                if "on" in action:
                    params["on"] = "1" if action["on"] else "0"
                if action.get("next") in ("pur", "other", "all"):
                    params["next"] = action["next"]
                if action.get("boom"):
                    params["boom"] = "1"
                await self._get("/barrel", params)
            elif cmd == "cannon":
                params = {}
                if action.get("next") in ("pur", "other", "all"):
                    params["next"] = action["next"]
                if action.get("kind") in ("cannon", "he", "kaz"):
                    params["type"] = action["kind"]
                if action.get("emp") in ("pur", "other"):
                    params["emp"] = action["emp"]
                await self._get("/cannon", params)
            elif cmd == "online":
                join = str(action.get("join") or "private")
                if join in ("private", "any", "off"):
                    await self._get("/online", {"join": join})
            else:
                log.warning("Tricky Towers: неизвестная команда %r", cmd)
                return False
            return True
        except Exception as e:
            log.warning("Tricky Towers: команда %s не удалась: %s", cmd, e)
            return False

    def status_text(self) -> str:
        if not self.online:
            return ""
        st = self.state or {}
        bot = st.get("bot") or {}
        mode_raw = (st.get("mode") or {}).get("type") or ""
        mode_ru = MODES_RU.get(mode_raw, mode_raw)
        skill_pct = round(float(bot.get("skill", 0.5)) * 100)
        games = st.get("games") or []
        if not games:
            return f"игра Tricky Towers открыта ({st.get('scene') or 'меню'}), бот {'вкл' if bot.get('enabled') else 'выкл'}, сила {skill_pct}%."
        pur_g, opp_g = self._players()
        parts = [f"идёт матч Tricky Towers ({mode_ru})"]
        if pur_g:
            sp = pur_g.get("spells") or {}
            sp_txt = ", ".join(f"{k}:{v}" for k, v in sp.items() if v)
            parts.append(f"твоя башня {self._height(pur_g):.1f} м (блоков {(pur_g.get('data') or {}).get('bricksPlaced', 0)}"
                         + (f", заклинания: {sp_txt}" if sp_txt else "") + ")")
        if opp_g:
            parts.append(f"соперник {self._height(opp_g):.1f} м")
        parts.append(f"бот {'играет' if bot.get('enabled') else 'на паузе'}, сила {skill_pct}%"
                     + (f", заметка: {bot['note']}" if bot.get("note") else ""))
        return "; ".join(parts) + "."

    def status(self) -> dict:
        st = self.state or {}
        bot = st.get("bot") or {}
        pur_g, opp_g = self._players()
        iid = self.mind.owner_instance()
        inst_st = self.store.get_state("instances", iid) if iid else {}
        sc = inst_st.get("tricky_score") or {"her": 0, "his": 0}
        modes = inst_st.get("tricky_modes") or {}
        mode_raw = (st.get("mode") or {}).get("type") or ""
        return {
            "online": self.online,
            "version": self.version,
            "scene": st.get("scene") or "",
            "in_match": self.in_match,
            "mode": MODES_RU.get(mode_raw, mode_raw),
            "pur_height": round(self._height(pur_g), 1) if pur_g else None,
            "opp_height": round(self._height(opp_g), 1) if opp_g else None,
            "bot_enabled": bool(bot.get("enabled")),
            "skill": round(float(bot.get("skill", 0.5)) * 100),
            "spells": bot.get("spells") or "auto",
            "note": bot.get("note") or "",
            "score": sc,
            "modes": modes,
        }
