"""Versioned execution plans for AI agents."""

from agentplan_aepm.compiler import Task, compile_task
from agentplan_aepm.discovery import Discovery, discover
from agentplan_aepm.ir import Plan, PlanRef, Workload
from agentplan_aepm.optimize import ModelAlternative
from agentplan_aepm.optimize import optimize as generate_candidates
from agentplan_aepm.registry import Change, Registry, detect_changes, refresh
from agentplan_aepm.runtime import (
    ExecutionError,
    PreflightError,
    RunResult,
    Runtime,
    execute_candidate,
)
from agentplan_aepm.validation import Case, Gates, Report, select_best, validate

__version__ = "0.1.0"
__all__ = [
    "Case",
    "Change",
    "Discovery",
    "ExecutionError",
    "Gates",
    "ModelAlternative",
    "Plan",
    "PlanRef",
    "PreflightError",
    "Registry",
    "Report",
    "RunResult",
    "Runtime",
    "Task",
    "Workload",
    "__version__",
    "compile_task",
    "detect_changes",
    "discover",
    "execute_candidate",
    "generate_candidates",
    "refresh",
    "select_best",
    "validate",
]
