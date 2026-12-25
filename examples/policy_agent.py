"""Synthetic expense-policy decision agent with offline runtimes."""

import json
from math import isfinite
from time import sleep

from opentelemetry.trace import Tracer

from agentplan_aepm.ir import Inference, canonical
from agentplan_aepm.providers import MockProvider, Price
from agentplan_aepm.runtime import Runtime

POLICY = {
    "maximum_usd": 500,
    "allowed_categories": ["equipment", "travel"],
    "eligible_employment": ["employee"],
}
EMPLOYMENT = {
    "active": {"status": "employee", "has_receipt": True},
    "contractor": {"status": "contractor", "has_receipt": True},
    "no-receipt": {"status": "employee", "has_receipt": False},
}


def employee(arguments: dict, context: tuple[str, ...]) -> dict:
    sleep(0.006)
    return EMPLOYMENT[arguments["person"]]


def request(arguments: dict, context: tuple[str, ...]) -> dict:
    sleep(0.006)
    amount = arguments["amount"]
    category = arguments["category"]
    if (
        type(amount) not in (int, float)
        or amount < 0
        or (isinstance(amount, float) and not isfinite(amount))
    ):
        raise ValueError("expense amount must be a finite nonnegative number")
    if not isinstance(category, str) or not category:
        raise ValueError("expense category must be a nonempty string")
    return {"amount": amount, "category": category}


def decision(config: Inference, payload: str) -> dict:
    sleep(0.006 if config.model == "reference" else 0.002)
    data = json.loads(payload)
    policy = next(json.loads(doc) for doc in data["context"] if doc.startswith("{"))
    args = data["arguments"]
    profile, expense = args["employee"], args["request"]
    if profile != args["audit"]:
        return {"action": "review", "reason": "inconsistent-record"}
    if profile["status"] not in policy["eligible_employment"]:
        return {"action": "deny", "reason": "ineligible"}
    if not profile["has_receipt"] and config.model != "shortcut":
        return {"action": "review", "reason": "missing-receipt"}
    if expense["category"] not in policy["allowed_categories"]:
        return {"action": "deny", "reason": "category"}
    if expense["amount"] > policy["maximum_usd"]:
        return {"action": "deny", "reason": "limit"}
    return {"action": "approve", "reason": "eligible"}


def historical_expense(inputs: dict, config: Runtime, inference: Inference, tracer: Tracer) -> dict:
    """Run the original serial harness, independently of the plan executor."""
    provider = config.providers[inference.provider]
    with tracer.start_as_current_span("agentplan.run"):
        with tracer.start_as_current_span(
            "lookup",
            attributes={
                "agentplan.node.id": "lookup",
                "agentplan.node.predecessors": (),
                "openinference.span.kind": "TOOL",
                "tool.name": "employee",
            },
        ):
            profile = config.tools["employee"]({"person": inputs["person"]}, ())
        with tracer.start_as_current_span(
            "audit",
            attributes={
                "agentplan.node.id": "audit",
                "agentplan.node.predecessors": (),
                "openinference.span.kind": "TOOL",
                "tool.name": "employee",
            },
        ):
            audit = config.tools["employee"]({"person": inputs["person"]}, ())
        with tracer.start_as_current_span(
            "request",
            attributes={
                "agentplan.node.id": "request",
                "agentplan.node.predecessors": ("lookup",),
                "openinference.span.kind": "TOOL",
                "tool.name": "request",
            },
        ):
            expense = config.tools["request"](
                {"amount": inputs["amount"], "category": inputs["category"]}, ()
            )
        with tracer.start_as_current_span(
            "decision",
            attributes={
                "agentplan.node.id": "decision",
                "agentplan.node.predecessors": ("lookup", "audit", "request"),
                "openinference.span.kind": "LLM",
                "gen_ai.request.model": inference.model,
                "gen_ai.provider.name": inference.provider,
            },
        ) as span:
            policy = config.contexts["expense-policy"]
            documents = (policy, policy, config.contexts["historical-faq"])
            span.set_attribute(
                "agentplan.context.bytes", sum(len(doc.encode()) for doc in documents)
            )
            span.set_attribute("agentplan.context.duplicate_bytes", len(policy.encode()))
            payload = canonical(
                {
                    "arguments": {"employee": profile, "audit": audit, "request": expense},
                    "context": documents,
                }
            )
            tokens = provider.count_input(inference, payload)
            result = provider.generate(inference, payload, tokens)
            span.set_attribute("gen_ai.usage.input_tokens", result.usage.input_tokens)
            span.set_attribute("gen_ai.usage.output_tokens", result.usage.output_tokens)
            span.set_attribute("agentplan.cost.estimated_usd", result.usage.cost_usd)
            return result.value


def runtime() -> Runtime:
    return Runtime(
        tools={"employee": employee, "request": request},
        providers={
            "mock": MockProvider(
                decision,
                {"reference": Price(4, 16), "efficient": Price(1, 4), "shortcut": Price(0.1, 0.4)},
            )
        },
        contexts={
            "expense-policy": json.dumps(POLICY),
            "travel-policy": json.dumps({**POLICY, "maximum_usd": 750}),
            "historical-faq": "FAQ " * 150,
        },
        versions={
            "tool:employee": "1",
            "tool:request": "1",
            "context:expense-policy": "2026-01",
            "context:travel-policy": "2026-01",
            "context:historical-faq": "1",
            "prompt:expense-decision": "1",
            "model:mock/reference": "1",
            "model:mock/efficient": "1",
            "model:mock/shortcut": "1",
        },
    )
