"""Когнитивная архитектура PUR («Разум Пур»)."""
from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from .contracts import (
    AGI_TOGGLES,
    COGNITION_BIAS_KEY,
    GOAL_BIAS_BOUNDS,
    MIND_CONFIG_BOUNDS,
    AffectiveMemoryProto,
    BeliefStoreProto,
    CognitionBias,
    CognitiveEngineProto,
    ContextRouterProto,
    CounterfactualProto,
    CreativeStudioProto,
    EpistemicVigilanceProto,
    GlobalWorkspaceProto,
    GoalBiasEntry,
    GoalManagerProto,
    LearningEngineProto,
    McGoalExecutorProto,
    MetacognitionProto,
    NarrativeIdentityProto,
    ReasoningEngineProto,
    RecallProto,
    SafeSandboxProto,
    SelfDiagnosticsProto,
    SkillLibraryProto,
    SocialGraphProto,
    TheoryOfMindProto,
    clamp_mind_config,
    get_mind_config,
    is_agi_enabled,
)

if TYPE_CHECKING:
    from .affect import AffectiveMemory
    from .beliefs import BeliefStore
    from .context_router import DynamicContextRouter
    from .counterfactual import CounterfactualSimulator
    from .creativity import CreativeStudio
    from .diagnostics import SelfDiagnostics
    from .engine import CognitiveEngine
    from .epistemic import EpistemicVigilance
    from .goals import GoalManager
    from .learning import LearningEngine
    from .mc_planner import McGoalExecutor
    from .metacog import Metacognition
    from .narrative import NarrativeIdentity
    from .reasoning import ReasoningEngine
    from .sandbox import SafeSandbox
    from .skills_lib import SkillLibrary
    from .social_graph import SocialGraph
    from .tom import TheoryOfMind
    from .workspace import GlobalWorkspace

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "AffectiveMemory": (".affect", "AffectiveMemory"),
    "BeliefStore": (".beliefs", "BeliefStore"),
    "CognitiveEngine": (".engine", "CognitiveEngine"),
    "CounterfactualSimulator": (".counterfactual", "CounterfactualSimulator"),
    "CreativeStudio": (".creativity", "CreativeStudio"),
    "DynamicContextRouter": (".context_router", "DynamicContextRouter"),
    "EpistemicVigilance": (".epistemic", "EpistemicVigilance"),
    "GoalManager": (".goals", "GoalManager"),
    "GlobalWorkspace": (".workspace", "GlobalWorkspace"),
    "LearningEngine": (".learning", "LearningEngine"),
    "McGoalExecutor": (".mc_planner", "McGoalExecutor"),
    "Metacognition": (".metacog", "Metacognition"),
    "NarrativeIdentity": (".narrative", "NarrativeIdentity"),
    "ReasoningEngine": (".reasoning", "ReasoningEngine"),
    "SafeSandbox": (".sandbox", "SafeSandbox"),
    "SelfDiagnostics": (".diagnostics", "SelfDiagnostics"),
    "SkillLibrary": (".skills_lib", "SkillLibrary"),
    "SocialGraph": (".social_graph", "SocialGraph"),
    "TheoryOfMind": (".tom", "TheoryOfMind"),
}


def __getattr__(name: str) -> Any:
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = spec
    try:
        mod = importlib.import_module(mod_name, __name__)
    except ImportError:
        if name == "McGoalExecutor":
            globals()[name] = None
            return None
        raise
    val = getattr(mod, attr_name)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))

__all__ = [
    "AGI_TOGGLES",
    "COGNITION_BIAS_KEY",
    "GOAL_BIAS_BOUNDS",
    "MIND_CONFIG_BOUNDS",
    "AffectiveMemory",
    "AffectiveMemoryProto",
    "BeliefStore",
    "BeliefStoreProto",
    "CognitionBias",
    "CognitiveEngine",
    "CognitiveEngineProto",
    "ContextRouterProto",
    "CounterfactualProto",
    "CounterfactualSimulator",
    "CreativeStudio",
    "CreativeStudioProto",
    "DynamicContextRouter",
    "EpistemicVigilance",
    "EpistemicVigilanceProto",
    "GlobalWorkspace",
    "GlobalWorkspaceProto",
    "GoalBiasEntry",
    "GoalManager",
    "GoalManagerProto",
    "LearningEngine",
    "LearningEngineProto",
    "McGoalExecutor",
    "McGoalExecutorProto",
    "Metacognition",
    "MetacognitionProto",
    "NarrativeIdentity",
    "NarrativeIdentityProto",
    "ReasoningEngine",
    "ReasoningEngineProto",
    "RecallProto",
    "SafeSandbox",
    "SafeSandboxProto",
    "SelfDiagnostics",
    "SelfDiagnosticsProto",
    "SkillLibrary",
    "SkillLibraryProto",
    "SocialGraph",
    "SocialGraphProto",
    "TheoryOfMind",
    "TheoryOfMindProto",
    "clamp_mind_config",
    "get_mind_config",
    "is_agi_enabled",
]
