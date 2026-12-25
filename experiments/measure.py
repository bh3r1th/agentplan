"""Per-execution measurement outside the production API."""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from threading import Lock
from time import perf_counter

from agentplan_aepm.ir import Inference
from agentplan_aepm.runtime import ExecutionError, PreflightError, RunResult, Runtime
from agentplan_aepm.validation import Case


@dataclass
class Meter:
    tool_calls: int = 0
    llm_calls: int = 0
    count_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    peak_tool_concurrency: int = 0
    _active: int = field(init=False, default=0, repr=False)

    def attach(self, runtime: Runtime) -> Runtime:
        lock = Lock()

        def wrap_tool(tool):
            def run(arguments, contexts):
                with lock:
                    self.tool_calls += 1
                    self._active += 1
                    self.peak_tool_concurrency = max(self.peak_tool_concurrency, self._active)
                try:
                    return tool(arguments, contexts)
                finally:
                    with lock:
                        self._active -= 1

            return run

        meter = self

        class ObservedProvider:
            def __init__(self, provider):
                self.provider = provider

            def count_input(self, config: Inference, payload: str) -> int:
                with lock:
                    meter.count_calls += 1
                return self.provider.count_input(config, payload)

            def generate(self, config: Inference, payload: str, input_tokens: int):
                with lock:
                    meter.llm_calls += 1
                response = self.provider.generate(config, payload, input_tokens)
                with lock:
                    meter.input_tokens += response.usage.input_tokens
                    meter.output_tokens += response.usage.output_tokens
                    meter.estimated_cost_usd += response.usage.cost_usd
                return response

        return replace(
            runtime,
            tools={name: wrap_tool(tool) for name, tool in runtime.tools.items()},
            providers={
                name: ObservedProvider(provider) for name, provider in runtime.providers.items()
            },
        )

    def counts(self) -> dict:
        return {key: value for key, value in asdict(self).items() if key != "_active"} | {
            "provider_cached_tokens": 0,
        }


def measure(
    run: Callable,
    runtime: Runtime,
    case: Case,
    *,
    max_tool_concurrency: int | None = None,
) -> dict:
    meter = Meter()
    observed = meter.attach(runtime)
    violations = []
    error = None
    result = None
    start = perf_counter()
    try:
        result = run(case.inputs, observed)
    except (PreflightError, ExecutionError, KeyError, ValueError, TypeError) as exc:
        error = f"{type(exc).__name__}: {exc}"
        cause = exc.__cause__
        if isinstance(exc, PreflightError):
            violations.append("admission_refused")
        if isinstance(exc, ExecutionError) and isinstance(cause, ExecutionError):
            violations.append("token_limit" if "token limit" in str(cause) else "execution_guard")
    elapsed = (perf_counter() - start) * 1000
    if max_tool_concurrency is not None and meter.peak_tool_concurrency > max_tool_concurrency:
        violations.append("required_concurrency_exceeded")
    value = result.output if isinstance(result, RunResult) else result
    return {
        **meter.counts(),
        "latency_ms": elapsed,
        "complete": error is None,
        "correct": error is None and value == case.expected,
        "expected": case.expected,
        "output": value,
        "error": error,
        "operation_cache_hits": result.cache_hits if isinstance(result, RunResult) else 0,
        "violations": violations,
    }
