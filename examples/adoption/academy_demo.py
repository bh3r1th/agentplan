"""Capture, replay, optimize and enforce the Academy research graph offline."""

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agentplan_aepm.adapters.langgraph import plan_node
from agentplan_aepm.compiler import Task, compile_task
from agentplan_aepm.discovery import discover
from agentplan_aepm.ir import Inference, canonical
from agentplan_aepm.optimize import ModelAlternative, optimize
from agentplan_aepm.providers import MockProvider, Price
from agentplan_aepm.registry import Registry
from agentplan_aepm.runtime import Runtime
from agentplan_aepm.validation import Case, Gates, select_best, validate
from examples.adoption.academy_app import ANSWER_TEMPLATE, State, build_graph

FACTS = {
    "Which planet is known as the Red Planet?": "Mars",
    "What is the SI unit of force?": "Newton",
    "What is the SI unit of power?": "Watt",
    "What is the SI unit of pressure?": "Pascal",
}
CONTEXT = {
    "answer-guide": "Return only the answer field from a matching evidence record.",
    "source-index": "The local catalogue labels these records as educational science facts. "
    "The original two retrieval channels in this offline deployment point to the same catalogue.",
}
REFERENCE = Inference(
    provider="mock",
    model="reference",
    prompt_id="academy-answer",
    system_prompt=ANSWER_TEMPLATE,
)


def contract():
    return Task.model_validate(
        {
            "name": "academy-research",
            "inputs": ["question"],
            "output": "generate_answer",
            "tools": [
                {
                    "name": "catalogue_search",
                    "version": "1",
                    "arguments": ["question"],
                    "pure": True,
                    "reusable": True,
                }
            ],
            "steps": [
                *[
                    {
                        "id": name,
                        "kind": "tool",
                        "tool": "catalogue_search",
                        "bindings": {"question": {"source": "input", "ref": "question"}},
                    }
                    for name in ("search_web", "search_wikipedia")
                ],
                {
                    "id": "generate_answer",
                    "kind": "model",
                    "inference": REFERENCE,
                    "bindings": {
                        "question": {"source": "input", "ref": "question"},
                        "web": {"source": "node", "ref": "search_web"},
                        "wiki": {"source": "node", "ref": "search_wikipedia"},
                    },
                    "context": [
                        {"name": "answer-guide"},
                        {"name": "source-index", "optional": True},
                    ],
                },
            ],
            "limits": {
                "permitted_tools": ["catalogue_search"],
                "permitted_models": ["mock/reference", "mock/compact"],
                "max_parallel": 2,
            },
            "parallelism": 2,
            "dependencies": [{"kind": "context", "name": name, "version": "1"} for name in CONTEXT]
            + [
                {"kind": "prompt", "name": REFERENCE.prompt_id, "version": "1"},
                {"kind": "model", "name": REFERENCE.model_id, "version": "1"},
            ],
        }
    )


