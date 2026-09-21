# `make check` runs exactly what CI runs (.github/workflows/ci.yml); a test keeps the two equal.
.PHONY: check
check:
	uv run ruff check .
	uv run ruff format --check .
	uv run pyright
	uv run lint-imports
	uv run pytest --cov --cov-report=term-missing
