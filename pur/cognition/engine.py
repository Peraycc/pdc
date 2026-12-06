"""CognitiveEngine: фасад когнитивной архитектуры PUR («Разум Пур»).

Агрегирует `GlobalWorkspace`, `BeliefStore`, `GoalManager`, `Metacognition`, `LearningEngine`,
`SkillLibrary`, `TheoryOfMind`, `ReasoningEngine` и опциональный `McGoalExecutor`. Обеспечивает
фоновый поток мыслей (`smart`), анти-руминацию через выделенный `Repeats` без чат-гиммиков,
контроль почасового бюджета по SQLite, автономное самообучение по SM-2, сон/чат-ворота,
O(1) слушатели событий симуляции и полную сводку `snapshot(iid)` для Пульта и `/mind`.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Any

from .. import prompts
from ..memory import is_refusal
from ..repeats import Repeats
from ..textutil import date_line, parse_json
from .beliefs import BeliefStore
from .contracts import (
    AGI_TOGGLES,
    COGNITION_BIAS_KEY,
    MIND_CONFIG_BOUNDS,
    get_mind_config,
    is_agi_enabled,
)
from .goals import GoalManager
from .learning import LearningEngine
from .metacog import Metacognition
from .reasoning import ReasoningEngine
from .skills_lib import SkillLibrary
from .tom import TheoryOfMind
from .workspace import GlobalWorkspace

log = logging.getLogger("cognition.engine")

BACKFILL_INTERVAL_SEC = 10 * 60.0
URGENT_THOUGHT_COOLDOWN_SEC = 5 * 60.0
BASE_BACKOFF_SEC = 120.0
MAX_BACKOFF_SEC = 3600.0
MAX_BACKOFF_POW = 6

_FALLBACK_BG_THOUGHT_SYS = (
    "[BG_THOUGHT] Ты внутренний поток мыслей интерактивного персонажа. "
    "Отвечай строго одним валидным JSON-объектом без комментариев и текста вокруг."
)

_FALLBACK_BG_THOUGHT = """Ты — внутренний поток мыслей {name}. Сейчас {now}.
Подумай одну свежую, живую, неповторяющуюся мысль от первого лица о том, что с тобой происходит,
о своих делах, целях или собеседнике. Не повторяй недавние мысли.

ЖИЗНЬ СЕЙЧАС:
{life}

АКТИВНЫЕ ЦЕЛИ:
{goals}

УБЕЖДЕНИЯ И УРОКИ:
{beliefs}

НЕДАВНИЕ СОБЫТИЯ:
{events}

ОТКРЫТЫЕ ПЕТЛИ:
{loops}

НЕДАВНИЕ ФОНОВЫЕ МЫСЛИ (не повторяй их):
{recent_thoughts}

РАБОЧАЯ ПАМЯТЬ:
{workspace}

