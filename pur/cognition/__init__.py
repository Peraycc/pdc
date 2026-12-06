"""Когнитивная архитектура PUR («Разум Пур»)."""
from .beliefs import BeliefStore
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
    McGoalExecutorProto,
    MetacognitionProto,
    RecallProto,
    clamp_mind_config,
    get_mind_config,
    is_agi_enabled,
)
from .engine import CognitiveEngine
from .goals import GoalManager
from .metacog import Metacognition
from .workspace import GlobalWorkspace

try:
    from .mc_planner import McGoalExecutor
except ImportError:
    McGoalExecutor = None  # type: ignore[assignment,misc]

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
    "McGoalExecutor",
    "McGoalExecutorProto",
    "Metacognition",
    "MetacognitionProto",
    "RecallProto",
    "clamp_mind_config",
    "get_mind_config",
    "is_agi_enabled",
]
