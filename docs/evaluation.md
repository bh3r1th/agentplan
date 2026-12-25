# AgentPlan experimental evaluation

This report records the original comparative study. See the [release-readiness report](release-readiness.md) for the clean rerun after admission and trace hardening.

**Conclusion.** AgentPlan offered no execution-efficiency advantage over the equivalent hand-optimized workflow in this experiment. The manual workflow and Full AgentPlan achieved the same correctness, tool and model call counts, token usage and estimated cost on ordinary inputs. Full AgentPlan added a median **4.54 ms** per request. It did offer a separate lifecycle benefit. For four versioned changes, it blocked obsolete plans, kept dependency-independent deployments eligible, and used **20–67% fewer model calls** than full revalidation. An unannounced workload shift showed the limit of that benefit.

## Reproduction and method

Run from the repository root. The first command regenerates the data and the second renders charts without adding a runtime dependency.

```sh
uv run --locked python -m experiments.run --out experiments/results
uv run --no-project --with matplotlib==3.10.8 python -m experiments.charts --results experiments/results
```

The run used Linux x86-64, Python 3.12.14, an in-memory DuckDB registry, and seed 20260317. The six optimization fixtures were run twice per candidate. Plan selection required exact-match correctness of 100%, zero case-level regression and mean estimated cost no greater than the reference. Passing plans were ranked by estimated cost, latency and token units. All settings were frozen before evaluation.

The final evaluation used 24 held-out inputs disjoint from the optimization fixtures. Of these, 12 were ordinary and 12 were shifted toward missing receipts, with two long, unsupported-category inputs. Seven repetitions gave 84 attempts per configuration per split. Every case/repetition block ran all configurations in a seeded shuffled order. The seven requested configurations and four additional factorial controls produced **1,848 actual executions**. This is a designed synthetic dataset with a transparent policy oracle. It does not represent independent real customers or independent random samples of agent workloads.

The original serial harness and the manual static workflow were native Python controls. The manual workflow reads the current policy, deduplicates the employee lookup, runs its two tool calls concurrently, and uses the efficient model. It shares the tuned model choice with the joint plan to make it a strong static comparator. The ablations use the plan executor. Harness optimization combines parallelism, deduplication and run-local memoization. Context optimization removes duplicated and optional context. Inference optimization substitutes the efficient model. Joint and Full execute the same selected plan. Full adds the registry admission check, and the resilience experiments exercise its lifecycle.

Wall times are end-to-end local measurements, including registry admission for Full. P50 and P95 use nearest ranks. Calls are counted at dispatch, so failures retain the work they incurred. The mock counts UTF-8 bytes as token units and uses artificial delays of 6 ms for tools and 6 or 2 ms for model calls. Costs use fixture prices and exclude tool charges, platform fees, and engineering time. Cached provider tokens and local operation cache hits were zero in every comparative run. The workload makes one generation per completed case, and deduplication removes the duplicated lookup before a cache hit can occur. **There are no live-provider measurements.** Gemini credentials were unavailable, and the mock's quality, token counts, pricing and latency do not establish results for a live model.

## Comparative results

Ordinary inputs completed correctly in all 84 attempts for every configuration. All ordinary configurations made 84 model calls, 84 token-count calls and returned 3,332 output units. There were no runtime violations on this split.

| Configuration | Correct / complete | Tool calls | Input units | P50 ms | P95 ms | Total estimated USD |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 84 / 84 | 252 | 90,097 | 24.86 | 25.75 | 0.413700 |
| Manually optimized static | 84 / 84 | 168 | 29,449 | 8.95 | 11.38 | 0.042777 |
| Harness only | 84 / 84 | 168 | 90,097 | 14.11 | 16.80 | 0.413700 |
| Context only | 84 / 84 | 252 | 29,449 | 26.61 | 29.28 | 0.171108 |
| Inference only | 84 / 84 | 252 | 90,097 | 22.61 | 26.09 | 0.103425 |
| Joint | 84 / 84 | 168 | 29,449 | 9.95 | 11.98 | 0.042777 |
| Full AgentPlan | 84 / 84 | 168 | 29,449 | 13.59 | 17.13 | 0.042777 |

![Held-out latency, input usage, cost and correctness](../experiments/results/comparison.png)

### What each layer contributed

Use the unmodified plan executor as the control for these comparisons. It had a P50 of 26.76 ms and P95 of 30.32 ms, distinct from the native original agent. The extra factorial controls isolate interactions.

| Executor configuration | P50 ms | P95 ms | Tool calls | Input units | Total estimated USD |
| --- | ---: | ---: | ---: | ---: | ---: |
| No optimization | 26.76 | 30.32 | 252 | 90,097 | 0.413700 |
| Harness and context | 14.05 | 16.18 | 168 | 29,449 | 0.171108 |
| Harness and inference | 10.03 | 12.31 | 168 | 90,097 | 0.103425 |
| Context and inference | 22.58 | 25.81 | 252 | 29,449 | 0.042777 |

- **Harness.** It removed 84 tool calls. The median paired latency difference from the executor control was −12.46 ms, with a 95% case-bootstrap interval of [−12.69, −12.19] ms.
- **Context.** It reduced input units by 67.3%. The paired latency difference was −0.09 ms [−0.19, +0.05]. The mock's fixed model delay gives no reason to expect context reduction to materially improve latency here.
- **Inference.** It preserved usage on ordinary inputs and reduced estimated cost by 75% through the synthetic price schedule. The paired latency difference was −4.01 ms [−4.17, −3.83], consistent with the mock's deliberately shorter model delay.
- **Joint and Full.** Joint reduced the original's ordinary estimated cost by 89.7%, but the static workflow achieved exactly the same savings. Joint was +1.02 ms [0.93, 1.11] slower than static. Full was +4.54 ms [4.03, 4.95] slower than static and +3.34 ms [3.14, 3.70] slower than Joint. These intervals resample 12 case blocks with repeats kept together and describe variability within this run.

