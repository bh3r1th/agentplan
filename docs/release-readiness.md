# AgentPlan 0.1.0 release readiness

See the [independent v0.1.0 release review](../RELEASE_READINESS.md) for the current release verdict.

## Publication blocker

The configured distribution name `agentplan` is already used by a separate PyPI project. The public index returned version 0.9.0 and listed `fraction12/agentplan` as its source repository. A maintainer must choose and verify an available distribution name, or establish legitimate publishing access to the existing name. The Python import and CLI can retain their current names if the project chooses a different distribution name. [Existing PyPI project](https://pypi.org/project/agentplan/)

The current build is for local verification. Install by file path. A bare index install of `agentplan` reaches the other project.

## Adoption evidence

| Scenario | What was exercised | Observed effect |
| --- | --- | --- |
| Existing LangGraph agent | The pinned LangChain Academy research graph with injected offline backends. Captured three real LangGraph executions, reconciled their operation spans with a reviewed contract, evaluated candidates and switched the host to the approved node. | Two local retrieval calls became one. Mean mock input units fell from 526.3 to 361.3. The compact mock answered the held-out pressure question correctly. |
| New agent | Compiled the declarative expense task, evaluated three-layer alternatives and approved a revision without a legacy harness. | Four operations became three, independent lookups overlapped and mean mock input units fell from 1,074.5 to 352.5. The approved plan gave the expected decision for a held-out $299 expense. |

Both examples evaluated model substitutions with strict correctness gates. The recorded token units are mock byte-based proxies. The upstream adoption exercised the real LangGraph library and offline backends. It did not exercise the upstream Tavily, Wikipedia or OpenAI clients.

## Hardening review

| Finding | Verification |
| --- | --- |
| Trace evidence could omit span timing or contain an extra operation outside the contract. | Replay now checks IDs, parents, timestamps, operation identities and edge evidence. Tests refuse duplicate IDs, missing span parents, missing timestamps, ambiguous attributes, unbound operations and unsupported operations. Generic inspection reports missing evidence. |
| Version strings alone admitted changed context bytes. | Evaluations bind context hashes. Enforcing an approved plan rejects a document that differs from its evaluated bytes, even when the supplied version is unchanged. The same guard applies to the fallback. |
| Registry admission could observe a mutable runtime or interleave several statements. | Admission uses one captured runtime and one database snapshot. Tests cover concurrent invalidation, plan fingerprint mismatches and legacy context evidence. Dispatch occurs after the transaction, so an admitted run can finish. |
| Cache reuse needed concurrent verification. | Tests verify a single backend request for equivalent concurrent calls within a run, no sharing across runs, and refusal when the approval's context is stale. |
| Optimizer summaries listed attempted transformations. | Alternatives now report applied changes and skip duplicate generated artifacts. Mandatory ordering endpoints remain protected. |

## Build and test verification

- Built the 0.1.0 wheel and source distribution with `uv build --no-sources`. Both passed `twine check --strict`. The wheel includes the package, typing marker, license and CLI entry point. Examples, tests and the archived study are available in the source distribution.
- Installed the wheel and its optional dependencies into a clean Python 3.12 environment outside the checkout. Verified the import came from the installed wheel, checked dependency consistency, ran the CLI help and all 58 tests, and ran both quickstarts from the unpacked source tree against the installed package.
- Built from the source distribution in a second clean environment with only core dependencies. Dependency checks and the CLI passed. The declarative example produced the same output as the installed wheel.
- Ruff lint and format checks and mypy passed. The suite passed on Python 3.11, 3.12 and 3.13. GitHub Actions is configured for the same matrix and a clean wheel smoke test. These verification results are from local runs.

## Clean benchmark reproduction

The five-repeat offline demo reproduced the optimization and revalidation workflow, including **60 targeted versus 120 full agent executions** and an approved replacement after the policy changed. The comparative experiment reran **1,848 executions** and **30 revalidation trials** against the installed wheel. The held-out inputs, selected revision and every non-timing comparative and revalidation metric matched the archived study. That includes the ordinary correctness and cost tie with static execution, the shifted input-budget refusals and the reduction in model calls from versioned targeting.

Timing was measured again after the admission changes. On ordinary inputs, Full AgentPlan measured 14.56 ms P50 and 20.42 ms P95, compared with 9.00 ms P50 and 10.54 ms P95 for the static workflow. The median paired difference was +5.39 ms. These are local wall times with synthetic component delays. The earlier comparative report retains its original measurements.

[Clean benchmark summary](release-evidence/clean-benchmark-summary.json) · [Adoption results](release-evidence/adoption-results.json) · [Captured Academy spans](release-evidence/academy-traces.json)

## Remaining boundaries

Live-provider behavior is unverified. Gemini coverage uses a mocked SDK, and the adoption examples run without external credentials. Hosting a tool safely still requires appropriate sandboxing, permissions and timeouts. Tool and model versions are contracts supplied by the host. Unannounced workload drift still needs its own evaluation signal. The package's first release supports bounded DAGs and a single approved preflight fallback.

[Integration guide](integration.md) · [Public API and CLI](api.md) · [Archived comparative study](evaluation.md) · [Release notes](releases/0.1.0.md)

## Release decision

The scoped offline v0.1.0 candidate passed the local release checks. Public publication is blocked by the PyPI name collision and requires a maintainer decision and authorization. Hosted CI and live-provider qualification also remain unobserved. No PyPI upload, GitHub tag or public release was created.
