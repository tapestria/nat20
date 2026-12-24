# Aggregate developer entrypoint for the Doomring workspace.
# CI runs each package's `make check` in its own job (.github/workflows/ci.yml);
# this target mirrors the full gate locally. Run `uv sync --all-packages --extra dev`
# once first so both packages' dev tools (ruff/mypy/pytest-cov/bandit) are present.
.PHONY: check check-engine check-srd-data check-bridge check-mcp check-demo examples smoke format

check: check-srd-data check-engine check-bridge check-mcp check-demo examples

check-srd-data:
	$(MAKE) -C packages/dnd5e-srd-data check

check-engine:
	$(MAKE) -C packages/dnd5e-engine check

check-bridge:
	$(MAKE) -C packages/nat20-bridge check

check-mcp:
	$(MAKE) -C packages/glitnir-mcp check

check-demo:
	$(MAKE) -C apps/demo check

# Runnable examples double as an integration smoke over the public API.
examples:
	uv run python examples/grid_combat.py
	uv run python examples/skill_check.py
	uv run python examples/build_party_member.py

# Clean-venv install smoke: builds both wheels, installs with no path deps,
# runs grid combat through the published surface. Slow; CI runs it standalone.
smoke:
	$(MAKE) -C packages/dnd5e-engine smoke

# Auto-apply formatting across both packages.
format:
	$(MAKE) -C packages/dnd5e-engine format
	cd packages/dnd5e-srd-data && uv run ruff format src tests tools
	cd packages/nat20-bridge && uv run ruff format src tests
	cd packages/glitnir-mcp && uv run ruff format src tests scripts