Generating nine alternatives took 2.64 ms. Tuning took 4.92 s across 108 pairs, 216 generations, and an estimated $0.781460 of mock cost. Ranking took 1.95 ms and registry registration and approval took 138.82 ms. Both shortcut candidates failed the tuning quality gate for missing receipts. The manual arm incurred no automated search cost in this study. Its engineering and testing effort was outside the measurements.

### Negative result under workload shift

Both native workflows completed correctly on all 84 shifted attempts. Each executor configuration, including Full, completed correctly on 70 of 84 attempts (83.3%). All completed answers were correct. The other 14 attempts per configuration were refused at the input token limit before generation. They had already incurred their tool calls. The two long categories had known policy answers, and the native workflows sent them successfully because they had no corresponding input limit. This is a real loss of coverage under the tested contract and explains why the executor configs' lower shifted token spend cannot be compared as a quality-preserving savings.

On shifted inputs, Full had a 13.22/17.07 ms attempt P50/P95 versus 9.00/10.30 ms for static. See the raw results for split-specific all-attempt and completed-only latency, invocation counts and cost. The guard also rejected explicit tests for an unknown node and an out-of-order transition.

## Resilience and lifecycle overhead

Each change started from a freshly qualified three-deployment portfolio, with expense, travel and equipment. The affected set was predicted from the declared dependencies. Both modes used the same revised plans, fixture sets and gates, with three alternating-order trials per scenario. Times below cover paired validation including any repair trial. Manifest diff, invalidation and target selection are measured separately. Qualification reruns the full suite for each selected deployment.

| Change | Targeted deployments | Targeted / full model calls | Targeted / full median validation time | Targeted / full mean estimated USD |
| --- | --- | ---: | ---: | ---: |
| Efficient model behavior changed | Expense, equipment | 48 / 60 | 963 / 1,233 ms | 0.148486 / 0.190478 |
| Shared request schema renamed an argument | Expense, travel | 24 / 36 | 472 / 705 ms | 0.074615 / 0.107118 |
| Expense policy source changed the limit | Expense | 12 / 36 | 232 / 732 ms | 0.032503 / 0.106998 |
| Expense contract required serial execution | Expense | 12 / 36 | 272 / 770 ms | 0.034033 / 0.108528 |
| Workload shift with identical versions | None | 0 / 96 | no validation / 2,066 ms | 0 / 0.289086 |

![Revalidation model calls and elapsed time](../experiments/results/revalidation.png)

Across the four versioned changes, enforcement refused all six affected old deployment revisions using both the current and stale runtime manifests. No tools or models were invoked in those refusals. The six unaffected deployment checks with the current runtime succeeded. Targeted and full revalidation agreed on all affected outcomes. Requalified deployments subsequently passed enforcement on held-out ordinary inputs.

- The changed efficient model dropped the receipt check. A straightforward refresh failed quality validation. Both modes incurred that failed trial and qualified a repair using the reference model. Static returned an incorrect decision on the missing-receipt probe.
- The shared tool's changed argument name broke the unmodified static workflow. Recompiling the binding restored correctness for expense and travel. Equipment used a separate tool contract and remained eligible.
- Static adapted successfully to the replacement policy document because it reads the current source on each execution. AgentPlan added the explicit qualification record and proof that travel and equipment remained eligible. It did not improve the observed decision on this static probe.
- The changed execution requirement was visible to lifecycle management after publication of a tracked prompt/contract version. The replacement dispatched one tool at a time. Before publication, both the existing approved plan and the manual static workflow reached two simultaneous tool calls, violating the new external requirement. AgentPlan has no detector for unstated execution requirements.
- Distribution shift produced no dependency event. Targeted work was zero because there was no signal. The affected workload still needed validation. The externally triggered full evaluation attempted 108 agent executions and completed 96; it exposed the long-input failures and qualified none of the three plans on the expanded suite. That result alone did not invalidate deployed revisions.

Version diffs and invalidation took 18–29 ms for the four published changes. Target selection took about 1–1.5 ms and preparing revisions for the entire portfolio took about 5–7 ms. Recording replacements and probing them took 32–93 ms. These costs are excluded from the validation-time comparison because they are reported separately. Savings depend on dependency fan-out, fixture cost and whether version evidence reflects the changes. The experiment supplies the revised tool bindings, execution contract and model repair explicitly. It measures selection and requalification work, with operator engineering time outside the totals. The small portfolio, single policy domain and mocked model limit generalization.

### Defect found and fixed

Before the fix, renaming the request node and deleting its mandatory ordering edge produced a passing report. The order check skipped missing node IDs. Validation now rejects removal or renaming of either endpoint of a mandatory edge, and optimization preserves those endpoints during deduplication. The captured rename probe was rejected before either plan executed. The new regression tests cover admission and candidate generation.

## Data and charts

- [Run parameters and summaries](../experiments/results/summary.json)
- [Tuning and held-out input definitions](../experiments/results/workload.json)
- [Per-execution comparisons](../experiments/results/comparative.jsonl) and [optimization reports](../experiments/results/optimization.json)
- [Per-trial revalidation](../experiments/results/revalidation-trials.jsonl), [paired validation samples](../experiments/results/revalidation.jsonl), and [enforcement and static probes](../experiments/results/probes.jsonl)
- [Protocol](../experiments/protocol.md)
