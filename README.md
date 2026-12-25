# AgentPlan

Experimental open-source software for evaluating bounded agent workflows.

See the [independent v0.1.0 release review](RELEASE_READINESS.md) for the current release verdict.

AgentPlan manages versioned execution plans for AI agents. It borrows the baseline and approval workflow from SQL Plan Management. Evaluate changes to tool execution, context and model settings together, then enforce the revisions that satisfy quality and operational constraints.

## Install from PyPI

Use Python 3.11–3.13 in a fresh virtual environment.

```sh
python -m pip install agentplan-aepm==0.1.0
python -c "import agentplan_aepm; print(agentplan_aepm.__version__)"
agentplan-aepm --help
```

[PyPI package](https://pypi.org/project/agentplan-aepm/0.1.0/) · [Release files and checksums](https://github.com/bh3r1th/agentplan/releases/tag/v0.1.0)

Benchmarks are synthetic. Live Gemini performance remains unverified. Production suitability has not been established.

## Quickstart

From this checkout with Python 3.11 or later and uv, run either example without credentials. Examples are included in the source archive. The PyPI name `agentplan` currently belongs to a [different project](https://pypi.org/project/agentplan/).

```sh
uv run --locked python -m examples.quickstart
uv run --locked --extra test --extra langgraph python -m examples.adoption.academy_demo
```

The first example compiles a new declarative task. The second captures and adopts a pinned LangChain Academy agent with offline backends. See the [integration guide](docs/integration.md) and [public API and CLI](docs/api.md).

## Try the offline workflow

Python 3.11 or later and [uv](https://docs.astral.sh/uv/) are required. Run this from a checkout. It installs the locked dependencies and runs the entire offline demo.

```sh
uv run --locked --extra test python -m examples.benchmark --repeats 5 \
  --output benchmark-results.json --trace-output history-results.json
```

The demo captures OpenTelemetry spans from the original serial expense agent, discovers its execution graph and verifies it against the task contract. It benchmarks all alternatives, selects the best eligible plan and executes it through the registry. It then changes the expense limit, blocks the invalidated revision and compares targeted revalidation of the affected plan with a full run across the expense and travel plans. The replacement runs on two previously unseen expense amounts.

Elapsed times are local wall-clock measurements with simulated component delays. Mock token units are UTF-8 bytes and costs use synthetic prices. See the [measured results](docs/benchmark.md) and [engineering review](docs/review.md).

Run the full automated suite with `uv run --locked --all-extras python -m pytest`.

## Experimental evaluation

The [experimental report](docs/evaluation.md) compares seven configurations on held-out workloads, measures the three optimization layers separately, and tests targeted versus full revalidation. It includes reproduction commands, raw results and comparison charts.

See [workload eligibility and monitoring](docs/api.md#workload-eligibility-and-monitoring) for preflight routing and targeted revalidation with unchanged dependency versions. The [Gemini benchmark](docs/benchmark.md#opt-in-gemini-benchmark) defaults to a dry run.

## CLI workflow

Activate the project environment and run the commands from the repository root. The runtime factory loads trusted application code that binds the plan to actual tool functions, model adapters, documents and dependency versions.

```sh
source .venv/bin/activate

agentplan-aepm discover examples/fixtures/trace.json
agentplan-aepm compile examples/fixtures/task.json --registry demo.duckdb
agentplan-aepm optimize expense:1 --alternatives examples/fixtures/alternatives.json --registry demo.duckdb
agentplan-aepm explain expense:8 --registry demo.duckdb

PYTHONPATH=. agentplan-aepm validate expense:1 expense:8 examples/fixtures/cases.json \
  --runtime examples.policy_agent:runtime --repeats 5 --approve --registry demo.duckdb
agentplan-aepm compare expense:8 --registry demo.duckdb

PYTHONPATH=. agentplan-aepm enforce expense:8 examples/fixtures/input.json \
  --runtime examples.policy_agent:runtime --registry demo.duckdb

agentplan-aepm invalidate examples/fixtures/change.json --registry demo.duckdb
agentplan-aepm invalidate --registry demo.duckdb
```

In a fresh registry, `expense:8` is the combined candidate using the efficient mock model. For an existing registry, use the candidate reference printed by `optimize`. Candidate revisions remain ineligible for enforced execution until `validate --approve` succeeds. Failed validation stores a rejected revision and exits with status 2.

- **Discover** accepts OTLP JSON `resourceSpans` exports and flat OpenInference span JSON. Use `--trace-id` to select one execution in a multi-trace export. Generic traces yield a topology for inspection. Supply a compiled JSON plan with `--replay` to reconcile a complete trace carrying AgentPlan node and predecessor identifiers with that plan. The integration guide documents required operation spans and timestamps.
- **Compile** accepts named data bindings, control edges, context selections, tool contracts, inference settings, limits and dependency versions. The [example task](examples/fixtures/task.json) is a complete input.
- **Validate** runs paired cases with exact JSON matching by default. Supply a JSON file to `--gates` to configure `min_quality`, `max_case_quality_drop`, `max_p95_ms`, `max_mean_cost_usd`, `max_p95_ratio` or `max_mean_cost_ratio`. The Python API also accepts a custom scorer and scorer ID.
- **Invalidate** accepts a change such as `{"kind":"context","name":"expense-policy","version":"2026-02"}` or diffs complete `--previous` and `--current` JSON version manifests. The manifest maps keys such as `context:expense-policy` and `model:mock/reference` to version strings. A missing key in the current manifest represents a removal.
- **Revalidate** by compiling a newer revision with current dependencies and benchmarking it against a suitable baseline. Use `validate --approve --revalidates NAME:VERSION` to resolve pending work for an invalidated revision. Requalification retains the prior fixture inputs, scorer and quality gates. Targeted revalidation runs the complete suite of each affected deployment. Incomplete dependency coverage can require revalidating the whole portfolio.

## Integrate an agent

Supply a `Runtime` with named tools (callables taking a JSON argument dictionary and a tuple of document strings), provider adapters, versioned documents and a deployment version manifest. A provider implements `count_input(config, payload)` and `generate(config, payload, input_tokens)`. Example implementations are in [providers.py](src/agentplan_aepm/providers.py) and [policy_agent.py](examples/policy_agent.py).

Install the `gemini` extra to use `GeminiProvider` with the Gemini Developer API. Configure `GEMINI_API_KEY` through your deployment's secret store, pass a price table for the models you permit, and bind the adapter under the plan's provider name.

```python
from agentplan_aepm.providers import GeminiProvider, Price

# Supply current prices in USD per million input and output tokens.
provider = GeminiProvider(prices={model_name: Price(input_price, output_price)})
```

The adapter includes the plan prompt as a text prefix so Gemini counts the same content it later receives for generation. The generation call uses the plan's output limit. Costs are estimates based on returned usage and the supplied price table. Use a Gemini model that supports JSON responses and the requested token limits.

The `langgraph` extra supports using [plan_node](src/agentplan_aepm/adapters/langgraph.py) as a `StateGraph` node. It accepts state under `plan_inputs` and returns a serialized result under `plan_result`. OpenTelemetry spans use the host application's tracer provider and exporter.

## Operational scope

The v1 IR supports finite DAGs, run-local caching, explicit versioned dependency manifests and a single explicit fallback. Use trusted, versioned implementations and isolated fixtures for benchmarking. Tools need their own I/O timeouts, authorization and sandboxing where appropriate. The registry uses embedded DuckDB with one owning process for writes. Read [the architecture](docs/architecture.md) for design decisions and trust boundaries. See the [release notes](docs/releases/0.1.0.md) and [readiness report](docs/release-readiness.md) for v0.1.0 verification.

MIT licensed.
