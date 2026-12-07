"""Общий контракт когнитивной архитектуры PUR (ключи настроек, кламп лимитов, Protocol-интерфейсы).

Задаёт единые сигнатуры для всех слоёв когниции (GlobalWorkspace, BeliefStore, GoalManager,
Metacognition, CognitiveEngine, McGoalExecutor, Recall) и общие хелперы конфигурации.
"""
from __future__ import annotations

from array import array
from collections.abc import Sequence
from typing import Any, Protocol, TypedDict, runtime_checkable

from .. import config

AGI_TOGGLES: tuple[str, ...] = (
    "agi.bg_thoughts",
    "agi.goals",
    "agi.embeddings",
    "agi.metacog",
    "agi.mc_autonomy",
    "agi.learning",
    "agi.skills",
    "agi.tom",
    "agi.reasoning",
    "agi.counterfactual",
    "agi.affect",
    "agi.narrative",
    "agi.epistemic",
    "agi.creative",
    "agi.sandbox",
    "agi.social_graph",
    "agi.auto_budget",
    "agi.event_bus",
    "agi.system2",
    "agi.deep_research",
    "agi.prospective",
    "agi.calibration",
    "agi.ingestion",
    "agi.vault",
    "agi.tools",
    "agi.desktop_vision",
)

MIND_CONFIG_BOUNDS: dict[str, tuple[int, int]] = {
    "agi.thought_min": (5, 360),
    "agi.goal_min": (30, 1440),
    "agi.max_thoughts_hour": (0, 12),
    "agi.max_search_day": (0, 10),
    "agi.mc_max_steps": (1, 15),
    "agi.study_min": (15, 720),
    "agi.max_study_day": (0, 12),
    "agi.creative_min": (30, 1440),
    "agi.max_creative_day": (0, 6),
    "agi.max_research_day": (0, 6),
    "agi.research_hops": (1, 4),
    "agi.desktop_auto_sec": (0, 600),
}

_MIND_CONFIG_ATTRS: dict[str, str] = {
    "agi.thought_min": "AGI_THOUGHT_MIN",
    "agi.goal_min": "AGI_GOAL_MIN",
    "agi.max_thoughts_hour": "AGI_MAX_THOUGHTS_HOUR",
    "agi.max_search_day": "AGI_MAX_SEARCH_DAY",
    "agi.mc_max_steps": "AGI_MC_MAX_STEPS",
    "agi.study_min": "AGI_STUDY_MIN",
    "agi.max_study_day": "AGI_MAX_STUDY_DAY",
    "agi.creative_min": "AGI_CREATIVE_MIN",
    "agi.max_creative_day": "AGI_MAX_CREATIVE_DAY",
    "agi.max_research_day": "AGI_MAX_RESEARCH_DAY",
    "agi.research_hops": "AGI_RESEARCH_HOPS",
    "agi.desktop_auto_sec": "DESKTOP_AUTO_SEC",
}

_TOGGLE_CONFIG_ATTRS: dict[str, str] = {
    "agi.sandbox": "AGI_SANDBOX_ENABLED",
    "agi.auto_budget": "AGI_AUTO_BUDGET",
    "agi.system2": "AGI_SYSTEM2_ENABLED",
    "agi.desktop_vision": "DESKTOP_VISION",
}

COGNITION_BIAS_KEY: str = "cognition_bias"
GOAL_BIAS_BOUNDS: tuple[float, float] = (0.5, 2.5)

_FALSY_STRINGS = frozenset({"0", "false", "no", "off", ""})


class GoalBiasEntry(TypedDict):
    mult: float
    until: float


class CognitionBias(TypedDict, total=False):
    goal_bias: dict[str, GoalBiasEntry]
    goal_project: str


