# Changelog

## 0.1.0

- Uses the distribution name `agentplan-aepm` and retains the `agentplan` import and command.
- Adds opt-in workload eligibility, monitored distribution shifts and evidence checks for affected revisions.
- Includes an opt-in Gemini benchmark with a dry run and a token cost estimate before dispatch.

- Introduces versioned DAG plans, declarative tasks, OTLP/OpenInference discovery and paired candidate validation for agent workflows.
- Adds DuckDB approval, runtime guards, explicit preflight fallback and dependency-aware revalidation.
- Includes a standalone declarative expense example and an independently sourced LangGraph adoption example with reproducible offline backends.
- Verifies approved context content, checks immutable plan fingerprints and takes a consistent admission snapshot before execution.
- Rejects ambiguous, incomplete or unsupported replay evidence. Keeps an inspection path for generic trace exports.
- Provides mock and optional Gemini inference providers, typed Python exports, CLI commands, and reproducible comparative and resilience experiments.

See the [0.1.0 release notes](docs/releases/0.1.0.md) for compatibility and limitations.
