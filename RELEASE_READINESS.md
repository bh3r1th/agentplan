# AgentPlan v0.1.0 independent release review

**Final verdict — NO-GO for a public v0.1.0 release.** The configured PyPI distribution name is already assigned to a separate project. A read-only lookup returned `agentplan` version 0.9.0 with `fraction12/agentplan` as its source repository. Local build and verification cannot resolve distribution ownership. A maintainer must choose and verify an available distribution name or establish legitimate publishing access. No publication or tag was attempted. [PyPI project](https://pypi.org/project/agentplan/)

## Findings and disposition

Severity reflects the impact on a release or an approved run. Findings marked fixed were reproduced against the previous implementation and are covered by regression tests in the reviewed revision.

| Severity | Finding | Disposition |
| --- | --- | --- |
| **CRITICAL** | Publication under the configured distribution name reaches an unrelated project. | **Open.** Requires a maintainer decision on distribution identity. The Python import and CLI can retain their names if the distribution is renamed. |
| **HIGH** | A passing candidate replaced required employee and audit producers with constants and approved an ineligible expense outside its one-case suite. | **Fixed.** Require preserved data producers, bindings, output and prompt contract. A removed reusable call needs an equivalent retained call. Explicit requalification can accommodate a versioned tool argument rename while preserving bound values. Individual model token ceilings and reuse declarations are protected. |
| **HIGH** | The optimizer reversed two effectful calls by parallelizing their pure prerequisites. The final output and fixture score were unchanged. | **Fixed.** Optimization and approval project effectful dispatch order through the same scheduler the executor uses. They reject a reversal even if the final answer would match. |
| **HIGH** | A separately approved fallback that passed only on a happy-path case returned the wrong decision on a case covered by the primary. | **Fixed.** Fallback needs passing evidence for the primary's fixture suite, scorer and paired samples. Its results must meet the primary's quality, latency and cost gates. The regular lifecycle and context checks still apply. |
| **HIGH** | Requalification accepted an evaluation that began before invalidation when the dependency version changed away and then returned to its original value. | **Fixed.** A replacement evaluation must begin after its pending invalidation events. Repeated notifications for the same event leave that boundary intact. |
| **HIGH** | Mutable bindings could change during evaluation and the report fingerprint could describe a plan that the evaluator never ran. | **Fixed.** Evaluation snapshots both plans before executing any cases and binds evidence to those snapshots. The registry refuses approval if the stored artifact differs. |
| **HIGH** | Slash-bearing provider IDs could alias a different provider/model pair in the model allowlist and dependency ledger. | **Fixed.** Provider IDs reserve the slash delimiter. Model IDs can still contain slashes, such as model resource paths. |
| **MEDIUM** | Replay could mistake a normalized name for the exact instrumented identity or accept successful operation spans inside a failed host envelope. | **Fixed.** Instrumented identities must match exactly, and failed spans anywhere in the selected replay trace prevent replay. Generic trace discovery remains an inspection aid. |
| **MEDIUM** | Gemini SDK tests and offline adoption examples do not establish live-provider correctness or cost. Hosted CI has not been observed. | **Open evidence gaps.** Gemini SDK calls are mocked, and the LangGraph adoption injects offline search and model backends. |
| **MEDIUM** | A workload shift with unchanged dependency versions generates no targeted revalidation. The input ceiling reduces completion for oversized inputs. | **Open product limits.** The comparative study reproduced both outcomes. A host monitoring signal or a full evaluation is needed to detect that shift. |
| **MEDIUM** | The executor cannot enforce tool truthfulness, revoke a run already admitted, reverse earlier effects or attest model identity from host-supplied versions. | **Known trust boundary.** Run the registry and evaluator as trusted control-plane code. Expose only the governed invocation interface to an agent. Operators are responsible for sandboxing, I/O deadlines and idempotence. |
| **LOW** | Small local synthetic measurements vary with scheduling and omit real provider and operations costs. | **Known measurement limit.** Tables report the actual rerun independently of archived timing. Runtime model usage and USD columns are derived from mock byte counts and fixture prices. |

[Regression tests](tests/test_principal_review.py) · [Runtime and admission](src/agentplan/runtime.py) · [Evaluation and policy checks](src/agentplan/validation.py) · [Registry](src/agentplan/registry.py)

## Verified capabilities

- **Execution and discovery.** Declarative artifacts compile to bounded, executable DAGs. A real LangGraph example using the pinned Academy graph and offline backends captured three historical runs. Its approved graph made one catalogue lookup instead of two and answered the held-out question correctly. The new declarative expense example reduced four operations to three and passed its held-out decision. Arbitrary telemetry yields an incomplete inspection graph until a reviewed executable contract and matching operation evidence exist.
- **Optimization and cross-layer integration.** Candidate generation combines dependency-aware scheduling, exact reusable-call coalescing, context pruning and allowlisted model substitution within the same plan. Required graph order, bindings, nodes, documents and per-operation limits are checked before evaluation. Runtime token counts depend on the resulting bound data and context. Paired quality and cost gates apply to the combined outcome. Fixture success does not establish semantic equivalence on every input.
- **Enforcement and evolution.** The registry admits the approved artifact with matching evaluation evidence, dependency versions and context bytes, then executes its bounded snapshot. Tests exercise out-of-order admission, refused invalidated calls, concurrent invalidation, run-local memoization, same-version context drift and fallback. `execute_candidate`, arbitrary Python tools, registry writers and report creation belong to the trusted control plane. They cannot be exposed as alternate execution paths for an untrusted agent.
- **Release artifacts.** The public package provides the existing Python and CLI interfaces, typed distributions, a lockfile, CI configuration, and source and wheel builds. Packaging is reviewable locally. The PyPI distribution identity remains unresolved.

## Post-fix benchmark results

The fresh run used the archived protocol, frozen optimization fixtures and disjoint held-out inputs. It executed 1,848 comparative attempts and 30 revalidation trials on the reviewed code. The selected revision and all non-timing comparative and revalidation metrics matched the archive. Timings are new local wall-clock measurements with simulated delays. Token counts below are mock UTF-8 byte units and USD is calculated from synthetic prices. Gemini was not measured.

| Ordinary held-out workload | Correct / attempts | P50 / P95 ms | Tool / model calls | Input units | Estimated total USD |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original | 84 / 84 | 25.07 / 25.86 | 252 / 84 | 90,097 | 0.413700 |
| Manual static | 84 / 84 | 9.13 / 11.63 | 168 / 84 | 29,449 | 0.042777 |
| Harness only | 84 / 84 | 14.71 / 18.01 | 168 / 84 | 90,097 | 0.413700 |
| Context only | 84 / 84 | 27.67 / 33.30 | 252 / 84 | 29,449 | 0.171108 |
| Inference only | 84 / 84 | 23.37 / 25.68 | 252 / 84 | 90,097 | 0.103425 |
| Joint | 84 / 84 | 10.35 / 12.41 | 168 / 84 | 29,449 | 0.042777 |
| Full AgentPlan | 84 / 84 | 15.72 / 27.37 | 168 / 84 | 29,449 | 0.042777 |

All ordinary attempts completed. Each arm returned 3,332 mock output units and reported zero cached provider tokens. Generating nine alternatives took 5.38 ms and evaluating 108 pairs took 5.05 s. The paired median Full-minus-static latency was +6.53 ms with a 95% case-bootstrap interval of [6.04, 7.02] ms. These bounds describe this synthetic run. On shifted inputs, the native controls completed correctly on 84/84 attempts and the executor arms completed correctly on 70/84. All completed answers were correct. The other attempts hit the input ceiling before model dispatch, after tool work. The lower model usage on those inputs represents refused work.

| Scenario | Targeted / full model calls per trial | Targeted / full median validation ms |
| --- | ---: | ---: |
| Versioned model change | 48 / 60 | 1,126 / 1,399 |
| Versioned tool schema change | 24 / 36 | 529 / 765 |
| Versioned context change | 12 / 36 | 236 / 759 |
| Versioned execution requirement change | 12 / 36 | 274 / 796 |
| Unannounced workload shift | 0 / 96 | no targeted trial / 2,167 |

The versioned-change runs agreed on affected qualification outcomes and kept the unaffected deployments eligible. The unannounced shift produced no invalidation job, so zero targeted calls indicate missing coverage. In the separate serial-agent demo, targeting ran 60 agent executions versus 120 for the full portfolio, and the replacement was approved.

[Post-review benchmark summary](docs/release-evidence/principal-review-benchmark.json) · [Archived protocol and data links](docs/evaluation.md)

## Evidence-supported differentiation

The study supports **version-aware qualification and targeted revalidation** as the useful behavior beyond static scheduling. Under a versioned change, it exercised fewer validation calls while retaining approval and invalidation evidence per revision. The same study found **no execution-efficiency advantage over the hand-optimized workflow**. Both reached the same sampled correctness and estimated cost on ordinary inputs, and the manual workflow was faster. Harness, context and inference changes are proposed and evaluated together, but a hand-built workflow achieved the same optimization. No experiment compared against another lifecycle platform, so the results do not establish superiority over conventional governance or tracing products.

## Reproduction and release checks

```sh
uv run --locked --all-extras python -m pytest
uv run --locked --extra test --extra langgraph python -m examples.adoption.academy_demo
uv run --locked --extra test python -m examples.benchmark --repeats 5
uv run --locked python -m experiments.run --out /workspace/agentplan/experiments/review-run
uv build --no-sources
uv run --locked --extra test twine check --strict dist/*
```

All 71 tests passed locally on Python 3.11, 3.12 and 3.13. Ruff lint and formatting checks and mypy passed. The wheel and source distribution passed strict metadata checks. A clean environment installed the reviewed wheel and exposed the CLI and Python API.

**Remaining release decision.** Keep v0.1.0 unpublished until a maintainer resolves the distribution identity. Record an actual hosted CI result and keep the live-provider qualification gap visible in any public release statement.
