"""Когнитивная архитектура PUR («Разум Пур»)."""
from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from .contracts import (
    AGI_TOGGLES,
    COGNITION_BIAS_KEY,
    GOAL_BIAS_BOUNDS,
    MIND_CONFIG_BOUNDS,
    BeliefStoreProto,
    CognitionBias,
    CognitiveEngineProto,
    GlobalWorkspaceProto,
    GoalBiasEntry,
    GoalManagerProto,
    LearningEngineProto,
    McGoalExecutorProto,
    MetacognitionProto,
    ReasoningEngineProto,
    RecallProto,
    SkillLibraryProto,
    TheoryOfMindProto,
    clamp_mind_config,
    get_mind_config,
    is_agi_enabled,
)

if TYPE_CHECKING:
    from .beliefs import BeliefStore
    from .engine import CognitiveEngine
    from .goals import GoalManager
    from .learning import LearningEngine
    from .mc_planner import McGoalExecutor
    from .metacog import Metacognition
    from .reasoning import ReasoningEngine
    from .skills_lib import SkillLibrary
    from .tom import TheoryOfMind
    from .workspace import GlobalWorkspace

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "BeliefStore": (".beliefs", "BeliefStore"),
    "CognitiveEngine": (".engine", "CognitiveEngine"),
    "GoalManager": (".goals", "GoalManager"),
    "GlobalWorkspace": (".workspace", "GlobalWorkspace"),
    "LearningEngine": (".learning", "LearningEngine"),
    "McGoalExecutor": (".mc_planner", "McGoalExecutor"),
    "Metacognition": (".metacog", "Metacognition"),
    "ReasoningEngine": (".reasoning", "ReasoningEngine"),
    "SkillLibrary": (".skills_lib", "SkillLibrary"),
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
    "BeliefStore",
    "BeliefStoreProto",
    "CognitionBias",
    "CognitiveEngine",
    "CognitiveEngineProto",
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
    "ReasoningEngine",
    "ReasoningEngineProto",
    "RecallProto",
    "SkillLibrary",
    "SkillLibraryProto",
    "TheoryOfMind",
    "TheoryOfMindProto",
    "clamp_mind_config",
    "get_mind_config",
    "is_agi_enabled",
]
