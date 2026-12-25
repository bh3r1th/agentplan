# Changelog

## 0.1.0 — experimental OSS candidate

- Keeps the `agentplan-aepm` distribution and moves the import to `agentplan_aepm` and the CLI to `agentplan-aepm`. Update development scripts and runtime factory paths. No legacy aliases are installed.
- Adds opt-in workload eligibility, monitored distribution shifts and evidence checks for affected revisions.
- Compares original, manual static and registry-managed execution in the Gemini runner. Offline tests and a dry run cover the protocol. Live quality and cost remain unmeasured.
- Introduces versioned DAG plans, declarative tasks, OTLP/OpenInference discovery and paired candidate validation for agent workflows.
- Adds DuckDB approval, runtime guards, explicit preflight fallback and dependency-aware revalidation.
- Includes a standalone declarative expense example and an independently sourced LangGraph adoption example with reproducible offline backends.
- Verifies approved context content, checks immutable plan fingerprints and takes a consistent admission snapshot before execution.
- Rejects ambiguous, incomplete or unsupported replay evidence. Keeps an inspection path for generic trace exports.
- Provides mock and optional Gemini inference providers, typed Python exports, CLI commands, and reproducible comparative and resilience experiments.

Local verification passed 78 tests on each supported interpreter and checked both distribution formats. The [release report](RELEASE_READINESS.md) tracks remaining limits.

See the [0.1.0 release notes](docs/releases/0.1.0.md) for compatibility and limitations.