def clamp_mind_config(key: str, val: Any) -> int:
    """Привести числовой параметр разума к int и жёстко ограничить его по MIND_CONFIG_BOUNDS."""
    if key not in MIND_CONFIG_BOUNDS:
        raise KeyError(f"unknown mind config key: {key!r}")
    lo, hi = MIND_CONFIG_BOUNDS[key]
    try:
        if isinstance(val, bool) or val is None:
            raise ValueError("invalid numeric value")
        n = int(float(val))
    except (TypeError, ValueError, OverflowError):
        n = int(getattr(config, _MIND_CONFIG_ATTRS[key]))
    return max(lo, min(hi, n))


def get_mind_config(store: Any = None) -> dict[str, int]:
    """Вернуть словарь активных int-параметров разума из store.setting с фоллбеком на config и клампом."""
    out: dict[str, int] = {}
    for key, attr in _MIND_CONFIG_ATTRS.items():
        raw = store.setting(key) if store is not None else None
        if raw is None:
            raw = getattr(config, attr)
        out[key] = clamp_mind_config(key, raw)
    return out


def is_agi_enabled(store: Any = None, toggle: str | None = None) -> bool:
    """Проверить глобальный рубильник config.AGI_ENABLED и опциональный тумблер agi.* в settings."""
    master = getattr(config, "AGI_ENABLED", True)
    if isinstance(master, str):
        if master.strip().lower() in _FALSY_STRINGS:
            return False
    elif not master:
        return False

    if store is not None:
        master_setting = store.setting("agi.enabled")
        if master_setting is not None and str(master_setting).strip().lower() in _FALSY_STRINGS:
            return False

    if toggle:
        key = toggle if toggle.startswith("agi.") else (
            f"agi.{toggle}" if f"agi.{toggle}" in AGI_TOGGLES else toggle
        )
        if store is not None:
            raw = store.setting(key)
            if raw is not None:
                return str(raw).strip().lower() not in _FALSY_STRINGS
        cfg_attr = _TOGGLE_CONFIG_ATTRS.get(key)
        if cfg_attr is not None:
            default_val = False if key == "agi.desktop_vision" else True
            val = getattr(config, cfg_attr, default_val)
            if isinstance(val, str):
                return val.strip().lower() not in _FALSY_STRINGS
            return bool(val)
    return True


@runtime_checkable
class GlobalWorkspaceProto(Protocol):
    def put(
        self,
        iid: int,
        slot: str,
        key: str,
        content: str,
        salience: float,
        ttl_sec: float | None = None,
        now: float | None = None,
    ) -> Any: ...

    def decay_and_prune(self, iid: int, now: float | None = None) -> Any: ...

    def top(
        self,
        iid: int,
        limit: int = 6,
        max_chars: int = 700,
        now: float | None = None,
    ) -> list[dict[str, Any]]: ...

    def render_prompt(self, iid: int, now: float | None = None) -> str: ...

    def snapshot(self, iid: int, now: float | None = None) -> list[dict[str, Any]]: ...


@runtime_checkable
class BeliefStoreProto(Protocol):
    def add_or_reinforce(
        self,
        iid: int,
        domain: str,
        rule: str,
        confidence: float = 0.6,
        about_user_id: int | None = None,
        now: float | None = None,
    ) -> int: ...

    def contradict(
        self,
        iid: int,
        belief_id: int,
        delta: float = 0.15,
        replacement_rule: str | None = None,
        now: float | None = None,
    ) -> Any: ...

    def top_for(
        self,
        iid: int,
        domains: Sequence[str] | None = None,
        limit: int = 6,
    ) -> list[dict[str, Any]]: ...


@runtime_checkable
class GoalManagerProto(Protocol):
    def add(
        self,
        iid: int,
        title: str,
        domain: str = "life",
        why: str = "",
        priority: int = 2,
        bias_act: str = "",
        bias_project: str = "",
        parent_id: int | None = None,
        steps: list[dict[str, Any]] | None = None,
        due: float | None = None,
        now: float | None = None,
    ) -> int: ...

    def set_status(
        self,
        iid: int,
        goal_id: int,
        status: str,
        progress: float | None = None,
        now: float | None = None,
    ) -> bool: ...

    def sync_sim_bias(self, iid: int, now: float | None = None) -> Any: ...

    async def review(self, iid: int, now: float | None = None) -> Any: ...


