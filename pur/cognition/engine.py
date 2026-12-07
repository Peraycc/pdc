"""CognitiveEngine: фасад когнитивной архитектуры PUR («Разум Пур»).

Агрегирует `GlobalWorkspace`, `BeliefStore`, `GoalManager`, `Metacognition`, `LearningEngine`,
`SkillLibrary`, `TheoryOfMind`, `ReasoningEngine`, `CounterfactualSimulator`, `AffectiveMemory`,
`NarrativeIdentity`, `EpistemicVigilance`, `CreativeStudio`, `SafeSandbox`, `SocialGraph`,
`DynamicContextRouter`, `SelfDiagnostics`, `CognitiveEventBus`, `System2Deliberator`,
`DeepResearcher`, `ProspectiveMemory`, `StyleCalibrator`, `DocumentIngestor`,
`ObsidianVaultSync`, `ToolRegistry` и опциональный `McGoalExecutor`. Обеспечивает
реактивные цепочки между слоями через шину событий, фоновый поток мыслей (`smart`),
анти-руминацию через выделенный `Repeats` без чат-гиммиков, контроль почасового бюджета по
SQLite, адаптивное масштабирование фоновых интервалов по `SelfDiagnostics.current_budget_scale`,
автономное самообучение по SM-2, творческие мини-проекты, сон/чат-ворота, O(1) слушатели
событий симуляции и полную сводку `snapshot(iid)` для Пульта и `/mind`.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Any

from .. import config, prompts
from ..memory import is_refusal
from ..repeats import Repeats, content as content_stems, norm as norm_text
from ..textutil import date_line, parse_json
from .affect import AffectiveMemory
from .beliefs import BeliefStore
from .calibration import StyleCalibrator
from .context_router import DynamicContextRouter
from .contracts import (
    _FALSY_STRINGS,
    _MIND_CONFIG_ATTRS,
    _TOGGLE_CONFIG_ATTRS,
    AGI_TOGGLES,
    COGNITION_BIAS_KEY,
    MIND_CONFIG_BOUNDS,
    clamp_mind_config,
    get_mind_config,
    is_agi_enabled,
)
from .counterfactual import CounterfactualSimulator
from .creativity import CreativeStudio
from .deliberation import System2Deliberator
from .diagnostics import SelfDiagnostics
from .epistemic import EpistemicVigilance
from .event_bus import CognitiveEventBus
from .goals import GoalManager
from .ingestion import DocumentIngestor
from .learning import LearningEngine
from .metacog import Metacognition
from .narrative import NarrativeIdentity
from .prospective import ProspectiveMemory
from .reasoning import ReasoningEngine
from .research import DeepResearcher
from .sandbox import SafeSandbox
from .skills_lib import SkillLibrary
from .social_graph import SocialGraph
from .tom import TheoryOfMind
from .tool_registry import ToolRegistry
from .vault import ObsidianVaultSync
from .workspace import GlobalWorkspace

log = logging.getLogger("cognition.engine")

BACKFILL_INTERVAL_SEC = 10 * 60.0
MAINT_INTERVAL_SEC = 5 * 60.0
DECAY_INTERVAL_SEC = 6 * 3600.0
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
        self.counterfactual = CounterfactualSimulator(
            self.store, self.clock, beliefs=self.beliefs, metacog=self.metacog
        )
        self.affect = AffectiveMemory(self.store, self.clock)
        self.narrative = NarrativeIdentity(self.store, self.clock)
        self.epistemic = EpistemicVigilance(self.store, self.clock)
        self.creative = CreativeStudio(self.store, self.clock, workspace=self.workspace)
        self.sandbox = SafeSandbox()
        self.social = SocialGraph(self.store, self.clock, ident=getattr(mind, "ident", None))
        self.router = DynamicContextRouter()
        self.diagnostics = SelfDiagnostics(self.store, self.clock)
        self.event_bus = CognitiveEventBus(self.store, self.clock)
        self.deliberation = System2Deliberator(self.store, self.clock)
        self.research = DeepResearcher(
            self.store,
            self.clock,
            workspace=self.workspace,
            learning=self.learning,
            epistemic=self.epistemic,
            event_bus=self.event_bus,
        )
        self.prospective = ProspectiveMemory(self.store, self.clock)
        self.calibration = StyleCalibrator(self.store, self.clock, event_bus=self.event_bus)
        self.ingestion = DocumentIngestor(
            self.store,
            self.clock,
            learning=self.learning,
            epistemic=self.epistemic,
            sandbox=self.sandbox,
            event_bus=self.event_bus,
        )
        self.vault = ObsidianVaultSync(self.store, self.clock)
        self.tools = ToolRegistry(self.store, self.clock, mind=mind, event_bus=self.event_bus)
        self.tools.register_builtin_tools(mind)
        self.mc_planner = _build_mc_planner(mind)
        self._wire_event_bus()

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
        self._last_creative: dict[int, float] = {}
        self._last_creative_attempt: dict[int, float] = {}
        self._last_decay: dict[int, float] = {}
        self._last_maint: dict[int, float] = {}
        self._budget_scale_cache: dict[int, float] = {}
        self._backoff_n: dict[int, int] = {}
        self._study_backoff_n: dict[int, int] = {}
        self._creative_backoff_n: dict[int, int] = {}
        self._busy_inst: set[int] = set()
        self._busy_goal: set[int] = set()
        self._busy_backfill: set[int] = set()
        self._study_busy: set[int] = set()
        self._creative_busy: set[int] = set()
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
                self._last_creative[iid] = t0
                self._last_creative_attempt[iid] = t0
                self._last_decay[iid] = t0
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

    def _creative_backoff_sec(self, iid: int) -> float:
        n = self._creative_backoff_n.get(iid, 0)
        if n <= 0:
            return 0.0
        return min(MAX_BACKOFF_SEC, BASE_BACKOFF_SEC * (2 ** (n - 1)))

    def _record_creative_fail(self, iid: int, t: float) -> None:
        self._creative_backoff_n[iid] = min(MAX_BACKOFF_POW, self._creative_backoff_n.get(iid, 0) + 1)
        self._last_creative_attempt[iid] = t

    def _daily_study_count(self, iid: int, now: float) -> int:
        return int(
            self.store.val(
                "SELECT COUNT(*) FROM thoughts WHERE instance_id=? AND kind='study' AND ts>?",
                iid, now - 86400.0,
            ) or 0
        )

    def _read_agi_state(self) -> tuple[bool, dict[str, int], dict[str, bool]]:
        """Одним SQL-запросом прочитать `agi.*` настройки и тумблеры для тика."""
        master = getattr(config, "AGI_ENABLED", True)
        if isinstance(master, str):
            if master.strip().lower() in _FALSY_STRINGS:
                return False, {}, {}
        elif not master:
            return False, {}, {}

        rows = self.store.all("SELECT key, value FROM settings WHERE key LIKE 'agi.%'")
        raw_map: dict[str, str] = {}
        for r in rows:
            v = r["value"]
            if v not in (None, ""):
                raw_map[str(r["key"])] = str(v)

        master_setting = raw_map.get("agi.enabled")
        if master_setting is not None and master_setting.strip().lower() in _FALSY_STRINGS:
            return False, {}, {}

        cfg: dict[str, int] = {}
        for key, attr in _MIND_CONFIG_ATTRS.items():
            raw: Any = raw_map.get(key)
            if raw is None:
                raw = getattr(config, attr)
            cfg[key] = clamp_mind_config(key, raw)

        toggles: dict[str, bool] = {}
        for key in (
            "agi.bg_thoughts",
            "agi.goals",
            "agi.embeddings",
            "agi.learning",
            "agi.creative",
            "agi.auto_budget",
        ):
            raw_t = raw_map.get(key)
            if raw_t is not None:
                toggles[key] = raw_t.strip().lower() not in _FALSY_STRINGS
            else:
                cfg_attr = _TOGGLE_CONFIG_ATTRS.get(key)
                if cfg_attr is not None:
                    val = getattr(config, cfg_attr, True)
                    toggles[key] = (
                        val.strip().lower() not in _FALSY_STRINGS
                        if isinstance(val, str)
                        else bool(val)
                    )
                else:
                    toggles[key] = True

        return True, cfg, toggles

    def _is_asleep(self, iid: int, now: float | None = None) -> bool:
        sim = getattr(self.mind, "sim", None)
        if sim is not None:
            sim_dict = getattr(sim, "__dict__", None) or {}
            t = float(now) if now is not None else float(self.clock.time())
            if "asleep" in sim_dict:
                return bool(sim.asleep(iid))
            if (
                type(sim).__name__ == "LifeSim"
                and "get" not in sim_dict
            ):
                try:
                    row = self.store.one(
                        "SELECT "
                        "CASE WHEN state IS NOT NULL AND json_valid(state) "
                        "THEN json_extract(state, '$.life.act.id') END AS act_id, "
                        "CASE WHEN state IS NOT NULL AND json_valid(state) "
                        "THEN json_extract(state, '$.life.timeline[#-1]') END AS last_tl "
                        "FROM instances WHERE id=?",
                        iid,
                    )
                    if row is not None and (row["act_id"] is not None or row["last_tl"] is not None):
                        if row["act_id"] == "sleep":
                            return True
                        raw_tl = row["last_tl"]
                        if isinstance(raw_tl, str) and raw_tl:
                            try:
                                last = json.loads(raw_tl)
                            except ValueError:
                                last = None
                        else:
                            last = raw_tl
                        if (
                            isinstance(last, list)
                            and len(last) >= 3
                            and last[2] == "sleep"
                            and float(last[0]) <= t < float(last[1]) + 2.0
                        ):
                            return True
                        return False
                except Exception:
                    pass
            if bool(sim.asleep(iid)):
                return True
            get_fn = getattr(sim, "get", None)
            if callable(get_fn):
                try:
                    st = get_fn(iid)
                    if isinstance(st, dict):
                        if (st.get("act") or {}).get("id") == "sleep":
                            return True
                        tl = st.get("timeline") or []
                        if tl:
                            last = tl[-1]
                            if (
                                len(last) >= 3
                                and last[2] == "sleep"
                                and float(last[0]) <= t < float(last[1]) + 2.0
                            ):
                                return True
                except Exception:
                    pass
            return False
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
        enabled, cfg, toggles = self._read_agi_state()
        if not enabled:
            return {"enabled": False, "spawned": []}

        thought_interval = cfg["agi.thought_min"] * 60.0
        goal_interval = cfg["agi.goal_min"] * 60.0
        study_interval = cfg["agi.study_min"] * 60.0
        creative_interval = cfg["agi.creative_min"] * 60.0
        max_thoughts_hour = cfg["agi.max_thoughts_hour"]
        max_study_day = cfg["agi.max_study_day"]
        max_creative_day = cfg["agi.max_creative_day"]

        bg_enabled = toggles["agi.bg_thoughts"]
        goals_enabled = toggles["agi.goals"]
        emb_enabled = toggles["agi.embeddings"]
        learning_enabled = toggles["agi.learning"]
        creative_enabled = toggles["agi.creative"]
        auto_budget_enabled = toggles["agi.auto_budget"]

        spawned: list[tuple[str, int]] = []
        instances = self.store.all("SELECT id, created FROM instances")
        recall = getattr(self.mind, "recall", None)
        recall_ready = recall is not None and callable(getattr(recall, "backfill", None))

        for inst in instances:
            iid = int(inst["id"])
            base_ts = self._base_ts(iid, inst.get("created"))

            # 1. Периодическая гигиена состояния и масштабирование бюджета (не чаще раза в 5 сим-минут,
            # но обязательно на первом тике для инстанса).
            last_m = self._last_maint.get(iid)
            maint_due = last_m is None or (t - last_m) >= MAINT_INTERVAL_SEC or t < last_m
            if maint_due:
                self._last_maint[iid] = t
                self.workspace.decay_and_prune(iid, t)
                self.goals.auto_pause_stale(iid, t)
                self.goals.sync_sim_bias(iid, t)

            # Авто-масштабирование бюджета фоновых вызовов (#12): при сбоях/503 интервалы растут в 1/scale раз.
            if not auto_budget_enabled:
                scale = 1.0
            else:
                if maint_due or iid not in self._budget_scale_cache:
                    try:
                        raw_scale = float(self.diagnostics.current_budget_scale(iid))
                    except Exception:
                        raw_scale = 1.0
                    self._budget_scale_cache[iid] = max(0.25, min(1.0, raw_scale))
                scale = self._budget_scale_cache[iid]
            inv_scale = 1.0 / scale
            eff_thought_interval = thought_interval * inv_scale
            eff_goal_interval = goal_interval * inv_scale
            eff_study_interval = study_interval * inv_scale
            eff_creative_interval = creative_interval * inv_scale

            # Периодическое O(1)-затухание аффективной памяти и интересов (раз в 6 ч сим-времени).
            if iid not in self._last_decay:
                self._last_decay[iid] = base_ts
            if (t - self._last_decay[iid]) >= DECAY_INTERVAL_SEC:
                self._last_decay[iid] = t
                try:
                    self.affect.decay(iid, t)
                except Exception:
                    log.exception("затухание аффективной памяти #%s упало", iid)
                try:
                    self.narrative.decay_interests(iid, t)
                except Exception:
                    log.exception("затухание интересов #%s упало", iid)

            # Инициализация таймеров для новых инстансов (без DB/JSON-нагрузки).
            if iid not in self._last_study:
                self._last_study[iid] = base_ts
            if iid not in self._last_creative:
                self._last_creative[iid] = base_ts

            # Дешёвые in-memory проверки расписания: сон и активный чат читаем лениво,
            # только если хотя бы одна фоновая задача готова к запуску.
            bg_due = False
            bg_trig = "tick"
            if bg_enabled and max_thoughts_hour > 0 and iid not in self._busy_inst:
                last_th = self._last_thought.get(iid, base_ts)
                last_att = self._last_attempt.get(iid, base_ts)
                backoff = self._backoff_sec(iid)
                backoff_ok = backoff <= 0.0 or (t - last_att) >= backoff
                urgent = bool(self._urgent_thought.get(iid))
                periodic_due = (t - last_th) >= eff_thought_interval
                last_real = self._last_real_thought.get(iid)
                urgent_due = urgent and (
                    last_real is None or (t - last_real) >= URGENT_THOUGHT_COOLDOWN_SEC
                )
                if backoff_ok and (periodic_due or urgent_due):
                    bg_due = True
                    bg_trig = "event" if urgent_due else "tick"

            goal_due = (
                goals_enabled
                and iid not in self._busy_goal
                and (t - self._last_goal_review.get(iid, base_ts)) >= eff_goal_interval
            )

            backfill_due = (
                emb_enabled
                and recall_ready
                and iid not in self._busy_backfill
                and (t - self._last_backfill.get(iid, base_ts)) >= BACKFILL_INTERVAL_SEC
            )

            study_due = False
            if learning_enabled and max_study_day > 0 and iid not in self._study_busy:
                last_st = self._last_study[iid]
                last_st_att = self._last_study_attempt.get(iid, base_ts)
                st_backoff = self._study_backoff_sec(iid)
                st_backoff_ok = st_backoff <= 0.0 or (t - last_st_att) >= st_backoff
                if st_backoff_ok and (t - last_st) >= eff_study_interval:
                    study_due = True

            creative_due = False
            if creative_enabled and max_creative_day > 0 and iid not in self._creative_busy:
                last_cr = self._last_creative[iid]
                last_cr_att = self._last_creative_attempt.get(iid, base_ts)
                cr_backoff = self._creative_backoff_sec(iid)
                cr_backoff_ok = cr_backoff <= 0.0 or (t - last_cr_att) >= cr_backoff
                if cr_backoff_ok and (t - last_cr) >= eff_creative_interval:
                    creative_due = True

            if not (bg_due or goal_due or backfill_due or study_due or creative_due):
                continue

            if self._is_asleep(iid, t) or self._has_active_chat(iid):
                continue

            # 2. Фоновый поток мыслей.
            if bg_due and self._hourly_bg_count(iid, t) < max_thoughts_hour:
                self._urgent_thought.pop(iid, None)
                self._busy_inst.add(iid)
                self._last_attempt[iid] = t
                self.mind.spawn(self._run_think(iid, trigger=bg_trig))
                spawned.append(("think", iid))

            # 3. Периодический пересмотр целей.
            if goal_due:
                self._busy_goal.add(iid)
                self._last_goal_review[iid] = t
                self.mind.spawn(self._run_goal_review(iid, t))
                spawned.append(("goals", iid))

            # 4. Постепенная доиндексация эмбеддингов (батчами по 25).
            if backfill_due:
                self._busy_backfill.add(iid)
                self._last_backfill[iid] = t
                self.mind.spawn(self._run_backfill(iid))
                spawned.append(("backfill", iid))

            # 5. Автономное самообучение по SM-2 (повторение, закрытие пробелов, новые темы).
            if study_due and self._daily_study_count(iid, t) < max_study_day:
                self._study_busy.add(iid)
                self._last_study_attempt[iid] = t
                self.mind.spawn(self._run_study(iid, t))
                spawned.append(("study", iid))

            # 6. Автономные творческие мини-проекты.
            if creative_due and self.creative.creative_count_today(iid, t) < max_creative_day:
                self._creative_busy.add(iid)
                self._last_creative_attempt[iid] = t
                self.mind.spawn(self._run_creative(iid, t))
                spawned.append(("creative", iid))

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
            t_cur = float(self.clock.time())
            if self._is_asleep(iid, now) or self._is_asleep(iid, t_cur) or self._has_active_chat(iid):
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

    async def _run_creative(self, iid: int, now: float) -> dict[str, Any] | None:
        try:
            t_cur = float(self.clock.time())
            if self._is_asleep(iid, now) or self._is_asleep(iid, t_cur) or self._has_active_chat(iid):
                return None
            res = await self.creative.advance_project(iid, self.mind, now=now)
            t_done = max(now, float(self.clock.time()))
            if res is not None:
                self._creative_backoff_n[iid] = 0
                self._last_creative[iid] = t_done
                self._last_creative_attempt[iid] = t_done
                if res.get("finished"):
                    try:
                        self.event_bus.emit(
                            iid,
                            "creative_done",
                            {
                                "project_id": res.get("id"),
                                "title": res.get("title") or "",
                                "kind": res.get("kind") or "note",
                                "inspiration": res.get("inspiration") or "",
                            },
                            source="creative",
                            now=t_done,
                        )
                    except Exception:
                        log.debug("не удалось отправить событие creative_done", exc_info=True)
            else:
                self._record_creative_fail(iid, t_done)
            return res
        except Exception:
            log.exception("творческий шаг #%s упал", iid)
            self._record_creative_fail(iid, float(self.clock.time()))
            return None
        finally:
            self._creative_busy.discard(iid)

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
            if self._is_asleep(iid, t):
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

        # Повторная проверка сна прямо перед записью (защита от гонки во время await llm.chat).
        t_now = float(self.clock.time())
        if not force and (self._is_asleep(iid, t) or (t_now != t and self._is_asleep(iid, t_now))):
            return None
        t_rec = t_now if t_now > t else t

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
            salience, shared, json.dumps(extra, ensure_ascii=False), t_rec,
        )

        ws_content = workspace_note or thought[:180]
        self.workspace.put(
            iid, "thought", f"bg:{tid}", ws_content,
            salience=max(0.35, salience), ttl_sec=6 * 3600, now=t_rec,
        )

        self._backoff_n[iid] = 0
        self._last_thought[iid] = t_rec
        self._last_real_thought[iid] = t_rec
        self._last_attempt[iid] = t_rec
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
            "ts": t_rec,
        }

    def _wire_event_bus(self) -> None:
        """Подписать реальные кросс-модульные цепочки реакций на `CognitiveEventBus`."""

        def _on_concept_corrected(event: dict[str, Any]) -> bool:
            iid = int(event["instance_id"])
            payload = event.get("payload") or {}
            ts = float(event.get("ts") or self.clock.time())
            topic = " ".join(str(payload.get("topic") or payload.get("name") or "").split()).strip()[:120]
            misconception = " ".join(str(payload.get("misconception") or "").split()).strip()[:220]
            correction = " ".join(str(payload.get("correction") or "").split()).strip()[:260]
            domain = str(payload.get("domain") or "general").strip().lower()[:32] or "general"
            raw_cid = payload.get("concept_id")
            concept_id = int(raw_cid) if isinstance(raw_cid, int) and not isinstance(raw_cid, bool) else None
            if not topic and not correction:
                return False

            # 1. Мягко ослабить совпадающее активное убеждение в BeliefStore (если есть).
            try:
                active_beliefs = self.beliefs.top_for(iid, limit=20)
                t_norm = norm_text(topic) if topic else ""
                m_stems = set(content_stems(f"{topic} {misconception}"))
                best_b = None
                best_score = 0
                for b in active_beliefs:
                    rule_txt = str(b.get("rule") or "")
                    r_norm = norm_text(rule_txt)
                    r_stems = set(content_stems(rule_txt))
                    score = len(m_stems & r_stems)
                    if t_norm and len(t_norm) >= 3 and t_norm in r_norm:
                        score += 2
                    if score >= 2 and score > best_score:
                        best_score = score
                        best_b = b
                if best_b is not None:
                    self.beliefs.contradict(iid, int(best_b["id"]), delta=0.12, replacement_rule=None, now=ts)
            except Exception:
                log.debug("event_bus[concept_corrected]: ошибка ослабления убеждения", exc_info=True)

            # 2. Записать утверждение в EpistemicVigilance(source_kind="user_claim").
            if is_agi_enabled(self.store, "agi.epistemic"):
                try:
                    claim_txt = (
                        f"{topic}: {correction}" if (topic and correction) else (correction or topic)
                    )
                    if len(claim_txt) >= 6:
                        self.epistemic.record_claim(iid, claim_txt[:340], source_kind="user_claim", now=ts)
                except Exception:
                    log.debug("event_bus[concept_corrected]: ошибка записи claim", exc_info=True)

            # 3. Предложить проверяемую гипотезу в ReasoningEngine.
            if is_agi_enabled(self.store, "agi.reasoning"):
                try:
                    stmt = (
                        f"Уточнение по «{topic}»: {correction}"
                        if (topic and correction)
                        else (correction or f"Перепроверить понимание «{topic}»")
                    )
                    pred = f"повторная проверка «{topic}» подтвердит поправку" if topic else ""
                    self.reasoning.propose(
                        iid,
                        domain,
                        stmt[:280],
                        prediction=pred[:200],
                        confidence=0.55,
                        concept_id=concept_id,
                        now=ts,
                    )
                except Exception:
                    log.debug("event_bus[concept_corrected]: ошибка создания гипотезы", exc_info=True)

            # 4. Мягкий аффективный тег любопытства/уточнения и заметка в GlobalWorkspace.
            if is_agi_enabled(self.store, "agi.affect") and topic:
                try:
                    note = f"уточнила понимание: {correction[:120]}" if correction else "уточнила понимание"
                    self.affect.tag(
                        iid,
                        "concept",
                        topic[:120],
                        label=topic[:120],
                        valence=0.15,
                        arousal=0.35,
                        note=note,
                        now=ts,
                    )
                except Exception:
                    log.debug("event_bus[concept_corrected]: ошибка AffectiveMemory.tag", exc_info=True)

            try:
                ws_note = f"поправка по «{topic}»: {correction[:120]}" if correction else f"уточнила понятие «{topic}»"
                ws_key = f"corrected:{norm_text(topic)[:40] or 'item'}"
                self.workspace.put(iid, "curiosity", ws_key, ws_note[:180], salience=0.62, ttl_sec=6 * 3600, now=ts)
            except Exception:
                log.debug("event_bus[concept_corrected]: ошибка GlobalWorkspace.put", exc_info=True)
            return True

        def _on_interest_peak(event: dict[str, Any]) -> bool:
            iid = int(event["instance_id"])
            payload = event.get("payload") or {}
            ts = float(event.get("ts") or self.clock.time())
            topic = " ".join(str(payload.get("topic") or "").split()).strip()[:120]
            if not topic:
                return False

            active_creative = len(self.creative.list_all(iid, status="active", limit=3))
            matched_concepts = []
            if is_agi_enabled(self.store, "agi.learning"):
                try:
                    matched_concepts = self.learning.relevant(iid, topic, limit=1, now=ts)
                except Exception:
                    matched_concepts = []

            if active_creative < 2 and matched_concepts:
                self.workspace.put(
                    iid,
                    "creative",
                    f"insp:{norm_text(topic)[:40] or 'topic'}",
                    f"вдохновение по теме «{topic}» — хочется оформить в мини-проект"[:180],
                    salience=0.58,
                    ttl_sec=8 * 3600,
                    now=ts,
                )
                return True

            if is_agi_enabled(self.store, "agi.goals"):
                active_goals = self.goals.active(iid, limit=6)
                t_norm = norm_text(topic)
                if len(active_goals) < 5 and not any(t_norm and t_norm in norm_text(g.get("title") or "") for g in active_goals):
                    self.goals.add(
                        iid,
                        f"Разобраться глубже с темой «{topic}»"[:150],
                        domain="curiosity",
                        why="устойчивый интерес",
                        priority=2,
                        now=ts,
                    )
                    return True
            return False

        def _on_knowledge_gained(event: dict[str, Any]) -> bool:
            iid = int(event["instance_id"])
            etype = str(event.get("event_type") or "")
            payload = event.get("payload") or {}
            ts = float(event.get("ts") or self.clock.time())
            topic = " ".join(str(payload.get("topic") or payload.get("title") or "").split()).strip()[:120]
            if not topic:
                return False

            if is_agi_enabled(self.store, "agi.narrative"):
                try:
                    orig = "research" if etype == "research_done" else "ingest"
                    self.narrative.touch_interest(iid, topic, delta=0.14, origin=orig, now=ts)
                except Exception:
                    log.debug("event_bus[%s]: ошибка touch_interest", etype, exc_info=True)

            try:
                if etype == "research_done":
                    sid = payload.get("session_id") or norm_text(topic)[:24]
                    summ = " ".join(str(payload.get("summary") or "").split()).strip()
                    note = f"исследовала «{topic}»: {summ[:130]}" if summ else f"завершила исследование «{topic}»"
                    self.workspace.put(
                        iid, "curiosity", f"research:{sid}", note[:200], salience=0.68, ttl_sec=12 * 3600, now=ts,
                    )
                else:
                    did = payload.get("doc_id") or norm_text(topic)[:24]
                    c_list = payload.get("concepts_extracted") or []
                    extra = f" ({len(c_list)} понятий)" if isinstance(c_list, list) and c_list else ""
                    note = f"усвоила материал «{topic}»{extra}"
                    self.workspace.put(
                        iid, "curiosity", f"doc:{did}", note[:200], salience=0.60, ttl_sec=10 * 3600, now=ts,
                    )
            except Exception:
                log.debug("event_bus[%s]: ошибка GlobalWorkspace.put", etype, exc_info=True)
            return True

        def _on_hypothesis_refuted(event: dict[str, Any]) -> bool:
            iid = int(event["instance_id"])
            payload = event.get("payload") or {}
            ts = float(event.get("ts") or self.clock.time())
            stmt = " ".join(str(payload.get("statement") or "").split()).strip()[:160]
            domain = str(payload.get("domain") or "general").strip().lower()[:32] or "general"
            actual = " ".join(str(payload.get("actual_note") or "").split()).strip()[:140]
            hid = payload.get("hyp_id") or payload.get("id") or "x"

            if is_agi_enabled(self.store, "agi.affect"):
                try:
                    t_key = (stmt[:60] or domain)[:120]
                    note = f"гипотеза не подтвердилась: {actual[:100]}" if actual else "удивилась — гипотеза опровергнута"
                    self.affect.tag(
                        iid, "topic", t_key, label=(stmt[:80] or domain), valence=-0.10, arousal=0.45, note=note, now=ts,
                    )
                except Exception:
                    log.debug("event_bus[hypothesis_refuted]: ошибка AffectiveMemory.tag", exc_info=True)

            try:
                note = f"гипотеза не подтвердилась: {stmt[:130]}" if stmt else "одна из гипотез опровергнута"
                self.workspace.put(
                    iid, "error", f"hyp_refuted:{hid}", note[:190], salience=0.64, ttl_sec=8 * 3600, now=ts,
                )
            except Exception:
                log.debug("event_bus[hypothesis_refuted]: ошибка GlobalWorkspace.put", exc_info=True)
            return True

        def _on_creative_done(event: dict[str, Any]) -> bool:
            iid = int(event["instance_id"])
            payload = event.get("payload") or {}
            ts = float(event.get("ts") or self.clock.time())
            title = " ".join(str(payload.get("title") or "").split()).strip()[:140]
            insp = " ".join(str(payload.get("inspiration") or "").split()).strip()[:120]
            pid = payload.get("project_id") or payload.get("id") or "x"

            if is_agi_enabled(self.store, "agi.narrative") and (insp or title):
                try:
                    self.narrative.touch_interest(iid, (insp or title)[:120], delta=0.15, origin="creative", now=ts)
                except Exception:
                    log.debug("event_bus[creative_done]: ошибка touch_interest", exc_info=True)

            try:
                note = f"закончила творческий проект «{title}»!" if title else "закончила творческий мини-проект!"
                self.workspace.put(
                    iid, "creative", f"proj_done:{pid}", note[:190], salience=0.72, ttl_sec=12 * 3600, now=ts,
                )
            except Exception:
                log.debug("event_bus[creative_done]: ошибка GlobalWorkspace.put", exc_info=True)
            return True

        def _on_fact_checked(event: dict[str, Any]) -> bool:
            iid = int(event["instance_id"])
            payload = event.get("payload") or {}
            ts = float(event.get("ts") or self.clock.time())
            claim = " ".join(str(payload.get("claim") or "").split()).strip()[:140]
            st = str(payload.get("status") or "unverified").strip().lower()
            cid_fc = payload.get("claim_id") or "x"
            if not claim:
                return False
            st_ru = {"refuted": "опровергнуто", "verified": "подтверждено", "disputed": "спорно"}.get(st, st)
            try:
                self.workspace.put(
                    iid, "epistemic", f"fc:{cid_fc}", f"фактчек ({st_ru}): «{claim}»"[:190],
                    salience=0.66 if st == "refuted" else 0.52, ttl_sec=8 * 3600, now=ts,
                )
            except Exception:
                log.debug("event_bus[fact_checked]: ошибка GlobalWorkspace.put", exc_info=True)
            if st == "refuted" and is_agi_enabled(self.store, "agi.affect"):
                try:
                    self.affect.tag(
                        iid, "topic", claim[:80], label=claim[:80], valence=-0.12, arousal=0.38,
                        note="фактчекинг опроверг утверждение", now=ts,
                    )
                except Exception:
                    log.debug("event_bus[fact_checked]: ошибка AffectiveMemory.tag", exc_info=True)
            return True

        def _on_concept_learned(event: dict[str, Any]) -> bool:
            iid = int(event["instance_id"])
            payload = event.get("payload") or {}
            ts = float(event.get("ts") or self.clock.time())
            topic = " ".join(str(payload.get("topic") or "").split()).strip()[:120]
            cid_c = payload.get("concept_id") or norm_text(topic)[:24] or "x"
            summ = " ".join(str(payload.get("summary") or "").split()).strip()[:120]
            if not topic:
                return False
            if is_agi_enabled(self.store, "agi.narrative"):
                try:
                    self.narrative.touch_interest(iid, topic, delta=0.08, origin="learn", now=ts)
                except Exception:
                    log.debug("event_bus[concept_learned]: ошибка touch_interest", exc_info=True)
            try:
                note = f"изучила «{topic}»: {summ}" if summ else f"добавила понятие «{topic}»"
                self.workspace.put(iid, "study", f"concept:{cid_c}", note[:190], salience=0.58, ttl_sec=10 * 3600, now=ts)
            except Exception:
                log.debug("event_bus[concept_learned]: ошибка GlobalWorkspace.put", exc_info=True)
            return True

        def _on_style_calibrated(event: dict[str, Any]) -> bool:
            iid = int(event["instance_id"])
            payload = event.get("payload") or {}
            ts = float(event.get("ts") or self.clock.time())
            ver = payload.get("version") or "?"
            changelog = " ".join(str(payload.get("changelog") or "").split()).strip()[:130]
            try:
                note = f"откалибровала стиль (v{ver}): {changelog}" if changelog else f"откалибровала стиль (v{ver})"
                self.workspace.put(iid, "calibration", "style:active", note[:190], salience=0.45, ttl_sec=12 * 3600, now=ts)
            except Exception:
                log.debug("event_bus[style_calibrated]: ошибка GlobalWorkspace.put", exc_info=True)
            return True

        self.event_bus.subscribe("concept_corrected", _on_concept_corrected, name="engine.concept_corrected")
        self.event_bus.subscribe("interest_peak", _on_interest_peak, name="engine.interest_peak")
        self.event_bus.subscribe("research_done", _on_knowledge_gained, name="engine.research_done")
        self.event_bus.subscribe("doc_ingested", _on_knowledge_gained, name="engine.doc_ingested")
        self.event_bus.subscribe("hypothesis_refuted", _on_hypothesis_refuted, name="engine.hypothesis_refuted")
        self.event_bus.subscribe("creative_done", _on_creative_done, name="engine.creative_done")
        self.event_bus.subscribe("fact_checked", _on_fact_checked, name="engine.fact_checked")
        self.event_bus.subscribe("concept_learned", _on_concept_learned, name="engine.concept_learned")
        self.event_bus.subscribe("style_calibrated", _on_style_calibrated, name="engine.style_calibrated")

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

        try:
            affective_tags = self.affect.list_all(iid, limit=30)
        except Exception:
            affective_tags = []
        try:
            chapters = self.narrative.list_chapters(iid, limit=12)
        except Exception:
            chapters = []
        try:
            interests = self.narrative.top_interests(iid, limit=15, now=t)
        except Exception:
            interests = []
        try:
            epistemic_claims = self.epistemic.list_all(iid, limit=30)
        except Exception:
            epistemic_claims = []
        try:
            creative_projects = self.creative.list_all(iid, limit=20)
            creative_today = self.creative.creative_count_today(iid, t)
        except Exception:
            creative_projects = []
            creative_today = 0
        try:
            social_graph = self.social.snapshot(iid)
        except Exception:
            social_graph = {"edges": [], "profiles": []}
        try:
            diag_latest = self.diagnostics.latest(iid)
            diag_timeline = self.diagnostics.timeline(iid, days=7)
            budget_scale = self.diagnostics.current_budget_scale(iid)
        except Exception:
            diag_latest = None
            diag_timeline = []
            budget_scale = 1.0
        try:
            eb_recent = self.event_bus.recent(iid, limit=25)
            eb_stats = self.event_bus.stats(iid)
        except Exception:
            eb_recent = []
            eb_stats = {"instance_id": int(iid), "total": 0, "by_type": {}, "by_source": {}, "subscribers": {}, "subscribers_count": 0, "last_ts": None}
        try:
            research_sessions = self.research.list_sessions(iid, limit=15)
            research_today = self.research.research_count_today(iid, t)
        except Exception:
            research_sessions = []
            research_today = 0
        try:
            prospective_items = self.prospective.list_all(iid, include_inactive=True, limit=30)
        except Exception:
            prospective_items = []
        try:
            cal_current = self.calibration.current(iid)
            cal_history = self.calibration.history(iid, limit=10)
        except Exception:
            cal_current = None
            cal_history = []
        try:
            ingested_docs = self.ingestion.list_docs(iid, limit=20)
        except Exception:
            ingested_docs = []
        try:
            vault_status = self.vault.status(iid)
        except Exception:
            vault_status = {"ok": False, "enabled": False, "dir": "", "exists": False, "tracked_files": 0, "disk_files": 0, "modified_on_disk": 0, "missing_on_disk": 0, "last_synced": 0.0}
        try:
            tools_list = self.tools.list_tools(iid)
        except Exception:
            tools_list = []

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
        disputed_claims_count = sum(1 for c in epistemic_claims if c.get("status") == "disputed")
        active_creative_count = sum(1 for p in creative_projects if p.get("status") == "active")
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
            "affective_tags": affective_tags,
            "chapters": chapters,
            "interests": interests,
            "epistemic_claims": epistemic_claims,
            "creative_projects": creative_projects,
            "social_graph": social_graph,
            "diagnostics": {
                "latest": diag_latest,
                "timeline": diag_timeline,
                "budget_scale": budget_scale,
            },
            "event_bus": {
                "recent": eb_recent,
                "stats": eb_stats,
            },
            "research": research_sessions,
            "prospective": prospective_items,
            "calibration": {
                "current": cal_current,
                "history": cal_history,
            },
            "ingested_docs": ingested_docs,
            "vault": vault_status,
            "tools": tools_list,
            "budget_scale": budget_scale,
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
                "affective_tags": len(affective_tags),
                "chapters": len(chapters),
                "interests": len(interests),
                "epistemic_claims": len(epistemic_claims),
                "disputed_claims": disputed_claims_count,
                "creative_projects": len(creative_projects),
                "active_creative": active_creative_count,
                "creative_today": creative_today,
                "max_creative_day": cfg["agi.max_creative_day"],
                "social_edges": len(social_graph.get("edges") or []),
                "budget_scale": budget_scale,
                "events_total": int(eb_stats.get("total") or 0),
                "research_sessions": len(research_sessions),
                "research_today": research_today,
                "max_research_day": cfg["agi.max_research_day"],
                "prospective_items": len(prospective_items),
                "active_prospective": sum(1 for p in prospective_items if p.get("status") == "active"),
                "calibration_version": int((cal_current or {}).get("version") or 0),
                "ingested_docs": len(ingested_docs),
                "vault_tracked": int((vault_status or {}).get("tracked_files") or 0),
                "tools_enabled": sum(1 for tl in tools_list if tl.get("enabled")),
                "tools_total": len(tools_list),
            },
        }
