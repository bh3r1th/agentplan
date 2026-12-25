# Integrate AgentPlan

Two offline examples exercise the same public compile, optimize, evaluate, approve and enforce path. Run them from the checkout with the locked environment.

```sh
uv run --locked python -m examples.quickstart
uv run --locked --extra langgraph --extra test python -m examples.adoption.academy_demo
```

## Adopt it in an existing LangGraph agent

The example adapts the independently authored LangChain Academy research agent at a pinned commit. The original source and MIT license are included under [the upstream snapshot](../examples/adoption/upstream/README.md). The adaptation keeps the question/answer state and the retrieval fan-out and answer fan-in. It supplies offline backends in place of the original service clients. Both offline retrieval adapters query the same versioned local catalogue, so their pure calls can be coalesced. Independently backed Wikipedia and web searches require separate tool identities and version declarations.

1. Run the existing graph before enabling AgentPlan and capture its historical spans. Pass `--trace-output academy-traces.json` to save the example traces.
2. Inspect the trace with `agentplan-aepm discover academy-traces.json --trace-id TRACE_ID`. Obtain the exact IDs from the input export. A replayable plan also needs a reviewed task contract containing the actual data bindings, versions and permissions.
3. Compile the contract and reconcile the trace with the resulting plan. Benchmark candidates against the verified baseline, then approve one using the registry. The example removes the duplicate catalogue call, drops optional source-index context and validates a compact mock model.
4. Wrap the approved plan using `plan_node`. Translate the host's input and result fields at the boundary. The rest of the host still calls `graph.invoke({"question": ...})` and receives its answer in the same field. The example treats the intermediate context reducer as internal research state.

```python
from agentplan_aepm.adapters.langgraph import plan_node

run_approved = plan_node(registry_path, approved_ref, runtime_factory)

def research(state):
    update = run_approved({"plan_inputs": {"question": state["question"]}})
    return {"answer": update["plan_result"]["output"]}
```

The [example app](../examples/adoption/academy_app.py) registers this callable in place of the bounded research subgraph. Dynamic routing, loops and arbitrary LangGraph reducers belong in the host graph. The adapter opens a registry connection on each invocation and rechecks approval before dispatch.

## Start a new agent

The [expense task](../examples/fixtures/task.json) declares a finite DAG, tool arguments and purity, approved model choices, context references, budgets and dependency versions. The [quickstart](../examples/quickstart.py) compiles that file directly. It qualifies an alternative that runs independent lookups together, removes a redundant lookup and optional context, and uses a cheaper mock model. It enforces the selected revision on an expense that was held out of qualification.

To use your application, implement the named tools and provide a `Runtime` with those tool callables, provider adapters, selected document strings and a current version manifest. Bind stable, versioned implementations. For tools allowed to run in parallel, ensure the host backend is thread-safe. Declare reuse only for pure deterministic calls.

## Trace ingestion contract

Discovery accepts OTLP JSON with `resourceSpans` and flat OpenInference span records. Select one execution from multi-trace exports. Generic telemetry yields an inspection graph and warnings about missing evidence. Chronological edges are illustrative.

To replay against a compiled task, include one span per declared operation with a stable span ID, an explicit node ID, start and end timestamps, and complete parent spans where parents are referenced. Export a list of predecessor node IDs even for roots. Spans can contain envelope instrumentation such as chain or agent spans. Every tool and model operation within the replay scope needs a node binding.

| Field | Purpose |
| --- | --- |
| `agentplan.node.id` | Exact ID in the reviewed plan |
| `agentplan.node.predecessors` | Direct predecessors, including both ordering and data dependencies |
| `openinference.span.kind` | `TOOL`, `RETRIEVER` or `LLM` |
| `tool.name` | Declared tool identity |
| `gen_ai.request.model`, `gen_ai.provider.name` | Declared model and provider identity |

Replay verifies operation identity, complete edge evidence, dependency timing and recorded failure status. It rejects unsupported operations, duplicate identities, and unbound calls. Scope your export to the selected bounded graph so unrelated application activity does not enter the replay. Verify bindings and external dependencies using the application contract. Telemetry establishes which operations occurred and when. It carries no proof of tool purity, argument semantics, data authorization or model behavior.
