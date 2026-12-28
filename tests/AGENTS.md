# Python test rules

- Add or update tests in the same change as the feature or fix.
- Prefer unit tests on domain and services; follow existing patterns (`test_services.py`, `test_project_io.py`, `test_mcp_tools.py`).
- Run focused tests: `uv run pytest -q --no-cov tests/<file>.py` or `make test-fast`. Use `make test` or `make ci` only for extensive changes or to
  diagnose a failure that needs the full suite. Coverage must stay at the `pyproject.toml` floor (95%) on full runs.
- Undoable mutations are tested as in `test_history.py`.
- Never write into the committed fixtures; copy them ([testing § Fixture hygiene](../docs/testing.md#fixture-hygiene)).