@runtime_checkable
class MetacognitionProto(Protocol):
    def record_dialogue_thought(self, iid: int, cid: int, rep: Any, now: float) -> Any: ...

    def evaluate_turn_outcome(
        self,
        iid: int,
        cid: int,
        user_texts: Sequence[str],
        now: float,
    ) -> Any: ...

    def record_error(
        self,
        iid: int,
        domain: str,
        expected: str,
        actual: str,
        surprise: float = 0.6,
        lesson_text: str | None = None,
        about_user_id: int | None = None,
        now: float | None = None,
    ) -> int: ...


@runtime_checkable
class RecallProto(Protocol):
    async def embed_query(self, text: str) -> tuple[str, array] | None: ...

    async def backfill(self, iid: int, limit: int = 25) -> int: ...

    def beliefs(
        self,
        iid: int,
        query: str,
        domain: str | None = None,
        limit: int = 8,
        q_vec: tuple[str, array] | None = None,
    ) -> list[dict[str, Any]]: ...


@runtime_checkable
class McGoalExecutorProto(Protocol):
    async def run_goal(self, cid: int, iid: int, goal_text: str) -> dict[str, Any]: ...

    def abort(self, reason: str = "owner_stop") -> Any: ...


@runtime_checkable
class CognitiveEngineProto(Protocol):
    workspace: GlobalWorkspaceProto
    beliefs: BeliefStoreProto
    goals: GoalManagerProto
    metacog: MetacognitionProto
    mc_planner: McGoalExecutorProto | None

    def tick(self, now: float | None = None) -> Any: ...

    def on_sim_event(self, iid: int, ev: dict[str, Any]) -> Any: ...

    def on_activity_done(self, iid: int, act: str, st: dict[str, Any]) -> Any: ...

    def snapshot(self, iid: int) -> dict[str, Any]: ...


