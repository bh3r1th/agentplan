# Architecture

AgentPlan treats approval as a property of an exact plan revision evaluated against a baseline and a fixture suite. A plan records the graph, model settings, context choices and the versions that justified those choices. A dependency change can make an approved plan ineligible even when its graph is unchanged.

| Layer | Plan IR | Optimization | Enforcement |
| --- | --- | --- | --- |
| Harness | A DAG with explicit control edges and named data bindings | Remove explicitly relaxable ordering edges and coalesce equivalent pure calls | Schedule ready nodes, enforce the tool allowlist and cap work and concurrency |
| Context | Versioned documents, optional selections and context byte limits | Remove explicitly optional documents and duplicate selections | Resolve declared context only, with version and byte checks before dispatch |
| Inference | Provider, model, prompt, sampling and token limits | Evaluate allowlisted substitutions and opt-in run-local reuse | Count inputs, cap outputs and dispatch with the recorded configuration |

The compiler accepts declarative tasks and tool specifications. Trace discovery consumes OTLP JSON or OpenInference span JSON and records observations. Instrumented spans identify operation nodes and their direct predecessors. Replay checks edge agreement and timing against a separate declarative contract. Generic traces provide observed operations and timing. Their candidates are marked incomplete until the plan author supplies verified input bindings, purity and control dependencies.

The optimizer emits separate candidates with provenance. Validation runs paired fixtures and applies absolute quality, per-case quality regression, latency and cost gates. A tool or model failure rejects the candidate. The selection function ranks comparable passing reports by estimated cost, p95 latency, token usage and plan reference. DuckDB stores immutable plan revisions, lifecycle state and validation evidence. Approval requires complete paired samples and current dependency versions for that revision. The registry persists announced changes so an outdated runtime cannot qualify a replacement. The runtime checks current dependency versions even when invalidation has not yet been recorded.

Every dispatch checks declared node identity, predecessor completion and the concurrency limit. The v0.1 executor supports bounded, acyclic plans with a single output and an optional explicit fallback revision. Only a preflight rejection can trigger fallback, so failures after dispatch cannot replay tool effects. The runner trusts host-supplied version metadata, tool implementations, provider adapters and quality scorers. Tools receive only bound inputs and declared context. The host application is responsible for sandboxing callables, enforcing I/O timeouts and granting tools the permissions they require.

The executor is owned by AgentPlan. LangGraph can host approved AgentPlan runs as one graph node without bypassing the runtime gate. OpenTelemetry instrumentation emits dependency and topology metadata without prompts, arguments or outputs. Exporting replay specs into telemetry would expose static configuration, so use the declarative artifact or an explicitly supplied replay spec.

The registry is designed for embedded use. Keep writes in a single owning process. A current version manifest comes from the application or deployment system. Change events invalidate matching revisions and mark incomplete coverage for broad revalidation. Revalidation creates fresh evidence against a refreshed baseline and a new candidate revision. A replacement preserves the previous evaluation gates and fixture inputs while allowing expected responses to change with policy. The demo runs all fixtures of each selected deployment and compares that measured work with revalidating the full portfolio.

Candidate evaluation checks data bindings and required operations before executing either plan. An eliminated pure tool call must map to an equivalent reusable call. Candidate execution must also preserve the order in which the baseline scheduler dispatches effectful tools. Model substitution remains subject to the original prompt contract, per-operation token bounds and sample quality gates.

## Admission and storage boundaries

An approval binds the plan fingerprint, current dependency versions and the context bytes read during validation. The executor snapshots the supplied mappings before admission. Tool and model references remain versioned contracts supplied by the host. A content change without a version bump is refused when its document digest differs from approval, so changing a document requires fresh evidence. Run-local memoization starts empty for each invocation and uses exact invocation keys within the captured version and document snapshot.

The registry serializes use of each DuckDB connection. Admission reads the plan, lifecycle state and dependency ledger in one transaction, then releases the transaction before calling tools. An invalidation blocks subsequent admissions. Evidence used to requalify a revision must begin after the affected invalidation jobs were recorded. The check depends on a trusted local clock. A run that was admitted before the change can finish with its snapshot. Separate host processes must coordinate writes within DuckDB's embedded database constraints. Restrict writes to trusted callers. Fingerprints detect artifact mismatches; they do not certify data from an untrusted registry writer.

The [integration guide](integration.md) specifies the replay trace contract and the [API reference](api.md) lists the supported entry points.