def demonstrate(trace_output: Path | None = None) -> dict:
    searchable = dict(FACTS)
    tool_calls = 0
    lock = Lock()

    def retrieve(arguments, documents):
        nonlocal tool_calls
        with lock:
            tool_calls += 1
        question = arguments["question"]
        return canonical({"question": question, "answer": searchable[question]})

    def respond(config, payload):
        wire = json.loads(payload)
        if CONTEXT["answer-guide"] not in wire["context"]:
            return "Missing answer guide"
        arguments = wire["arguments"]
        records = [json.loads(arguments[source]) for source in ("web", "wiki")]
        if config.model == "reference" and records[0] != records[1]:
            return "Conflicting evidence"
        record = records[0]
        return record["answer"] if record["question"] == arguments["question"] else "Unknown"

    provider = MockProvider(respond, {"reference": Price(4, 12), "compact": Price(1, 3)})
    runtime = Runtime(
        tools={"catalogue_search": retrieve},
        contexts=dict(CONTEXT),
        providers={"mock": provider},
        versions={
            "tool:catalogue_search": "1",
            "model:mock/reference": "1",
            "model:mock/compact": "1",
            "prompt:academy-answer": "1",
            **{f"context:{name}": "1" for name in CONTEXT},
        },
    )

    telemetry = TracerProvider()
    exporter = InMemorySpanExporter()
    telemetry.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = telemetry.get_tracer("academy.offline")

    def search(node_id):
        def call(question: str) -> str:
            with tracer.start_as_current_span(
                node_id,
                attributes={
                    "openinference.span.kind": "TOOL",
                    "tool.name": "catalogue_search",
                    "agentplan.node.id": node_id,
                    "agentplan.node.predecessors": (),
                },
            ):
                return retrieve({"question": question}, ())

        return call

    def answer(question: str, documents: Sequence[str]) -> str:
        with tracer.start_as_current_span(
            "generate_answer",
            attributes={
                "openinference.span.kind": "LLM",
                "gen_ai.request.model": "reference",
                "gen_ai.provider.name": "mock",
                "agentplan.node.id": "generate_answer",
                "agentplan.node.predecessors": ("search_web", "search_wikipedia"),
            },
        ) as span:
            payload = canonical(
                {
                    "arguments": {"question": question, "web": documents[0], "wiki": documents[1]},
                    "context": tuple(CONTEXT.values()),
                }
            )
            result = provider.generate(REFERENCE, payload, provider.count_input(REFERENCE, payload))
            span.set_attribute("gen_ai.usage.input_tokens", result.usage.input_tokens)
            assert isinstance(result.value, str)
            return result.value

    web, wikipedia = search("search_web"), search("search_wikipedia")
    application = build_graph(web, wikipedia, answer)
    cases = tuple(
        Case(id=f"academy-{index}", inputs={"question": question}, expected=value)
        for index, (question, value) in enumerate(FACTS.items())
    )
    try:
        history_ids = []
        for case in cases[:-1]:
            with tracer.start_as_current_span("agentplan.run") as span:
                original = application.invoke({"question": case.inputs["question"]})
                if original["answer"] != case.expected:
                    raise RuntimeError("Academy baseline did not answer the fixture")
                history_ids.append(f"0x{span.get_span_context().trace_id:032x}")
        export = {"spans": [json.loads(span.to_json()) for span in exporter.get_finished_spans()]}
        observed_calls = tool_calls
    finally:
        telemetry.shutdown()
    if trace_output is not None:
        trace_output.write_text(json.dumps(export, indent=2) + "\n", encoding="utf-8")

    declared = compile_task(contract())
    history = [discover(export, declared.name, trace_id=trace_id) for trace_id in history_ids]
    reconciled = [
        discover(export, declared.name, trace_id=trace_id, replay=declared)
        for trace_id in history_ids
    ]
    baseline = reconciled[0].plan
    candidates = optimize(
        baseline,
        2,
        alternatives=(
            ModelAlternative(
                provider="mock",
                model="compact",
                version="1",
            ),
        ),
    )
    reports = tuple(
        validate(baseline, candidate, cases[:-1], runtime, Gates(max_mean_cost_ratio=1))
        for candidate in candidates
    )
    best = select_best(reports)
    chosen = next(candidate for candidate in candidates if candidate.ref == best.candidate)
    with TemporaryDirectory(dir=Path.cwd(), prefix=".academy-") as directory:
        database = str(Path(directory) / "plans.duckdb")
        with Registry(database) as store:
            store.put(baseline, *candidates)
            store.record(best, approve=True)
        invoke_plan = plan_node(database, chosen.ref, lambda: runtime)

        def managed(state: State) -> State:
            result = invoke_plan({"plan_inputs": {"question": state["question"]}})
            value = result["plan_result"]["output"]
            assert isinstance(value, str)
            return {"answer": value}

        adopted = build_graph(web, wikipedia, answer, managed=managed)
        before_managed = tool_calls
        actual = adopted.invoke({"question": cases[-1].inputs["question"]})["answer"]
        managed_calls = tool_calls - before_managed
    assert actual == cases[-1].expected
    assert observed_calls == 2 * len(history_ids) and managed_calls == 1
    assert {"deduplicate", "reduce-context", "select-model:mock/compact"} <= set(chosen.changes)
    assert best.baseline_metrics is not None and best.candidate_metrics is not None
    return {
        "scenario": "LangChain Academy research graph with offline adapters",
        "historical_runs": len(history_ids),
        "historical_edges": sorted(history[0].plan.graph().edges),
        "approved": chosen.ref.model_dump(),
        "changes": chosen.changes,
        "held_out_answer": actual,
        "retrieval_calls_per_run": {
            "original": observed_calls // len(history_ids),
            "managed": managed_calls,
        },
        "mean_mock_input_units": {
            "original": best.baseline_metrics.mean_input_tokens,
            "managed": best.candidate_metrics.mean_input_tokens,
        },
        "mean_estimated_mock_cost_usd": {
            "original": best.baseline_metrics.mean_cost_usd,
            "managed": best.candidate_metrics.mean_cost_usd,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace-output", type=Path)
    options = parser.parse_args()
    print(json.dumps(demonstrate(options.trace_output), indent=2))


if __name__ == "__main__":
    main()
