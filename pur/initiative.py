"""Инициатива (этап M4): она пишет первой — по поводу из жизни, а не по таймеру.

Поводы (кандидаты), у каждого свой вес:
- значимое нерассказанное событие из журнала (лось на опушке, посылка, закончила проект, досмотрела сериал);
- созревшее откровение из карточки (story.beats): отношение дошло до порога, прошла пауза между откровениями;
- соскучилась: потребность в общении высокая, а вы давно не переписывались;
- утро: проснулась и вспомнила про него (только на тёплых этапах отношения);
- его дело, о котором она помнит (петля из памяти, M3): «завтра к врачу» → спросить, как прошло.

Ограничения — чтобы это было по-человечески, а не навязчиво:
- она не спит, у неё есть связь и свободная минута (не посреди серии и не с паяльником в руках);
- не пишет в его тихие часы (по тому, когда он обычно пишет; без истории — не с 0 до 9);
- не встревает в живой разговор (последнее сообщение — меньше 20 мин назад);
- если на прошлое её сообщение он не ответил — второй раз не пишет (кроме очень значимого через полсуток);
- пауза между инициативами и дневной предел зависят от этапа отношения (stage.initiative).

Повод не отправляется мгновенно: она «доходит» до телефона через 3–40 минут, и перед отправкой всё проверяется заново.
"""
import json
import logging
import math
import random

from . import config, prompts
from .cognition.contracts import is_agi_enabled
from .textutil import human_gap

log = logging.getLogger("initiative")
LIVE_GAP = 20 * 60
EVENT_FRESH = 8 * 3600
BASE_COOLDOWN = 3 * 3600
BEAT_RETRY = 12 * 3600  # хотела рассказать откровение, но написала о другом — снова как повод не раньше
CURIOSITY_FRESH = 12 * 3600
CURIOSITY_COOLDOWN = 12 * 3600
GOAL_FRESH = 24 * 3600
GOAL_COOLDOWN = 12 * 3600
CREATIVE_FRESH = 24 * 3600
CREATIVE_COOLDOWN = 12 * 3600
PROSPECTIVE_LOOKAHEAD = 1800
PROSPECTIVE_LOOKBACK = 12 * 3600
PROSPECTIVE_COOLDOWN = 20 * 3600
PROSPECTIVE_KIND_LABELS = {
    "anniversary": "памятная дата",
    "recurring_plan": "регулярный план",
    "reminder": "напоминание",
    "rhythm": "ритм",
}
CAL_CURIOSITY_MIN = 0.5
CAL_CURIOSITY_MAX = 1.5
DAILY_CAP_MAX = 4
STRESS_DEFER_WINDOW = 3 * 3600
STRESS_DEFER_CONF = 0.65
LOW_URGENCY_KINDS = frozenset({"curiosity", "goal", "creative", "chess", "morning"})