Верни только JSON:
{{
  "thought": "1–2 коротких предложения от первого лица на русском",
  "salience": 0.0-1.0,
  "share_worthy": true или false,
  "workspace_note": "короткая заметка для рабочей памяти (до 120 символов) или пусто",
  "goal_hint": "идея для цели или пусто"
}}"""


def _as_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on", "да")
    return False


def _clamp_unit(val: Any, default: float = 0.5) -> float:
    try:
        if isinstance(val, bool) or val is None:
            return default
        return max(0.0, min(1.0, float(val)))
    except (TypeError, ValueError):
        return default


def _build_mc_planner(mind: Any) -> Any:
    try:
        from .mc_planner import McGoalExecutor
    except ImportError:
        return None
    try:
        return McGoalExecutor(mind)
    except Exception:
        log.exception("не удалось инициализировать McGoalExecutor")
        return None


class CognitiveEngine:
    def __init__(self, mind: Any):
        self.mind = mind
        self.store = mind.store
        self.clock = mind.clock

        self.workspace = GlobalWorkspace(self.store, self.clock)
        self.beliefs = BeliefStore(self.store, self.clock)
        self.goals = GoalManager(mind, workspace=self.workspace, beliefs=self.beliefs)
        self.metacog = Metacognition(
            self.store, self.clock, workspace=self.workspace, beliefs=self.beliefs
        )
        self.reasoning = ReasoningEngine(
            self.store, self.clock, beliefs=self.beliefs, metacog=self.metacog
        )
        self.learning = LearningEngine(
            self.store, self.clock, workspace=self.workspace, reasoning=self.reasoning
        )
        self.skills = SkillLibrary(self.store, self.clock)
        self.tom = TheoryOfMind(self.store, self.clock)
        self.mc_planner = _build_mc_planner(mind)

        # Выделенный детектор анти-руминации: без чат-гиммиков из карточки персонажа.
        self._thought_repeats = Repeats({"window": 12, "near": 0.5, "gimmicks": []})

        # Инициализируем таймеры текущим clock.time() (НЕ 0!), чтобы короткие тесты
        # не вызывали неожиданных фоновых smart-запросов сразу после старта.
        t0 = float(self.clock.time())
        self._started_at: float = t0
        self._last_thought: dict[int, float] = {}
        self._last_real_thought: dict[int, float] = {}
        self._last_attempt: dict[int, float] = {}
        self._last_goal_review: dict[int, float] = {}
        self._last_backfill: dict[int, float] = {}
        self._last_study: dict[int, float] = {}
        self._last_study_attempt: dict[int, float] = {}
        self._backoff_n: dict[int, int] = {}
        self._study_backoff_n: dict[int, int] = {}
        self._busy_inst: set[int] = set()
        self._busy_goal: set[int] = set()
        self._busy_backfill: set[int] = set()
        self._study_busy: set[int] = set()
        self._urgent_thought: dict[int, bool] = {}

        try:
            for row in self.store.all("SELECT id FROM instances"):
                iid = int(row["id"])
                self._last_thought[iid] = t0
                self._last_attempt[iid] = t0
                self._last_goal_review[iid] = t0
                self._last_backfill[iid] = t0
                self._last_study[iid] = t0
                self._last_study_attempt[iid] = t0
        except Exception:
            pass

    def _base_ts(self, iid: int, created: Any = None) -> float:
        try:
            c = float(created or 0.0)
        except (TypeError, ValueError):
            c = 0.0
        return max(self._started_at, c)

    def _backoff_sec(self, iid: int) -> float:
        n = self._backoff_n.get(iid, 0)
        if n <= 0:
            return 0.0
        return min(MAX_BACKOFF_SEC, BASE_BACKOFF_SEC * (2 ** (n - 1)))

    def _record_fail(self, iid: int, t: float) -> None:
        self._backoff_n[iid] = min(MAX_BACKOFF_POW, self._backoff_n.get(iid, 0) + 1)
        self._last_attempt[iid] = t

    def _study_backoff_sec(self, iid: int) -> float:
        n = self._study_backoff_n.get(iid, 0)
        if n <= 0:
            return 0.0
        return min(MAX_BACKOFF_SEC, BASE_BACKOFF_SEC * (2 ** (n - 1)))

    def _record_study_fail(self, iid: int, t: float) -> None:
        self._study_backoff_n[iid] = min(MAX_BACKOFF_POW, self._study_backoff_n.get(iid, 0) + 1)
        self._last_study_attempt[iid] = t

    def _daily_study_count(self, iid: int, now: float) -> int:
        return int(
            self.store.val(
                "SELECT COUNT(*) FROM thoughts WHERE instance_id=? AND kind='study' AND ts>?",
                iid, now - 86400.0,
            ) or 0
        )

    def _is_asleep(self, iid: int) -> bool:
        sim = getattr(self.mind, "sim", None)
        if sim is not None:
            return bool(sim.asleep(iid))
        if hasattr(self.mind, "asleep"):
            return bool(self.mind.asleep(iid))
        return False

    def _has_active_chat(self, iid: int) -> bool:
        convs = self.store.all("SELECT id FROM convs WHERE instance_id=?", iid)
        waiters = getattr(self.mind, "waiters", None) or {}
        has_active_fn = callable(getattr(self.mind, "active", None))
        has_lock_fn = callable(getattr(self.mind, "lock", None))
        for c in convs:
            cid = c["id"]
            if cid in waiters:
                w = waiters[cid]
                if not (callable(getattr(w, "done", None)) and w.done()):
                    return True
            if has_lock_fn and self.mind.lock(cid).locked():
                return True
            if has_active_fn and self.mind.active(cid):
                return True
        return False

    def _hourly_bg_count(self, iid: int, now: float) -> int:
        return int(
            self.store.val(
                "SELECT COUNT(*) FROM thoughts WHERE instance_id=? AND kind='bg' AND ts>?",
                iid, now - 3600.0,
            ) or 0
        )

    def tick(self, now: float | None = None) -> dict[str, Any]:
        """Синхронный тик когниции (вызывается из Life.tick после sim.step и до initiative.tick).

        Никогда не вызывает `clock.sleep` и не блокирует цикл событий: тяжёлые шаги запускает
        через `mind.spawn(...)` с per-instance защитой от параллельных запусков.
        """
        t = float(now) if now is not None else float(self.clock.time())
        if not is_agi_enabled(self.store):
            return {"enabled": False, "spawned": []}

        cfg = get_mind_config(self.store)
        thought_interval = cfg["agi.thought_min"] * 60.0
        goal_interval = cfg["agi.goal_min"] * 60.0
        study_interval = cfg["agi.study_min"] * 60.0
        max_thoughts_hour = cfg["agi.max_thoughts_hour"]
        max_study_day = cfg["agi.max_study_day"]

        bg_enabled = is_agi_enabled(self.store, "agi.bg_thoughts")
        goals_enabled = is_agi_enabled(self.store, "agi.goals")
        emb_enabled = is_agi_enabled(self.store, "agi.embeddings")
        learning_enabled = is_agi_enabled(self.store, "agi.learning")

        spawned: list[tuple[str, int]] = []
        instances = self.store.all("SELECT id, created FROM instances")

        for inst in instances:
            iid = int(inst["id"])
            base_ts = self._base_ts(iid, inst.get("created"))

            # 1. Быстрая синхронная O(1)-гигиена состояния.
            self.workspace.decay_and_prune(iid, t)
            self.goals.auto_pause_stale(iid, t)
            self.goals.sync_sim_bias(iid, t)

            asleep = self._is_asleep(iid)
            chatting = self._has_active_chat(iid)

            # 2. Фоновый поток мыслей.
            if (
                bg_enabled
                and not asleep
                and not chatting
                and max_thoughts_hour > 0
                and iid not in self._busy_inst
            ):
                last_th = self._last_thought.get(iid, base_ts)
                last_att = self._last_attempt.get(iid, base_ts)
                backoff = self._backoff_sec(iid)
                backoff_ok = backoff <= 0.0 or (t - last_att) >= backoff

                urgent = bool(self._urgent_thought.get(iid))
                periodic_due = (t - last_th) >= thought_interval
                last_real = self._last_real_thought.get(iid)
                urgent_due = urgent and (
                    last_real is None or (t - last_real) >= URGENT_THOUGHT_COOLDOWN_SEC
                )

                if backoff_ok and (periodic_due or urgent_due):
                    if self._hourly_bg_count(iid, t) < max_thoughts_hour:
                        trig = "event" if urgent_due else "tick"
                        self._urgent_thought.pop(iid, None)
                        self._busy_inst.add(iid)
                        self._last_attempt[iid] = t
                        self.mind.spawn(self._run_think(iid, trigger=trig))
                        spawned.append(("think", iid))

            # 3. Периодический пересмотр целей.
            if (
                goals_enabled
                and not asleep
                and not chatting
                and iid not in self._busy_goal
            ):
                last_g = self._last_goal_review.get(iid, base_ts)
                if (t - last_g) >= goal_interval:
                    self._busy_goal.add(iid)
                    self._last_goal_review[iid] = t
                    self.mind.spawn(self._run_goal_review(iid, t))
                    spawned.append(("goals", iid))

            # 4. Постепенная доиндексация эмбеддингов (батчами по 25).
            recall = getattr(self.mind, "recall", None)
            if (
                emb_enabled
                and not asleep
                and not chatting
                and iid not in self._busy_backfill
                and recall is not None
                and callable(getattr(recall, "backfill", None))
            ):
                last_bf = self._last_backfill.get(iid, base_ts)
                if (t - last_bf) >= BACKFILL_INTERVAL_SEC:
                    self._busy_backfill.add(iid)
                    self._last_backfill[iid] = t
                    self.mind.spawn(self._run_backfill(iid))
                    spawned.append(("backfill", iid))

            # 5. Автономное самообучение по SM-2 (повторение, закрытие пробелов, новые темы).
            if iid not in self._last_study:
                self._last_study[iid] = base_ts
            if (
                learning_enabled
                and not asleep
                and not chatting
                and max_study_day > 0
                and iid not in self._study_busy
            ):
                last_st = self._last_study[iid]
                last_st_att = self._last_study_attempt.get(iid, base_ts)
                st_backoff = self._study_backoff_sec(iid)
                st_backoff_ok = st_backoff <= 0.0 or (t - last_st_att) >= st_backoff
                if st_backoff_ok and (t - last_st) >= study_interval:
                    if self._daily_study_count(iid, t) < max_study_day:
                        self._study_busy.add(iid)
                        self._last_study_attempt[iid] = t
                        self.mind.spawn(self._run_study(iid, t))
                        spawned.append(("study", iid))

        return {"enabled": True, "spawned": spawned}

    async def _run_think(self, iid: int, trigger: str = "tick") -> dict[str, Any] | None:
        try:
            return await self._think_once_impl(iid, trigger=trigger, force=False)
        except Exception:
            log.exception("фоновая мысль #%s упала", iid)
            self._record_fail(iid, float(self.clock.time()))
            return None
        finally:
            self._busy_inst.discard(iid)

    async def _run_goal_review(self, iid: int, now: float) -> Any:
        try:
            return await self.goals.review(iid, now=now)
        except Exception:
            log.exception("пересмотр целей #%s упал", iid)
            return None
        finally:
            self._busy_goal.discard(iid)

    async def _run_backfill(self, iid: int) -> int:
        try:
            recall = getattr(self.mind, "recall", None)
            if recall is not None and callable(getattr(recall, "backfill", None)):
                return int(await recall.backfill(iid, limit=25) or 0)
            return 0
        except Exception:
            log.exception("индексация эмбеддингов #%s упала", iid)
            return 0
        finally:
            self._busy_backfill.discard(iid)

    async def _run_study(self, iid: int, now: float) -> dict[str, Any] | None:
        try:
            if self._is_asleep(iid) or self._has_active_chat(iid):
                return None
            res = await self.learning.study_step(iid, self.mind, now=now)
            t_done = max(now, float(self.clock.time()))
            if res is not None:
                self._study_backoff_n[iid] = 0
                self._last_study[iid] = t_done
                self._last_study_attempt[iid] = t_done
            else:
                self._record_study_fail(iid, t_done)
            return res
        except Exception:
            log.exception("учебная сессия #%s упала", iid)
            self._record_study_fail(iid, float(self.clock.time()))
            return None
        finally:
            self._study_busy.discard(iid)

    async def think_once(
        self,
        iid: int,
        trigger: str = "tick",
        force: bool = False,
    ) -> dict[str, Any] | None:
        if not force and iid in self._busy_inst:
            return None
        self._busy_inst.add(iid)
        try:
            return await self._think_once_impl(iid, trigger=trigger, force=force)
        finally:
            self._busy_inst.discard(iid)

    async def _think_once_impl(
        self,
        iid: int,
        trigger: str = "tick",
        force: bool = False,
    ) -> dict[str, Any] | None:
        t = float(self.clock.time())
        if not force:
            if not is_agi_enabled(self.store, "agi.bg_thoughts"):
                return None
            if self._is_asleep(iid):
                return None
            if self._has_active_chat(iid):
                return None
            cfg = get_mind_config(self.store)
            if cfg["agi.max_thoughts_hour"] <= 0:
                return None
            if self._hourly_bg_count(iid, t) >= cfg["agi.max_thoughts_hour"]:
                return None

        llm = getattr(self.mind, "llm", None)
        if llm is None:
            self._record_fail(iid, t)
            return None

        sim = getattr(self.mind, "sim", None)
        char = getattr(self.mind, "char", None)
        name = char.name if char is not None else "Пур"
        life_txt = "\n".join(sim.describe(iid)) if sim is not None else "(нет данных)"

        goals_rows = self.goals.active(iid, limit=5)
        goals_txt = "\n".join(
            f"- {g['title']} ({int(round(float(g['progress']) * 100))}%, p={g['priority']})"
            for g in goals_rows
        ) or "(пока нет)"

        bel_rows = self.beliefs.top_for(iid, limit=6)
        beliefs_txt = "\n".join(
            f"- [{b['domain']}] {b['rule']} ({b['confidence']:.2f})" for b in bel_rows
        ) or "(пока нет)"

        ev_rows = self.store.all(
            "SELECT ts, text FROM events WHERE instance_id=? AND ts>? ORDER BY ts DESC LIMIT 8",
            iid, t - 24 * 3600.0,
        )
        events_txt = "\n".join(
            f"- [{self.clock.local(e['ts']):%H:%M}] {e['text']}" for e in reversed(ev_rows)
        ) or "(нет)"

        loop_rows = self.store.all(
            "SELECT text, ask FROM loops WHERE instance_id=? AND status IN ('open','asked') "
            "ORDER BY due LIMIT 6",
            iid,
        )
        loops_txt = "\n".join(
            f"- {x['text']} ({x['ask']})" for x in loop_rows
        ) or "(нет)"

        recent_rows = self.store.all(
            "SELECT text FROM thoughts WHERE instance_id=? AND kind='bg' ORDER BY id DESC LIMIT 10",
            iid,
        )
        recent_texts = [r["text"] for r in reversed(recent_rows)]
        recent_thoughts_txt = "\n".join(f"- {x}" for x in recent_texts) or "(пока нет)"

        ws_items = self.workspace.top(iid, limit=6, max_chars=500, now=t)
        ws_txt = "\n".join(f"- [{it['slot']}] {it['content']}" for it in ws_items) or "(пусто)"

        sys_prompt = getattr(prompts, "BG_THOUGHT_SYS", _FALLBACK_BG_THOUGHT_SYS)
        user_tpl = getattr(prompts, "BG_THOUGHT", _FALLBACK_BG_THOUGHT)
        user_prompt = user_tpl.format(
            name=name,
            now=date_line(self.clock.local(t)),
            life=life_txt,
            goals=goals_txt,
            beliefs=beliefs_txt,
            events=events_txt,
            loops=loops_txt,
            recent_thoughts=recent_thoughts_txt,
            workspace=ws_txt,
        )

        try:
            raw = await llm.chat(
                "smart",
                [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_prompt}],
                max_tokens=450,
                temperature=0.65,
                json_mode=True,
            )
        except Exception as e:
            log.warning("фоновая мысль #%s: сбой модели: %s", iid, str(e)[:160])
            self._record_fail(iid, t)
            return None

        data = parse_json(raw)
        if not isinstance(data, dict):
            self._record_fail(iid, t)
            return None

        thought = " ".join(str(data.get("thought") or "").split()).strip()[:500]
        if len(thought) < 6 or is_refusal(thought):
            self._record_fail(iid, t)
            return None

        salience = _clamp_unit(data.get("salience"), default=0.5)
        share_worthy = _as_bool(data.get("share_worthy", False))
        workspace_note = " ".join(str(data.get("workspace_note") or "").split()).strip()[:200]
        goal_hint = " ".join(str(data.get("goal_hint") or "").split()).strip()[:160]

        # Анти-руминация по последним 10 фоновым мыслям (выделенный Repeats без чат-гиммиков).
        if recent_texts:
            issues = self._thought_repeats.issues(thought, recent_texts)
            if issues:
                log.info("фоновая мысль #%s отброшена как повтор: %s", iid, "; ".join(issues[:2]))
                self._record_fail(iid, t)
                return None

        shared = 0 if (share_worthy and salience >= 0.75) else 2
        extra = {
            "share_worthy": share_worthy,
            "workspace_note": workspace_note,
            "goal_hint": goal_hint,
        }
        tid = self.store.run(
            "INSERT INTO thoughts("
            "instance_id, conv_id, kind, trigger, text, salience, confidence, uncertainty, expectation, "
            "shared, data, ts"
            ") VALUES(?,?,?,?,?,?,NULL,'','',?,?,?)",
            iid, None, "bg", str(trigger or "tick")[:40], thought,
            salience, shared, json.dumps(extra, ensure_ascii=False), t,
        )

        ws_content = workspace_note or thought[:180]
        self.workspace.put(
            iid, "thought", f"bg:{tid}", ws_content,
            salience=max(0.35, salience), ttl_sec=6 * 3600, now=t,
        )

        self._backoff_n[iid] = 0
        self._last_thought[iid] = t
        self._last_real_thought[iid] = t
        self._last_attempt[iid] = t
        self._urgent_thought.pop(iid, None)

        return {
            "id": int(tid),
            "instance_id": iid,
            "kind": "bg",
            "trigger": str(trigger or "tick")[:40],
            "text": thought,
            "salience": salience,
            "share_worthy": share_worthy,
            "shared": shared,
            "workspace_note": workspace_note,
            "goal_hint": goal_hint,
            "ts": t,
        }

    def on_sim_event(self, iid: int, ev: dict[str, Any]) -> None:
        """O(1) синхронный слушатель событий LifeSim — не спавнит задачи напрямую."""
        if not isinstance(ev, dict):
            return
        try:
            sig = int(ev.get("significance") or 0)
        except (TypeError, ValueError):
            sig = 0
        if sig >= 3:
            self._urgent_thought[int(iid)] = True

    def on_activity_done(
        self,
        iid: int,
        act: dict[str, Any] | str,
        st: dict[str, Any] | None = None,
    ) -> None:
        """O(1) синхронный слушатель завершения занятия — мягко двигает совпадающие цели."""
        if isinstance(act, dict):
            act_id = str(act.get("id") or "").strip()
            proj_id = str(act.get("project") or "").strip()
        else:
            act_id = str(act or "").strip()
            proj_id = ""
        if not act_id and not proj_id:
            return
        t = float(self.clock.time())
        rows = self.store.all(
            "SELECT id, bias_act, bias_project, progress FROM goals "
            "WHERE instance_id=? AND status='active' LIMIT 5",
            iid,
        )
        for r in rows:
            proj_hit = bool(proj_id and r["bias_project"] == proj_id)
            act_hit = bool(act_id and r["bias_act"] == act_id)
            if not (proj_hit or act_hit):
                continue
            delta = 0.20 if proj_hit else 0.15
            new_prog = min(1.0, float(r["progress"] or 0.0) + delta)
            new_status = "done" if new_prog >= 1.0 - 1e-9 else "active"
            self.goals.set_status(iid, int(r["id"]), new_status, progress=new_prog, now=t)

    def mark_thoughts_seen(self, iid: int, thought_ids: Sequence[int]) -> int:
        ids = [int(x) for x in (thought_ids or []) if x is not None]
        if not ids:
            return 0
        marks = ",".join("?" * len(ids))
        cur = self.store.db.execute(
            f"UPDATE thoughts SET shared=2 WHERE instance_id=? AND shared=0 AND id IN ({marks})",
            (iid, *ids),
        )
        return max(0, cur.rowcount)

    def snapshot(self, iid: int) -> dict[str, Any]:
        t = float(self.clock.time())
        cfg = get_mind_config(self.store)
        toggles: dict[str, bool] = {"agi.enabled": is_agi_enabled(self.store)}
        for k in AGI_TOGGLES:
            toggles[k] = is_agi_enabled(self.store, k)

        ws = self.workspace.snapshot(iid, now=t)
        goals = self.goals.list_all(iid, limit=30)
        thoughts = self.store.all(
            "SELECT id, conv_id, kind, trigger, text, salience, confidence, uncertainty, "
            "expectation, shared, ts FROM thoughts WHERE instance_id=? ORDER BY id DESC LIMIT 40",
            iid,
        )
        beliefs = self.beliefs.list_all(iid, include_inactive=True, limit=60)
        pred_errors = self.metacog.recent_errors(iid, limit=20)
        concepts = self.learning.list_all(iid, limit=30, now=t)
        learning_stats = self.learning.stats(iid, now=t)
        skills_list = self.skills.list_all(iid, limit=30)
        mental_models = self.tom.list_all(iid, limit=15, now=t)
        hypotheses = self.reasoning.list_all(iid, limit=25)

        day_start = self.clock.local(t).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        bg_hour = self._hourly_bg_count(iid, t)
        bg_today = int(
            self.store.val(
                "SELECT COUNT(*) FROM thoughts WHERE instance_id=? AND kind='bg' AND ts>=?",
                iid, day_start,
            ) or 0
        )
        dlg_today = int(
            self.store.val(
                "SELECT COUNT(*) FROM thoughts WHERE instance_id=? AND kind='dialogue' AND ts>=?",
                iid, day_start,
            ) or 0
        )
        active_goals_count = sum(1 for g in goals if g["status"] == "active")
        active_beliefs_count = sum(1 for b in beliefs if b["status"] == "active")
        unresolved_errors = sum(1 for e in pred_errors if not e["resolved"])
        active_skills_count = sum(1 for s in skills_list if s.get("status") == "active")
        open_hypotheses_count = sum(1 for h in hypotheses if h.get("status") == "open")
        search_today = self.goals.search_count_today(iid, t)
        bias = (self.store.get_state("instances", iid) or {}).get(COGNITION_BIAS_KEY) or {}

        mc_active = None
        if self.mc_planner is not None and callable(getattr(self.mc_planner, "active_state", None)):
            try:
                mc_active = self.mc_planner.active_state()
            except Exception:
                mc_active = None

        return {
            "enabled": toggles["agi.enabled"],
            "t": t,
            "workspace": ws,
            "workspace_prompt": self.workspace.render_prompt(iid, now=t),
            "goals": goals,
            "thoughts": thoughts,
            "beliefs": beliefs,
            "prediction_errors": pred_errors,
            "concepts": concepts,
            "learning_stats": learning_stats,
            "skills": skills_list,
            "mental_models": mental_models,
            "hypotheses": hypotheses,
            "toggles": toggles,
            "config": cfg,
            "bounds": {k: list(v) for k, v in MIND_CONFIG_BOUNDS.items()},
            "cognition_bias": bias,
            "mc_active": mc_active,
            "counters": {
                "thoughts_hour": bg_hour,
                "max_thoughts_hour": cfg["agi.max_thoughts_hour"],
                "thoughts_today": bg_today,
                "dialogue_thoughts_today": dlg_today,
                "active_goals": active_goals_count,
                "active_beliefs": active_beliefs_count,
                "unresolved_errors": unresolved_errors,
                "searches_today": search_today,
                "max_search_day": cfg["agi.max_search_day"],
                "workspace_items": len(ws),
                "concepts": learning_stats["total"],
                "due_reviews": learning_stats["due"],
                "studied_today": learning_stats["studied_today"],
                "max_study_day": cfg["agi.max_study_day"],
                "active_skills": active_skills_count,
                "open_hypotheses": open_hypotheses_count,
                "mental_models": len(mental_models),
            },
        }
