# Offline benchmark

Run from the repository root. The command installs the locked dependencies, runs the vertical slice and writes the results and captured spans.

```sh
uv run --locked --extra test python -m examples.benchmark --repeats 5 \
  --output benchmark-results.json --trace-output history-results.json
```

## Captured workload

Six executions of the original serial agent produced 30 OpenTelemetry spans. Discovery recovered four operation nodes and four dependency edges. The trace showed two calls to the employee lookup per decision, a mean of 12.37 ms across those two spans, and 104 duplicate bytes in the 808 bytes of document context per run. The task contract established that the employee calls were equivalent and that the ordering edge from employee lookup to request lookup could be relaxed.

The benchmark ran all nine candidate plans. Each candidate was compared against the baseline on all six fixtures over five repetitions, alternating execution order across pairs. Eligibility required exact-match quality of 1.0, zero per-case quality regression and a mean estimated cost at or below the baseline. Eligible reports were ranked by estimated cost, p95 latency, total token units and plan reference.

## Measured results

| Plan | Exact match | p95 wall time | Mean input / output units | Estimated cost per run |
| --- | ---: | ---: | ---: | ---: |
| Baseline paired with the selected candidate | 100% | 41.33 ms | 1074.5 / 39.3 | $0.004927 |
| Approved combined candidate, `expense:8` | 100% | 21.21 ms | 352.5 / 39.3 | $0.000510 |
| Cheapest shortcut candidate | 83.3% | 41.00 ms | 352.5 / 38.3 | $0.000051 |

The approved candidate parallelized independent lookups, removed a duplicate call, reduced context and substituted the efficient model. The cheapest candidate failed the missing-receipt case in every repetition. The execution guard refused a request to start the decision node before its dependencies completed.

**Measurement basis.** Agent execution and elapsed times were measured locally. Tool and model delays were simulated. The deterministic mock counts UTF-8 bytes as token units and applies synthetic prices. Timing varies across machines and runs. Live Gemini metrics are unavailable because this run had no configured Gemini credentials.

## Targeted versus full revalidation

The expense limit changed from $500 to $350 and the policy document version changed from `2026-01` to `2026-02`. The registry invalidated `expense:8` and denied enforcement. The travel deployment referenced a different policy document.

Both modes used refreshed baselines, the same fixture inputs and gates, and updated expected outcomes where the policy changed. Each pair executed both a baseline and a candidate. The full run reran the expense suite as well as the unrelated travel suite.

| Mode | Deployments | Paired cases | Agent executions | Input / output units | Estimated aggregate cost | Measured wall time |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Targeted | Expense | 30 | 60 | 42,810 / 2,300 | $0.162515 | 1.64 s |
| Full | Expense and travel | 60 | 120 | 85,620 / 4,720 | $0.326230 | 2.87 s |

Both modes passed all their cases and agreed on the affected expense plan. The targeted run approved `expense:12` and cleared the pending job for the deployed expense revision. The $500 expense changed from approval to denial. Two inputs held out from both validation runs confirmed approval at $349 and denial at $351.

## Opt-in Gemini benchmark

From the checkout, preview the three workflows without a key or network calls to Gemini. The model name and USD amounts below are illustrative.

```sh
uv run --locked --extra gemini python -m experiments.gemini \
  --model gemini-example --input-rate 1 --output-rate 4 --budget 1
```

For an authorized run, replace the example with an approved JSON-capable Gemini model, conservative USD rates per million input and output tokens (including thinking), and the approved total USD budget. Set `GEMINI_API_KEY` through a secret store and append `--live`. Use provider-side controls for a hard billing limit. The preflight calculation assumes count requests are free, token ceilings hold, and supplied rates cover all charges. It rejects insufficient estimates before creating the client. It cannot enforce the provider's invoice.

The runner qualifies the original and candidate plans on six tuning fixtures first. It stops if qualification fails. For each of 12 separate held-out expenses it rotates the order of three workflows using the same model and prompt.

| Workflow | Execution |
| --- | --- |
| Original | Serial harness with three tool calls and repeated context |
| Manual static | Handwritten parallel lookups, two tool calls and one policy document |
| AEPM | Approved optimized revision through `Registry.enforce`, including admission time |

The ceiling covers 12 qualification and 36 held-out generations, with up to 48 count requests. Limits are 4,096 input and 1,024 output tokens per generation. The [dry run](release-evidence/gemini-dry-run.json) estimates $0.393216 with the example rates. No live requests were made. Live JSON separates qualification from per-case correctness, latency, usage and estimated cost. Failed calls may incur unreported charges. Any incorrect or incomplete case fails the run.

## Workload monitoring

Run `uv run --locked python -m experiments.workload_shift` to replay the held-out cases with preflight profiles and a trusted monitor. The [results](release-evidence/workload-shift.json) are separate from the unchanged manifest-only study.
