"""Versioned execution plans for AI agents."""

from agentplan.compiler import Task, compile_task
from agentplan.discovery import Discovery, discover
from agentplan.ir import Plan, PlanRef, Workload
from agentplan.optimize import ModelAlternative
from agentplan.optimize import optimize as generate_candidates
from agentplan.registry import Change, Registry, detect_changes, refresh
from agentplan.runtime import ExecutionError, PreflightError, RunResult, Runtime, execute_candidate
from agentplan.validation import Case, Gates, Report, select_best, validate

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
