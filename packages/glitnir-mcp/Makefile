.PHONY: install test check vectors

install:
	uv pip install -e ".[dev]"

test:
	uv run pytest -v

check:
	uv run ruff check src tests scripts
	uv run ruff format --check src tests scripts
	uv run mypy src
	uv run pytest -q -n auto --cov=glitnir_mcp --cov-report=term-missing --cov-fail-under=85
	uv run bandit -r src/ -c pyproject.toml -q

# After the text of an SRD entry changed: encodes it again for the search by meaning.
vectors:
	uv run python scripts/build_vectors.py
