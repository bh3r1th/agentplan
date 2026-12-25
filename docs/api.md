# Public API and CLI

## Python

The package root provides the stable v0.1 entry points. The schema types remain importable from `agentplan.ir`, the provider interface and implementations from `agentplan.providers`, and the optional graph adapter from `agentplan.adapters.langgraph`.

| API | Responsibility |
| --- | --- |
| `Task`, `compile_task`, `Plan`, `PlanRef` | Load a declarative task, compile a finite graph and identify a revision |
| `Discovery`, `discover` | Inspect a trace and optionally reconcile it against a reviewed plan |
| `ModelAlternative`, `generate_candidates` | Generate hypotheses using the allowlisted tool, context and inference contract |
| `Case`, `Gates`, `validate`, `Report`, `select_best` | Run paired evaluations, enforce policy and quality gates, and rank the passing reports |
| `Runtime`, `Registry`, `RunResult` | Bind dependencies, store approvals and execute admitted plans |
| `Change`, `detect_changes`, `refresh` | Diff version manifests and prepare a new revision for revalidation |
| `PreflightError`, `ExecutionError` | Distinguish refusal before dispatch from failure after admission |

Use `Registry.enforce()` in application code. An explicit fallback must have passing evidence on the primary plan's fixture suite, scorer and paired samples under the primary gates. `execute_candidate()` intentionally runs a candidate without registry approval for trusted evaluation. Tools receive JSON arguments and a tuple of declared context strings. Implement `Provider.count_input()` and `Provider.generate()` to integrate another inference backend. The optional Gemini adapter supplies provider usage with price estimates. Use an isolated environment when evaluating candidates that can cause tool effects.

Version identifiers are meaningful within your deployment. Bump a tool, model, prompt or context version when it changes and publish the current manifest to the registry. Approval binds an exact plan fingerprint, dependency versions and digests of evaluated context bytes. Earlier development reports without context digests remain readable. Create and qualify a fresh revision to execute an older plan that used context. For a pending invalidation, validation must begin after the event. Evidence collected before a dependency change stays stale even when the original version is restored.

## CLI

Commands emit JSON on successful execution. Validation also emits a JSON report on gate failure. Exit status 1 indicates a runtime, artifact or registry error. Exit status 2 indicates failed validation or invalid command syntax. Use `agentplan COMMAND --help` for positional arguments and options.

| Command | Result |
| --- | --- |
| `discover` | Trace observations and a non-executable proposal or a reconciled replay |
| `compile` | Writes an immutable candidate revision to DuckDB |
| `explain` | Prints a plan, state, dependencies and graph |
| `optimize` | Registers candidate transformations |
| `validate` | Stores paired evidence and optionally approves with `--approve` |
| `enforce` | Runs an approved revision or its explicitly configured approved fallback |
| `invalidate` | Publishes manifest changes and queues relevant revalidation jobs |
| `compare` | Prints a stored report's paired metrics and differences |

Use `NAME:VERSION` for stored plan references. Set `--registry` to the same DuckDB file across commands. Runtime factories are Python imports specified as `MODULE:FUNCTION`. Only use factories you trust to execute as your process. The [integration guide](integration.md) shows how those bindings are declared.
