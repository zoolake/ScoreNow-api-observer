.PHONY: check lint format-check typecheck test

check: lint format-check typecheck test

lint:
	uv run --locked ruff check .

format-check:
	uv run --locked ruff format --check src tests

typecheck:
	uv run --locked pyright

test:
	uv run --locked pytest