@runtime_checkable
class LearningEngineProto(Protocol):
    def learn_concept(
        self,
        iid: int,
        name: str,
        summary: str = "",
        domain: str = "general",
        gaps: Sequence[str] | str | None = None,
        source: str = "chat",
        quality: int | None = None,
        delta_mastery: float | None = None,
        now: float | None = None,
    ) -> int: ...

    def record_correction(
        self,
        iid: int,
        name: str,
        misconception: str,
        correction: str,
        now: float | None = None,
    ) -> int: ...

    def link_concepts(
        self,
        iid: int,
        src_name_or_id: str | int,
        dst_name_or_id: str | int,
        relation: str = "related",
        note: str = "",
        strength: float = 0.6,
        now: float | None = None,
    ) -> int | None: ...

    def relevant(
        self,
        iid: int,
        query: str,
        limit: int = 4,
        now: float | None = None,
    ) -> list[dict[str, Any]]: ...

    def render_prompt(
        self,
        iid: int,
        query: str,
        now: float | None = None,
        max_chars: int = 420,
    ) -> str: ...

    async def study_step(
        self,
        iid: int,
        mind: Any,
        now: float | None = None,
        topic: str | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None: ...


@runtime_checkable
class SkillLibraryProto(Protocol):
    def register(
        self,
        iid: int,
        domain: str,
        name: str,
        trigger_text: str,
        steps: Sequence[Any],
        success: bool = True,
        parent_skill_id: int | None = None,
        now: float | None = None,
    ) -> int: ...

    def record_outcome(
        self,
        iid: int,
        skill_id: int,
        ok: bool,
        improved_steps: Sequence[Any] | None = None,
        now: float | None = None,
    ) -> int: ...

    def distill_from_trace(
        self,
        iid: int,
        domain: str,
        goal_text: str,
        trace: list[dict[str, Any]],
        ok: bool,
        now: float | None = None,
    ) -> int | None: ...

    def match(
        self,
        iid: int,
        query: str,
        domain: str | None = None,
        limit: int = 3,
    ) -> list[dict[str, Any]]: ...

    def render_for_planner(
        self,
        iid: int,
        query: str,
        domain: str = "mc",
        limit: int = 2,
    ) -> str: ...


@runtime_checkable
class TheoryOfMindProto(Protocol):
    def observe_user_messages(
        self,
        iid: int,
        user_id: int,
        texts: Sequence[str],
        now: float | None = None,
    ) -> dict[str, Any]: ...

    def update_from_reflection(
        self,
        iid: int,
        user_id: int,
        data: dict[str, Any],
        now: float | None = None,
    ) -> dict[str, Any]: ...

    def get(self, iid: int, user_id: int, now: float | None = None) -> dict[str, Any]: ...

    def render_prompt(
        self,
        iid: int,
        user_id: int,
        now: float | None = None,
        max_chars: int = 280,
    ) -> str: ...


@runtime_checkable
class ReasoningEngineProto(Protocol):
    def propose(
        self,
        iid: int,
        domain: str,
        statement: str,
        prediction: str = "",
        confidence: float = 0.5,
        concept_id: int | None = None,
        now: float | None = None,
    ) -> int: ...

    def evaluate(
        self,
        iid: int,
        hyp_id: int,
        confirmed: bool,
        actual_note: str = "",
        beliefs: Any = None,
        metacog: Any = None,
        now: float | None = None,
    ) -> dict[str, Any] | None: ...

    def find_analogies(
        self,
        iid: int,
        query: str,
        limit: int = 3,
    ) -> list[dict[str, Any]]: ...

    def render_prompt(
        self,
        iid: int,
        query: str,
        max_chars: int = 260,
    ) -> str: ...


@runtime_checkable
class CounterfactualProto(Protocol):
    def should_simulate(
        self,
        iid: int,
        situation: str,
        tom: dict[str, Any] | None = None,
        mood_v: float = 0.0,
    ) -> bool: ...

    async def simulate(
        self,
        iid: int,
        mind: Any,
        situation: str,
        options: Sequence[str] | None = None,
        tom: dict[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any] | None: ...

    def render_prompt(
        self,
        result: dict[str, Any] | None,
        max_chars: int = 240,
    ) -> str: ...


@runtime_checkable
class AffectiveMemoryProto(Protocol):
    def tag(
        self,
        iid: int,
        target_type: str,
        target_key: str,
        label: str = "",
        valence: float = 0.0,
        arousal: float = 0.2,
        note: str = "",
        now: float | None = None,
    ) -> int: ...

    def somatic_bias(
        self,
        iid: int,
        query: str,
        now: float | None = None,
    ) -> dict[str, Any]: ...

    def top(
        self,
        iid: int,
        target_type: str | None = None,
        limit: int = 8,
        now: float | None = None,
    ) -> list[dict[str, Any]]: ...

    def render_prompt(
        self,
        iid: int,
        query: str = "",
        now: float | None = None,
        max_chars: int = 260,
    ) -> str: ...


@runtime_checkable
class NarrativeIdentityProto(Protocol):
    def touch_interest(
        self,
        iid: int,
        topic: str,
        delta: float = 0.12,
        origin: str = "chat",
        now: float | None = None,
    ) -> int: ...

    def top_interests(
        self,
        iid: int,
        limit: int = 6,
        now: float | None = None,
    ) -> list[dict[str, Any]]: ...

    def chapters(self, iid: int, limit: int = 5) -> list[dict[str, Any]]: ...

    async def maybe_consolidate_chapter(
        self,
        iid: int,
        mind: Any,
        now: float | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None: ...

    def render_prompt(
        self,
        iid: int,
        now: float | None = None,
        max_chars: int = 320,
    ) -> str: ...


@runtime_checkable
class EpistemicVigilanceProto(Protocol):
    def record_claim(
        self,
        iid: int,
        claim: str,
        source_kind: str = "user_claim",
        reliability: float | None = None,
        now: float | None = None,
    ) -> dict[str, Any]: ...

    def detect_conflicts(
        self,
        iid: int,
        claim: str,
        limit: int = 3,
    ) -> list[dict[str, Any]]: ...

    async def verify_claim(
        self,
        iid: int,
        mind: Any,
        claim_id_or_text: int | str,
        now: float | None = None,
    ) -> dict[str, Any] | None: ...

    def list_claims(
        self,
        iid: int,
        status: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]: ...

    def render_prompt(
        self,
        iid: int,
        query: str = "",
        max_chars: int = 260,
    ) -> str: ...


@runtime_checkable
class CreativeStudioProto(Protocol):
    def start_project(
        self,
        iid: int,
        title: str,
        kind: str = "note",
        inspiration: str = "",
        steps: Sequence[Any] | None = None,
        goal_id: int | None = None,
        now: float | None = None,
    ) -> int: ...

    def list_projects(
        self,
        iid: int,
        status: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]: ...

    async def step(
        self,
        iid: int,
        mind: Any,
        project_id: int | None = None,
        now: float | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None: ...

    def render_prompt(self, iid: int, max_chars: int = 260) -> str: ...


@runtime_checkable
class SafeSandboxProto(Protocol):
    def validate_ast(self, code: str) -> tuple[bool, str]: ...

    def evaluate(self, code: str, timeout_sec: float = 1.5) -> dict[str, Any]: ...


@runtime_checkable
class SocialGraphProto(Protocol):
    def observe_group_messages(
        self,
        iid: int,
        conv_id: int,
        messages: Sequence[dict[str, Any]],
        now: float | None = None,
    ) -> dict[str, Any]: ...

    def edges_for(
        self,
        iid: int,
        conv_id: int,
        limit: int = 30,
    ) -> list[dict[str, Any]]: ...

    def group_profile(self, iid: int, conv_id: int) -> dict[str, Any]: ...

    def render_prompt(
        self,
        iid: int,
        conv_id: int,
        active_user_ids: Sequence[int] | None = None,
        max_chars: int = 280,
    ) -> str: ...


@runtime_checkable
class ContextRouterProto(Protocol):
    def classify_intent(
        self,
        text: str,
        conv_kind: str = "dm",
        extra: dict[str, Any] | None = None,
    ) -> dict[str, float]: ...

    def select_blocks(
        self,
        candidates: dict[str, str],
        intent: dict[str, float],
        total_budget: int = 1800,
    ) -> list[tuple[str, str]]: ...

    def render(
        self,
        candidates: dict[str, str],
        text: str,
        conv_kind: str = "dm",
        total_budget: int = 1800,
        extra: dict[str, Any] | None = None,
    ) -> str: ...


@runtime_checkable
class SelfDiagnosticsProto(Protocol):
    def collect_daily(
        self,
        iid: int,
        mind: Any,
        now: float | None = None,
    ) -> dict[str, Any]: ...

    def budget_scale(self, iid: int, now: float | None = None) -> float: ...

    def history(self, iid: int, days: int = 14) -> list[dict[str, Any]]: ...

    def latest(self, iid: int) -> dict[str, Any] | None: ...


@runtime_checkable
class EventBusProto(Protocol):
    def subscribe(self, event_type: str, handler: Any, name: str = "") -> Any: ...

    def emit(
        self,
        iid: int,
        event_type: str,
        payload: dict[str, Any] | None = None,
        source: str = "",
        now: float | None = None,
    ) -> dict[str, Any]: ...

    def recent(
        self,
        iid: int,
        event_type: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]: ...


@runtime_checkable
class DeliberationProto(Protocol):
    def should_deliberate(
        self,
        iid: int,
        user_text: str,
        tom: dict[str, Any] | None = None,
        conflicts: Sequence[Any] | None = None,
        mood_v: float = 0.0,
    ) -> bool: ...

    async def deliberate(
        self,
        iid: int,
        mind: Any,
        situation: str,
        user_text: str,
        tom: dict[str, Any] | None = None,
        beliefs: Sequence[Any] | None = None,
        conflicts: Sequence[Any] | None = None,
        affect: str = "",
        now: float | None = None,
    ) -> dict[str, Any] | None: ...

    def render_prompt(
        self,
        result: dict[str, Any] | None,
        max_chars: int = 320,
    ) -> str: ...


@runtime_checkable
class DeepResearchProto(Protocol):
    async def run(
        self,
        iid: int,
        mind: Any,
        topic: str,
        max_hops: int | None = None,
        now: float | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None: ...

    def list_sessions(
        self,
        iid: int,
        status: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]: ...

    def get_session(self, iid: int, session_id: int) -> dict[str, Any] | None: ...

    def render_prompt(
        self,
        iid: int,
        query: str = "",
        max_chars: int = 320,
    ) -> str: ...


@runtime_checkable
class ProspectiveMemoryProto(Protocol):
    def upsert(
        self,
        iid: int,
        title: str,
        kind: str = "rhythm",
        schedule: dict[str, Any] | None = None,
        next_due: float | None = None,
        user_id: int | None = None,
        confidence: float = 0.6,
        source: str = "auto",
        now: float | None = None,
    ) -> int: ...

    def detect_rhythms(
        self,
        iid: int,
        user_id: int | None = None,
        now: float | None = None,
    ) -> list[dict[str, Any]]: ...

    def due(
        self,
        iid: int,
        now: float | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]: ...

    def mark_triggered(
        self,
        iid: int,
        item_id: int,
        now: float | None = None,
    ) -> dict[str, Any] | None: ...

    def list_items(
        self,
        iid: int,
        status: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]: ...

    def render_prompt(
        self,
        iid: int,
        now: float | None = None,
        max_chars: int = 260,
    ) -> str: ...


@runtime_checkable
class StyleCalibrationProto(Protocol):
    def current(self, iid: int) -> dict[str, Any]: ...

    async def calibrate(
        self,
        iid: int,
        mind: Any,
        now: float | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None: ...

    def rollback(
        self,
        iid: int,
        version: int | None = None,
    ) -> dict[str, Any] | None: ...

    def history(self, iid: int, limit: int = 10) -> list[dict[str, Any]]: ...

    def render_prompt(self, iid: int, max_chars: int = 240) -> str: ...


@runtime_checkable
class DocumentIngestorProto(Protocol):
    async def ingest_text(
        self,
        iid: int,
        mind: Any,
        text: str,
        title: str = "",
        source_type: str = "text",
        source_ref: str = "",
        now: float | None = None,
    ) -> dict[str, Any]: ...

    async def ingest_file(
        self,
        iid: int,
        mind: Any,
        path: str,
        now: float | None = None,
    ) -> dict[str, Any]: ...

    async def ingest_url(
        self,
        iid: int,
        mind: Any,
        url: str,
        now: float | None = None,
    ) -> dict[str, Any]: ...

    def list_docs(self, iid: int, limit: int = 20) -> list[dict[str, Any]]: ...


@runtime_checkable
class VaultSyncProto(Protocol):
    def export_vault(self, iid: int, now: float | None = None) -> dict[str, Any]: ...

    def import_vault(self, iid: int, now: float | None = None) -> dict[str, Any]: ...

    def sync(self, iid: int, now: float | None = None) -> dict[str, Any]: ...

    def status(self, iid: int) -> dict[str, Any]: ...


@runtime_checkable
class ToolRegistryProto(Protocol):
    def register(
        self,
        name: str,
        handler: Any,
        description: str = "",
        schema: dict[str, Any] | None = None,
        require_confirm: bool = False,
    ) -> None: ...

    def list_tools(self, iid: int | None = None) -> list[dict[str, Any]]: ...

    def set_permission(
        self,
        iid: int,
        tool_name: str,
        enabled: bool | None = None,
        require_confirm: bool | None = None,
        config_patch: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...

    async def call(
        self,
        iid: int,
        tool_name: str,
        args: dict[str, Any] | None = None,
        confirmed: bool = False,
        now: float | None = None,
    ) -> dict[str, Any]: ...

    def render_prompt(self, iid: int, max_chars: int = 320) -> str: ...
