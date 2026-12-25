import json
from dataclasses import replace
from threading import Barrier
from types import SimpleNamespace

from conftest import FIXTURES
from google import genai
from langgraph.graph import END, START, StateGraph
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from typer.testing import CliRunner

from agentplan_aepm import runtime as runtime_module
from agentplan_aepm.adapters.langgraph import PlanState, plan_node
from agentplan_aepm.cli import app
from agentplan_aepm.discovery import discover
from agentplan_aepm.providers import GeminiProvider, Price
from agentplan_aepm.registry import Registry
from agentplan_aepm.runtime import execute_candidate
from agentplan_aepm.validation import validate


def test_cli_lifecycle(tmp_path):
    runner = CliRunner()
    config = ["--registry", str(tmp_path / "registry.duckdb")]
    factory = ["--runtime", "examples.policy_agent:runtime"]

    def cli(*args, code=0):
        result = runner.invoke(app, args=[str(arg) for arg in args])
        assert result.exit_code == code, (result.output, result.exception)
        return json.loads(result.stdout)

    topology = cli("discover", FIXTURES / "trace.json")
    assert not topology["plan"]["executable"]
    plan = cli("compile", FIXTURES / "task.json", *config)
    assert plan["name"] == "expense"
    assert cli("explain", "expense:1", *config)["status"] == "candidate"
    revisions = cli(
        "optimize", "expense:1", "--alternatives", FIXTURES / "alternatives.json", *config
    )
    efficient = next(r for r in revisions if "select-model:mock/efficient" in r["changes"])
    candidate = f"expense:{efficient['ref']['version']}"
    shortcut = next(r for r in revisions if "select-model:mock/shortcut" in r["changes"])
    bad = f"expense:{shortcut['ref']['version']}"
    assert (
        cli(
            "validate",
            "expense:1",
            bad,
            FIXTURES / "cases.json",
            "--approve",
            *factory,
            *config,
            code=2,
        )["status"]
        == "rejected"
    )
    assert cli(
        "validate", "expense:1", candidate, FIXTURES / "cases.json", "--approve", *factory, *config
    )["passed"]
    assert cli("compare", candidate, *config)["passed"]
    assert (
        cli("enforce", candidate, FIXTURES / "input.json", *factory, *config)["output"]["action"]
        == "approve"
    )
    assert cli("invalidate", FIXTURES / "change.json", *config)
    assert cli("explain", candidate, *config)["status"] == "invalidated"


def test_langgraph_executes_via_approval_boundary(tmp_path, plan, cases, runtime_config):
    path = str(tmp_path / "langgraph.duckdb")
    with Registry(path) as store:
        store.put(plan)
        store.record(validate(plan, plan, cases[:1], runtime_config), approve=True)
    builder = StateGraph(PlanState)
    builder.add_node("execute", plan_node(path, plan.ref, lambda: runtime_config))
    builder.add_edge(START, "execute")
    builder.add_edge("execute", END)
    result = builder.compile().invoke({"plan_inputs": cases[0].inputs})
    assert result["plan_result"]["output"] == cases[0].expected


def test_parallel_execution_and_otel_replay(monkeypatch, candidates, cases, runtime_config):
    optimized = next(p for p in candidates if {"parallelize", "deduplicate"} <= set(p.changes))
    barrier = Barrier(2)

    def synchronized(f):
        def run(args, context):
            barrier.wait(timeout=5)
            return f(args, context)

        return run

    config = replace(
        runtime_config,
        tools={name: synchronized(tool) for name, tool in runtime_config.tools.items()},
    )
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(runtime_module, "tracer", provider.get_tracer("test"))
    try:
        assert execute_candidate(optimized, cases[0].inputs, config).output == cases[0].expected
        spans = exporter.get_finished_spans()
        export = [json.loads(span.to_json()) for span in spans]
        assert len({span.context.trace_id for span in spans}) == 1
        assert "system_prompt" not in json.dumps(export)
        assert "expense-policy" not in json.dumps(export)
        replay = discover(export, "trace", replay=optimized)
        assert replay.plan.ref == optimized.ref
        assert all(observation.elapsed_ms > 0 for observation in replay.observations)
    finally:
        provider.shutdown()


def test_gemini_adapter_sends_exact_counted_request_and_estimates_cost(monkeypatch, plan):
    import pytest

    calls = []
    output_count = 6

    def count_tokens(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(total_tokens=25)

    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            text='{"action":"approve"}',
            usage_metadata=SimpleNamespace(
                prompt_token_count=25, candidates_token_count=output_count, thoughts_token_count=2
            ),
        )

    monkeypatch.setattr(
        genai,
        "Client",
        lambda **kwargs: SimpleNamespace(
            models=SimpleNamespace(count_tokens=count_tokens, generate_content=generate_content)
        ),
    )
    config = plan.nodes[-1].inference.model_copy(
        update={"provider": "gemini", "model": "gemini-test"}
    )
    provider = GeminiProvider({"gemini-test": Price(2, 4)}, api_key="unit-test-placeholder")
    count = provider.count_input(config, '{"arguments":{},"context":[]}')
    response = provider.generate(config, '{"arguments":{},"context":[]}', count)
    assert response.value == {"action": "approve"}
    assert response.usage.input_tokens == 25 and response.usage.output_tokens == 8
    assert response.usage.cost_usd == 82 / 1e6
    assert calls[0]["contents"] == calls[1]["contents"]
    assert calls[1]["config"].max_output_tokens == config.max_output_tokens
    output_count = None
    with pytest.raises(ValueError, match="output token usage"):
        provider.generate(config, "{}", count)