class Initiative:
    def __init__(self, mind):
        self.mind = mind
        self.store, self.clock, self.ident = mind.store, mind.clock, mind.ident
        self.rng = random.Random(random.random())  # от общего random — в стенде неделя повторяется
        self._repeat_cache = {}  # (conv_id, thought_id, text, last_bot_msg_id) -> bool
        self._cal_cache = {}  # (iid, int(now // 300)) -> (sig, curiosity_rate)

    # ---------- кому она может написать ----------
    def targets(self):
        """(инстанс, разговор) — личка с владельцем каждой копии жизни."""
        out = []
        for inst in self.store.all("SELECT id, owner_id FROM instances"):
            conv = self.store.one("SELECT * FROM convs WHERE instance_id=? AND kind='dm' AND user_id=?",
                                  inst["id"], inst["owner_id"])
            if conv and self.mind.target_chat(conv["id"]):
                out.append((inst["id"], conv))
        return out

    def _curiosity_rate(self, iid, now):
        if iid is None:
            return 1.0
        bucket = int(float(now) // 300)
        changes = getattr(getattr(self.store, "db", None), "total_changes", None)
        sig = (changes, getattr(config, "AGI_ENABLED", True))
        key = (iid, bucket)
        cached = self._cal_cache.get(key)
        if cached is not None and cached[0] == sig:
            return cached[1]
        rate = 1.0
        try:
            if is_agi_enabled(self.store, "agi.calibration"):
                raw = self.store.val(
                    "SELECT params FROM style_calibration WHERE instance_id=? AND active=1 "
                    "ORDER BY id DESC LIMIT 1",
                    iid,
                )
                if raw:
                    params = json.loads(raw) if isinstance(raw, str) else raw
                    if isinstance(params, dict) and "curiosity_rate" in params:
                        val = params.get("curiosity_rate")
                        if val is not None and not isinstance(val, bool):
                            fv = float(val)
                            if math.isfinite(fv):
                                rate = max(CAL_CURIOSITY_MIN, min(CAL_CURIOSITY_MAX, fv))
        except Exception:
            rate = 1.0
        if len(self._cal_cache) >= 256:
            self._cal_cache.clear()
        self._cal_cache[key] = (sig, rate)
        return rate

    @staticmethod
    def _daily_cap(tempo):
        return min(DAILY_CAP_MAX, max(1, round(2 * tempo["initiative"])))

    def tempo(self, conv, now=None, iid=None):
        t = dict(self.mind.char.tempo(self.mind.bond(conv)))
        inst_id = iid if iid is not None else (conv.get("instance_id") if isinstance(conv, dict) else None)
        if inst_id is not None:
            ts = self.clock.time() if now is None else now
            rate = self._curiosity_rate(inst_id, ts)
            if rate != 1.0:
                t["initiative"] = round(float(t.get("initiative", 1.0)) * rate, 4)
        return t

    # ---------- его время ----------
    def quiet(self, conv, now):
        """Его тихие часы: в этот час он почти никогда не пишет (по истории), без истории — 0–9."""
        rows = self.store.all("SELECT ts FROM messages WHERE conv_id=? AND role='user' AND ts>?",
                              conv["id"], now - 30 * 86400)
        h = self.clock.local(now).hour
        if len(rows) < 40:
            return 0 <= h < 9
        hours = [self.clock.local(r["ts"]).hour for r in rows]
        near = sum(1 for x in hours if x in (h, (h + 1) % 24, (h - 1) % 24))
        return near / len(hours) < 0.03

    # ---------- поводы ----------
    def _load_instance_and_life(self, iid):
        ist = self.store.get_state("instances", iid) or {}
        sim = self.mind.sim
        life = None
        if sim:
            sim_dict = getattr(sim, "__dict__", None) or {}
            if "get" in sim_dict or not ist.get("life"):
                life = sim.get(iid)
            else:
                life = ist.get("life")
        return ist, life

    def candidates(self, iid, conv, now, _st=None, _tempo=None):
        out = []
        mind = self.mind
        tempo = _tempo if _tempo is not None else self.tempo(conv, now=now, iid=iid)
        st = _st if _st is not None else mind.conv_state(conv["id"])
        ist, life = self._load_instance_and_life(iid)
        # 1. значимые нерассказанные события
        evs = self.store.all("SELECT * FROM events WHERE instance_id=? AND told=0 AND source='sim' AND ts>? "
                             "AND significance>=3 ORDER BY significance DESC, ts DESC LIMIT 5", iid, now - EVENT_FRESH)
        evs = [e for e in evs if '"tell": "low"' not in (e["data"] or "")]
        if evs:
            top = evs[:2]
            score = max(e["significance"] for e in top) + (1.5 if top[0]["significance"] >= 4 else 0)
            out.append({"kind": "event", "score": score, "ids": [e["id"] for e in top],
                        "sig": top[0]["significance"],
                        "reason": "; ".join(f"«{e['text']}» ({self.clock.local(e['ts']):%H:%M})" for e in top)})
        # 1б. его дела, о которых она помнит: пора спросить, как прошло
        loop = self.store.one("SELECT * FROM loops WHERE instance_id=? AND user_id=? AND status='open' AND due<=? AND due>? "
                              "ORDER BY due LIMIT 1", iid, conv["user_id"], now, now - 36 * 3600)
        if loop:
            out.append({"kind": "loop", "score": 4.2, "sig": 3, "loop": loop["id"],
                        "reason": f"он говорил: «{loop['text']}» — {loop['ask']}"})
        # 2. созревшее откровение
        tried = (ist.get("beat_try") or {}).get(str(conv["user_id"]), 0)
        if now - tried >= BEAT_RETRY:  # собиралась рассказать, но написала о другом — не сразу снова
            beat = self.ripe_beat(iid, conv, now, _ist=ist, _life=life, _st=st)
            if beat:
                h = self.clock.local(now).hour
                out.append({"kind": "beat", "score": 4.5 + (1 if 18 <= h < 24 else 0), "beat": beat["id"], "sig": 4,
                            "reason": beat.get("text", beat.get("summary", ""))})
        # 3. соскучилась
        last = max(st.get("last_user_ts", 0), st.get("last_bot_ts", 0))
        if life is not None:
            social = (life.get("needs") or {}).get("social", 0)
            silence_need = 8 * 3600 / max(tempo["initiative"], 0.3)
            awake_silence = (now - last) - self.night_overlap(last, now) if last else 0
            if social >= 0.8 and awake_silence > silence_need:
                out.append({"kind": "miss", "score": 2.5, "sig": 2, "silence": now - last,
                            "reason": "ты соскучилась по разговору с ним"})
        # 3б. захотелось сыграть в шахматы: вечером, на тёплых этапах, не чаще раза в три дня
        ch = mind.chess
        if ch and ch.can_offer(conv, now) and tempo["initiative"] >= 1.0:
            h = self.clock.local(now).hour
            if 17 <= h < 23 and life is not None and (life.get("needs") or {}).get("social", 0) >= 0.5:
                from .chess import OFFER
                out.append({"kind": "chess", "score": 2.2, "sig": 2, "reason": OFFER})
        # 4. утро
        if life is not None and tempo["initiative"] >= 1.3:
            tl = life.get("timeline", [])
            woke = next((x[1] for x in reversed(tl) if x[2] == "sleep"), None)
            h = self.clock.local(now).hour
            if woke and now - woke < 90 * 60 and 9 <= h < 11 and now - last > 8 * 3600:
                day = self.clock.local(now).strftime("%Y-%m-%d")
                if st.get("morning_day") != day and self.rng.random() < 0.5:
                    out.append({"kind": "morning", "score": 2.0, "sig": 2, "day": day,
                                "reason": "утро, ты только сняла себя с зарядки и вспомнила про него"})
        # 5. любопытная фоновая мысль (когниция)
        if tempo["initiative"] >= 0.9 and now - st.get("init_curiosity_ts", 0) >= CURIOSITY_COOLDOWN:
            try:
                thoughts = self.store.all(
                    "SELECT id, text, salience FROM thoughts WHERE instance_id=? AND kind='bg' "
                    "AND shared=0 AND salience>=0.75 AND ts>? ORDER BY salience DESC, ts DESC LIMIT 5",
                    iid, now - CURIOSITY_FRESH,
                )
            except Exception:
                thoughts = []
            for th in thoughts:
                text = str(th.get("text") or "").strip()
                if not text or self._is_repeated_thought(conv["id"], text, thought_id=th["id"]):
                    continue
                sal = float(th.get("salience") or 0.75)
                score = 2.6 + min(0.7, max(0.0, (sal - 0.75) * 2.8))
                out.append({"kind": "curiosity", "score": round(score, 3), "sig": 3,
                            "thought_id": th["id"], "text": text, "reason": text})
                break
        # 6. значимый сдвиг или завершение личной цели (когниция)
        if tempo["initiative"] >= 0.9 and now - st.get("init_goal_ts", 0) >= GOAL_COOLDOWN:
            try:
                goals = self.store.all(
                    "SELECT id, title, status, progress, notified_progress, priority FROM goals "
                    "WHERE instance_id=? AND shared=0 AND (status='done' OR "
                    "(status='active' AND progress - notified_progress >= 0.35)) "
                    "AND updated>? ORDER BY priority DESC, updated DESC LIMIT 3",
                    iid, now - GOAL_FRESH,
                )
            except Exception:
                goals = []
            for g in goals:
                progress = float(g.get("progress") or 0.0)
                summary = self._goal_summary(g.get("title"), g.get("status"), progress)
                if not summary:
                    continue
                out.append({"kind": "goal", "score": 3.4, "sig": 3,
                            "goal_id": g["id"], "text": summary, "progress": progress, "reason": summary})
                break
        # 7. завершённый творческий мини-проект (когниция)
        if tempo["initiative"] >= 0.9 and now - st.get("init_creative_ts", 0) >= CREATIVE_COOLDOWN:
            try:
                projects = self.store.all(
                    "SELECT id, title, artifact, completed FROM creative_projects "
                    "WHERE instance_id=? AND status='done' AND shared=0 AND completed>? "
                    "ORDER BY completed DESC LIMIT 3",
                    iid, now - CREATIVE_FRESH,
                )
            except Exception:
                projects = []
            for p in projects:
                summary = self._creative_summary(p.get("title"), p.get("artifact"))
                if not summary:
                    continue
                out.append({
                    "kind": "creative",
                    "score": 3.3,
                    "sig": 3,
                    "project_id": p["id"],
                    "text": summary,
                    "reason": summary,
                })
                break
        # 8. проспективная память: памятные даты, регулярные планы и напоминания
        if is_agi_enabled(self.store, "agi.prospective"):
            try:
                p_rows = self.store.all(
                    "SELECT id, user_id, kind, title, next_due, last_triggered FROM prospective_items "
                    "WHERE instance_id=? AND status='active' "
                    "AND kind IN ('anniversary', 'recurring_plan', 'reminder') "
                    "AND next_due IS NOT NULL AND next_due <= ? AND next_due >= ? "
                    "AND (last_triggered=0 OR ? - last_triggered >= 20*3600) "
                    "ORDER BY next_due ASC LIMIT 3",
                    iid, now + PROSPECTIVE_LOOKAHEAD, now - PROSPECTIVE_LOOKBACK, now,
                )
            except Exception:
                p_rows = []
            conv_uid = conv.get("user_id") if isinstance(conv, dict) else None
            for item in p_rows:
                item_uid = item.get("user_id")
                if item_uid is not None and conv_uid is not None and item_uid != conv_uid:
                    continue
                text = self._prospective_text(item.get("title"), item.get("kind"))
                if not text:
                    continue
                out.append({
                    "kind": "prospective",
                    "score": 3.8,
                    "sig": 3,
                    "prospective_id": item["id"],
                    "prospective_kind": item.get("kind") or "",
                    "text": text,
                    "reason": text,
                })
                break
        return sorted(out, key=lambda c: -c["score"])

    def _is_repeated_thought(self, cid, text, thought_id=None):
        repeats = getattr(self.mind, "repeats", None)
        if not repeats or not hasattr(self.mind, "mine"):
            return False
        use_cache = "mine" not in (getattr(self.mind, "__dict__", None) or {})
        cache_key = None
        if use_cache:
            last_bot_id = self.store.val(
                "SELECT MAX(id) FROM messages WHERE conv_id=? AND role='assistant'", cid
            ) or 0
            cache_key = (cid, thought_id, text, last_bot_id)
            cached = self._repeat_cache.get(cache_key)
            if cached is not None:
                return cached
        recent_mine = self.mind.mine(cid)
        if not recent_mine:
            res = False
        else:
            iss = repeats.issues(text, recent_mine)
            res = any(not x.startswith("опять начинает с") for x in iss)
        if cache_key is not None:
            if len(self._repeat_cache) >= 256:
                self._repeat_cache.clear()
            self._repeat_cache[cache_key] = res
        return res

    @staticmethod
    def _goal_summary(title, status, progress):
        title = str(title or "").strip()
        if not title:
            return ""
        if status == "done":
            return f"завершила цель «{title}»"
        pct = int(round(max(0.0, min(1.0, float(progress or 0.0))) * 100))
        return f"продвинулась по цели «{title}» ({pct}%)"

    @staticmethod
    def _creative_summary(title, artifact="", max_chars=240):
        title = " ".join(str(title or "").split()).strip()
        if not title:
            return ""
        art = " ".join(str(artifact or "").split()).strip()
        text = f"«{title}» — {art}" if art else f"«{title}»"
        if len(text) > max_chars:
            text = text[: max_chars - 1].rstrip(" —,.;:") + "…"
        return text

    @staticmethod
    def _prospective_text(title, kind):
        title = " ".join(str(title or "").split()).strip()
        if not title:
            return ""
        label = PROSPECTIVE_KIND_LABELS.get(str(kind or "").strip().lower(), "")
        return f"{title} ({label})" if label else title

    def _mark_prospective_triggered(self, iid, cand, now):
        pid = cand.get("prospective_id")
        if pid is None:
            return
        cog = getattr(self.mind, "cognition", None)
        prosp = getattr(cog, "prospective", None) if cog is not None else None
        if prosp is not None and hasattr(prosp, "mark_triggered"):
            try:
                prosp.mark_triggered(iid, pid, now=now)
                return
            except Exception:
                log.exception("prospective mark_triggered")
        try:
            row = self.store.one(
                "SELECT kind, schedule, next_due FROM prospective_items WHERE id=? AND instance_id=?",
                pid, iid,
            )
            if not row:
                return
            kind = str(row.get("kind") or cand.get("prospective_kind") or "").strip().lower()
            sched = {}
            raw_sched = row.get("schedule")
            if raw_sched:
                try:
                    parsed = json.loads(raw_sched) if isinstance(raw_sched, str) else raw_sched
                    if isinstance(parsed, dict):
                        sched = parsed
                except (TypeError, ValueError):
                    sched = {}
            has_repeat = bool(
                sched.get("interval_days")
                or sched.get("weekdays")
                or sched.get("repeat")
                or sched.get("month") is not None
            )
            if kind == "reminder" and not has_repeat:
                self.store.run(
                    "UPDATE prospective_items SET last_triggered=?, status='done', updated=? "
                    "WHERE id=? AND instance_id=?",
                    now, now, pid, iid,
                )
            else:
                step_sec = 86400.0
                if kind == "anniversary":
                    step_sec = 365 * 86400.0
                else:
                    iv = sched.get("interval_days")
                    if iv is not None and not isinstance(iv, bool):
                        try:
                            step_sec = max(1, int(float(iv))) * 86400.0
                        except (TypeError, ValueError):
                            step_sec = 86400.0
                base_due = row.get("next_due")
                new_due = (float(base_due) if base_due is not None else float(now)) + step_sec
                if new_due <= now:
                    new_due = float(now) + step_sec
                self.store.run(
                    "UPDATE prospective_items SET last_triggered=?, next_due=?, updated=? "
                    "WHERE id=? AND instance_id=?",
                    now, new_due, now, pid, iid,
                )
        except Exception:
            log.exception("prospective fallback update")

    def _user_is_stressed(self, iid, conv, now):
        user_id = conv.get("user_id") if isinstance(conv, dict) else None
        if not user_id:
            return False
        cog = getattr(self.mind, "cognition", None)
        tom = getattr(cog, "tom", None) if cog is not None else None
        if tom is not None and hasattr(tom, "get"):
            try:
                model = tom.get(iid, user_id, now=now)
            except Exception:
                model = None
            if isinstance(model, dict):
                mood = str(model.get("inferred_mood") or "").lower()
                raw_mood = str(model.get("raw_mood") or "").lower()
                conf = float(model.get("mood_confidence") or 0.0)
                mood_ts = float(model.get("mood_ts") or 0.0)
                ts = mood_ts if mood_ts > 0 else float(model.get("updated") or 0.0)
                if mood == "stressed" and conf >= STRESS_DEFER_CONF and ts > 0 and (now - ts) < STRESS_DEFER_WINDOW:
                    return True
                if mood != "stressed" and raw_mood != "stressed":
                    return False
        try:
            row = self.store.one(
                "SELECT inferred_mood, mood_confidence, mood_ts, updated FROM mental_models "
                "WHERE instance_id=? AND user_id=?",
                iid, user_id,
            )
        except Exception:
            return False
        if not row:
            return False
        mood = str(row.get("inferred_mood") or "").lower()
        conf = float(row.get("mood_confidence") or 0.0)
        ts = float(row.get("mood_ts") or row.get("updated") or 0.0)
        if mood != "stressed" or conf < STRESS_DEFER_CONF or ts <= 0:
            return False
        return (now - ts) < STRESS_DEFER_WINDOW

    def night_overlap(self, t0, t1):
        """Сколько секунд между t0 и t1 пришлось на её ночь (сон) — это не «давно не говорили»."""
        a, b = self.mind.char.sleep_from, self.mind.char.sleep_to
        total, t = 0.0, t0
        while t < t1:
            step = min(1800, t1 - t)
            d = self.clock.local(t + step / 2)
            h = d.hour + d.minute / 60
            if (a <= h < b) if a < b else (h >= a or h < b):
                total += step
            t += step
        return total

    def ripe_beat(self, iid, conv, now, _ist=None, _life=None, _st=None):
        mind = self.mind
        bond = mind.bond(conv)
        ist = _ist if _ist is not None else self.store.get_state("instances", iid)
        told = set((ist.get("story_told") or {}).get(str(conv["user_id"]), []))
        gap = float((mind.char.get("story") or {}).get("gap_hours", 20)) * 3600
        if now - ist.get("beat_ts", 0) < gap:
            return None
        week = self.store.val("SELECT COUNT(*) FROM events WHERE instance_id=? AND kind='story' AND ts>?", iid, now - 7 * 86400)
        if week >= 2:  # откровение — событие, а не рубрика: не больше двух в неделю
            return None
        st = _st if _st is not None else mind.conv_state(conv["id"])
        if now - st.get("last_user_ts", 0) > 48 * 3600:  # пропал — откровения подождут
            return None
        if _life is not None:
            logs = _life.get("logs") or {}
        else:
            logs = (mind.sim.get(iid).get("logs") or {}) if mind.sim else {}
        for b in mind.char.story_beats:
            if b["id"] in told or bond < b.get("at", 0):
                continue
            if b.get("requires_log") and not logs.get(b["requires_log"]):
                continue
            return b
        return None

    # ---------- можно ли сейчас ----------
    def _ensure_sim_stepped(self, iid):
        sim = self.mind.sim
        if not sim:
            return
        sim_dict = getattr(sim, "__dict__", None) or {}
        if type(sim).__name__ == "LifeSim" and "step" not in sim_dict and "get" not in sim_dict:
            try:
                row = self.store.one(
                    "SELECT "
                    "CASE WHEN state IS NOT NULL AND json_valid(state) THEN json_extract(state, '$.life.t') END AS lt, "
                    "CASE WHEN state IS NOT NULL AND json_valid(state) THEN json_extract(state, '$.life.act.id') END AS act_id "
                    "FROM instances WHERE id=?",
                    iid,
                )
                if (
                    row is not None
                    and row["lt"] is not None
                    and row["act_id"] is not None
                    and float(row["lt"]) >= self.clock.time() - 0.5
                ):
                    return
            except Exception:
                pass
        sim.step(iid)

    def gate(self, iid, conv, now, cand=None, _st=None, _tempo=None):
        """None — можно; иначе — почему нельзя."""
        mind = self.mind
        st = _st if _st is not None else mind.conv_state(conv["id"])
        tempo = _tempo if _tempo is not None else self.tempo(conv, now=now, iid=iid)
        if not st.get("last_user_ts"):
            return "он ещё ни разу не писал"
        if mind.last_user_id(conv["id"]) > st.get("answered_id", 0) or st.get("check_at"):
            return "есть неотвеченное — ответит, а не начнёт"
        last = max(st.get("last_user_ts", 0), st.get("last_bot_ts", 0))
        if now - last < LIVE_GAP:
            return "идёт разговор"
        if mind.sim and not mind.fast:
            self._ensure_sim_stepped(iid)
            at, reason, mode = mind.sim.availability(iid, now)
            if mode in ("asleep", "none"):
                return "спит" if mode == "asleep" else "нет связи"
            if mode in ("after", "hands", "weak") and at - now > 5 * 60:
                return "занята: " + (reason or mode)
        if self.quiet(conv, now):
            return "у него тихие часы"
        waiting_ok = False
        if st.get("init_waiting"):
            waiting_ok = bool(cand and cand.get("sig", 0) >= 4
                              and now - st.get("init_ts", 0) > 12 * 3600 / max(tempo["followup"], 0.3))
            if not waiting_ok:
                return "он не ответил на её прошлое сообщение"
        cooldown = BASE_COOLDOWN / max(tempo["initiative"], 0.3)
        if now - st.get("init_ts", 0) < cooldown:
            return f"недавно писала сама ({human_gap(now - st.get('init_ts', 0))} назад)"
        day = self.clock.local(now).strftime("%Y-%m-%d")
        cap = self._daily_cap(tempo)
        if st.get("init_day") == day and st.get("init_count", 0) >= cap:
            return f"сегодня уже {cap} раз"
        if (cand
                and cand.get("kind") in LOW_URGENCY_KINDS
                and cand.get("sig", 0) <= 3
                and self._user_is_stressed(iid, conv, now)):
            return "собеседник сейчас на взводе — лучше не отвлекать"
        return None

    # ---------- тик ----------
    async def tick(self, now=None):
        now = now or self.clock.time()
        custom_gate = "gate" in (getattr(self, "__dict__", None) or {})
        for iid, conv in self.targets():
            cid = conv["id"]
            st = self.mind.conv_state(cid)
            plan = st.get("init_plan")
            if plan:
                if now >= plan["at"]:
                    self.mind.patch_conv(cid, init_plan=None)
                    await self.fire(iid, conv, plan, now)
                continue
            tempo = self.tempo(conv, now=now, iid=iid)
            if not custom_gate:
                # Быстрые проверки ворот, не зависящие от кандидата (без загрузки instances.state и повторов).
                if not st.get("last_user_ts"):
                    continue
                if st.get("check_at") or self.mind.last_user_id(cid) > st.get("answered_id", 0):
                    continue
                last = max(st.get("last_user_ts", 0), st.get("last_bot_ts", 0))
                if now - last < LIVE_GAP:
                    continue
                cooldown = BASE_COOLDOWN / max(tempo["initiative"], 0.3)
                if now - st.get("init_ts", 0) < cooldown:
                    continue
                day = self.clock.local(now).strftime("%Y-%m-%d")
                cap = self._daily_cap(tempo)
                if st.get("init_day") == day and st.get("init_count", 0) >= cap:
                    continue
                if st.get("init_waiting") and now - st.get("init_ts", 0) <= 12 * 3600 / max(tempo["followup"], 0.3):
                    continue
                if self.quiet(conv, now):
                    continue
            cands = self.candidates(iid, conv, now, _st=st, _tempo=tempo)
            if not cands:
                continue
            why_not = self.gate(iid, conv, now, cands[0]) if custom_gate else self.gate(iid, conv, now, cands[0], _st=st, _tempo=tempo)
            if why_not:
                continue
            cand = cands[0]
            delay = self.rng.uniform(3, 40) / max(tempo["initiative"], 0.3)
            cand["at"] = now + delay * 60
            self.mind.patch_conv(cid, init_plan=cand)
            log.info("хочет написать первой через %s: %s — %s", human_gap(delay * 60), cand["kind"], cand["reason"][:120])

    async def fire(self, iid, conv, plan, now):
        """Перед отправкой — всё проверить заново: повод жив, она может, ему удобно."""
        cid = conv["id"]
        fresh = {c["kind"]: c for c in self.candidates(iid, conv, now)}
        cand = fresh.get(plan["kind"])
        if plan["kind"] == "event":
            ids = [i for i in plan.get("ids", []) if self.store.val("SELECT told FROM events WHERE id=?", i) == 0]
            if not ids:
                return
            cand = dict(plan, ids=ids)
        elif plan["kind"] == "morning":
            cand = plan
        elif plan["kind"] == "loop" and self.store.val("SELECT status FROM loops WHERE id=?", plan.get("loop")) != "open":
            cand = None
        elif plan["kind"] == "curiosity":
            tid = plan.get("thought_id")
            row = None
            if tid is not None:
                try:
                    row = self.store.one(
                        "SELECT id, text, shared FROM thoughts WHERE id=? AND instance_id=? AND kind='bg'",
                        tid, iid,
                    )
                except Exception:
                    row = None
            st_now = self.mind.conv_state(cid)
            if (not row or row["shared"] != 0
                    or self.tempo(conv, now=now, iid=iid)["initiative"] < 0.9
                    or now - st_now.get("init_curiosity_ts", 0) < CURIOSITY_COOLDOWN):
                cand = None
            else:
                text = str(row["text"] or plan.get("text") or plan.get("reason") or "").strip()
                if not text or self._is_repeated_thought(cid, text, thought_id=row["id"]):
                    cand = None
                else:
                    cand = dict(plan, thought_id=row["id"], text=text, reason=text)
        elif plan["kind"] == "goal":
            gid = plan.get("goal_id")
            row = None
            if gid is not None:
                try:
                    row = self.store.one(
                        "SELECT id, title, status, progress, notified_progress, shared FROM goals "
                        "WHERE id=? AND instance_id=?",
                        gid, iid,
                    )
                except Exception:
                    row = None
            st_now = self.mind.conv_state(cid)
            still_ok = bool(
                row and row["shared"] == 0
                and (row["status"] == "done"
                     or (row["status"] == "active"
                         and float(row["progress"] or 0.0) - float(row["notified_progress"] or 0.0) >= 0.35))
            )
            if (not still_ok
                    or self.tempo(conv, now=now, iid=iid)["initiative"] < 0.9
                    or now - st_now.get("init_goal_ts", 0) < GOAL_COOLDOWN):
                cand = None
            else:
                progress = float(row["progress"] or 0.0)
                summary = self._goal_summary(row["title"], row["status"], progress)
                cand = dict(plan, goal_id=row["id"], text=summary, progress=progress, reason=summary) if summary else None
        elif plan["kind"] == "creative":
            pid = plan.get("project_id")
            row = None
            if pid is not None:
                try:
                    row = self.store.one(
                        "SELECT id, title, artifact, shared, status FROM creative_projects "
                        "WHERE id=? AND instance_id=?",
                        pid, iid,
                    )
                except Exception:
                    row = None
            st_now = self.mind.conv_state(cid)
            if (not row or row["shared"] != 0
                    or row.get("status", "done") != "done"
                    or self.tempo(conv, now=now, iid=iid)["initiative"] < 0.9
                    or now - st_now.get("init_creative_ts", 0) < CREATIVE_COOLDOWN):
                cand = None
            else:
                summary = self._creative_summary(row["title"], row.get("artifact"))
                cand = (
                    dict(plan, project_id=row["id"], text=summary, reason=summary, sig=plan.get("sig", 3))
                    if summary else None
                )
        elif plan["kind"] == "prospective":
            pid = plan.get("prospective_id")
            row = None
            if pid is not None and is_agi_enabled(self.store, "agi.prospective"):
                try:
                    row = self.store.one(
                        "SELECT id, user_id, kind, title, next_due, last_triggered, status "
                        "FROM prospective_items WHERE id=? AND instance_id=?",
                        pid, iid,
                    )
                except Exception:
                    row = None
            conv_uid = conv.get("user_id") if isinstance(conv, dict) else None
            last_tr = float(row.get("last_triggered") or 0.0) if row else 0.0
            next_due = row.get("next_due") if row else None
            uid_ok = not row or row.get("user_id") is None or conv_uid is None or row.get("user_id") == conv_uid
            due_ok = next_due is not None and float(next_due) <= now + PROSPECTIVE_LOOKAHEAD
            if (not row
                    or row.get("status") != "active"
                    or not uid_ok
                    or not due_ok
                    or (last_tr > 0 and now - last_tr < PROSPECTIVE_COOLDOWN)):
                cand = None
            else:
                text = self._prospective_text(row.get("title"), row.get("kind")) or str(plan.get("text") or "").strip()
                cand = (
                    dict(
                        plan,
                        prospective_id=row["id"],
                        prospective_kind=row.get("kind") or plan.get("prospective_kind") or "",
                        text=text,
                        reason=text,
                        sig=plan.get("sig", 3),
                    )
                    if text else None
                )
        if not cand:
            log.info("повод «%s» пропал — не пишет", plan["kind"])
            return
        why_not = self.gate(iid, conv, now, cand)
        if why_not:
            log.info("передумала писать первой: %s", why_not)
            return
        st = self.mind.conv_state(cid)
        last = max(st.get("last_user_ts", 0), st.get("last_bot_ts", 0))
        if cand["kind"] in ("creative", "prospective"):
            reason_line = prompts.INIT_REASON[cand["kind"]].format(text=cand.get("text") or cand["reason"])
        else:
            reason_line = prompts.INIT_REASON[cand["kind"]].format(
                reason=cand["reason"],
                text=cand.get("text") or cand["reason"],
                id=cand.get("beat", ""),
            )
        situation = prompts.INITIATIVE.format(
            silence=f", вы не переписывались {human_gap(now - last)}" if last else "",
            reason=reason_line)
        if st.get("init_waiting"):
            situation += "\n" + prompts.INIT_FOLLOWUP
        style = ("one", 2, prompts.INIT_STYLE)
        log.info("пишет первой (%s): %s", cand["kind"], cand["reason"][:150])
        rep = await self.mind.speak(cid, situation, style=style)
        if rep is not None and getattr(rep, "answered_user", False):
            # пока она собиралась написать, он написал сам — это был ответ ему, а не её инициатива;
            # повод не тратится (откровение засчитает только действие story — его разбирает mind.act)
            log.info("пока собиралась написать первой, он написал сам — повод «%s» остаётся", cand["kind"])
            return
        day = self.clock.local(now).strftime("%Y-%m-%d")
        upd = {"init_ts": now, "init_day": day,
               "init_count": (st.get("init_count", 0) if st.get("init_day") == day else 0) + 1}
        sent = bool(rep and rep.decision == "reply" and rep.messages)
        if sent:
            upd["init_waiting"] = True
            if cand["kind"] == "event":
                for i in cand["ids"]:
                    self.store.run("UPDATE events SET told=1 WHERE id=?", i)
            elif cand["kind"] == "beat" and cand["beat"] not in self.told_beats(iid, conv):
                # откровение засчитывается только действием story (mind.act → tell_beat);
                # без него она написала о другом — повод остаётся
                log.info("откровение «%s» так и не рассказано — повод остаётся", cand["beat"])
                ist = self.store.get_state("instances", iid)
                ist.setdefault("beat_try", {})[str(conv["user_id"])] = now
                self.store.set_state("instances", iid, ist)
            elif cand["kind"] == "morning":
                upd["morning_day"] = cand.get("day")
            elif cand["kind"] == "chess":
                upd["chess_offer"] = now
            elif cand["kind"] == "loop":
                self.store.run("UPDATE loops SET status='asked' WHERE id=?", cand["loop"])
            elif cand["kind"] == "curiosity":
                try:
                    self.store.run("UPDATE thoughts SET shared=1 WHERE id=?", cand["thought_id"])
                except Exception:
                    log.exception("curiosity shared update")
                upd["init_curiosity_ts"] = now
            elif cand["kind"] == "goal":
                try:
                    self.store.run("UPDATE goals SET shared=1, notified_progress=? WHERE id=?",
                                   float(cand.get("progress", 0.0)), cand["goal_id"])
                except Exception:
                    log.exception("goal shared update")
                upd["init_goal_ts"] = now
            elif cand["kind"] == "creative":
                try:
                    self.store.run("UPDATE creative_projects SET shared=1 WHERE id=?", cand["project_id"])
                except Exception:
                    log.exception("creative shared update")
                upd["init_creative_ts"] = now
            elif cand["kind"] == "prospective":
                self._mark_prospective_triggered(iid, cand, now)
        else:
            log.info("решила всё-таки не писать")
        self.mind.patch_conv(cid, **upd)

    def told_beats(self, iid, conv):
        return set((self.store.get_state("instances", iid).get("story_told") or {}).get(str(conv["user_id"]), []))

    def tell_beat(self, iid, conv, beat_id, now):
        ist = self.store.get_state("instances", iid)
        told = ist.setdefault("story_told", {}).setdefault(str(conv["user_id"]), [])
        if beat_id not in told:
            told.append(beat_id)
        ist["beat_ts"] = now
        self.store.set_state("instances", iid, ist)
        beat = next((b for b in self.mind.char.story_beats if b["id"] == beat_id), {})
        self.store.run("INSERT INTO events(instance_id, ts, kind, text, data, significance, source, told) "
                       "VALUES(?,?,?,?,?,?,?,1)", iid, now, "story", f"рассказала ему: {beat.get('summary', beat_id)}",
                       json.dumps({"beat": beat_id}, ensure_ascii=False), 4, "chat")
        log.info("откровение «%s» рассказано", beat_id)

    # ---------- для пульта ----------
    def status(self, iid, conv, now=None):
        now = now or self.clock.time()
        st = self.mind.conv_state(conv["id"])
        cands = self.candidates(iid, conv, now)
        tempo = self.tempo(conv, now=now, iid=iid)
        day = self.clock.local(now).strftime("%Y-%m-%d")
        return {
            "plan": st.get("init_plan"), "candidates": cands[:4],
            "blocked": self.gate(iid, conv, now, cands[0] if cands else None),
            "last": st.get("init_ts"), "waiting": bool(st.get("init_waiting")),
            "today": st.get("init_count", 0) if st.get("init_day") == day else 0,
            "cap": self._daily_cap(tempo), "initiative": round(tempo["initiative"], 2),
            "next_beat": (self.ripe_beat(iid, conv, now) or {}).get("summary"),
        }
