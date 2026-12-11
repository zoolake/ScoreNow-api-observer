.PHONY: check lint format-check typecheck import-check test

check: lint format-check typecheck import-check test

lint:
	uv run --locked ruff check .

format-check:
	uv run --locked ruff format --check src tests

typecheck:
	uv run --locked pyright

import-check:
	uv run --locked lint-imports --no-cache

test:
	uv run --locked pytest
