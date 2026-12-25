# Contributing to AgentPlan

Use Python 3.11, 3.12 or 3.13 and uv. Install the locked environment from a checkout.

```sh
uv sync --locked --all-extras
uv run --no-sync ruff check src tests examples experiments
uv run --no-sync ruff format --check src tests examples experiments
uv run --no-sync mypy
uv run --no-sync python -m pytest
```

Run the [adoption examples](docs/integration.md) for changes to the public API, trace schema or runtime. Add regression coverage for changes to graph validation, approval rules and fallback. Use offline fixtures for CI. Avoid committing keys, private prompts, documents or raw production traces. For a security report, use the repository's private vulnerability reporting channel if it is enabled. Share only a short request for private contact in a public issue if it is unavailable.

For experiments, document held-out inputs, repeated trials, failure cases and measured versus estimated quantities. Keep the published comparison dataset intact when checking reproducibility in another environment.

Build and check releases locally.

```sh
uv build --no-sources
uv run --no-sync twine check --strict dist/*
```

Publication requires a maintainer's explicit approval. Keep project version, package version, changelog and release notes in agreement.
