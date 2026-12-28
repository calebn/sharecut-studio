# Python toolkit rules

Full layering and history rules: [engineering standards](../../.agents/rules/engineering-standards.md), [contributing](../../docs/contributing.md).

## Layers

- Business logic lives in `edits/`, `clips/`, `pipeline/`, `engines/`. Orchestration lives in `services/`. `cli/`, `mcp/tools/` and `gui/` only parse
  arguments and format output.
- Reuse `ProjectWorkspace`, `run_mutation`, `util/review`, `project.io` and `export/transcript`. Never copy project load/save or history wiring
  into a new tool.
- GUI audio and pipeline call `PlayService` / `PipelineService`, as the CLI does; never reimplement artifact paths.
- New MCP tool: handler in `mcp/tools/`, register in `register_all`, re-export from `mcp/server.py` if tests need it. New CLI command:
  `cli/<area>.py`. New GUI route: a thin handler over a service (`gui/routes/`).
- Do not rename an MCP tool without updating `.agents/skills/` and docs.

## State

- Undoable mutations go through `ProjectWorkspace.mutate()` (see `tests/test_history.py`).
- Before adding durable storage, read [persistence](../../docs/persistence.md) and extend an existing store instead of adding a sidecar or one-off
  database. Show files, the segment library and kits change only through their stores, under their locks. `tests/test_persistent_store_catalog.py` checks the catalog.

## Platform

- Ask `host_platform.current()`, never `sys.platform`, `os.name` or `platform.*` (Ruff TID251).
  See [contributing § Host platform](../../docs/contributing.md#host-platform).
- Native iOS/Android engine and in-app BYOK agent are deferred: do not implement them now. Keep ffmpeg behind `FFmpegEngine`, and guest MCP is not
  the owner device ([cross-platform BYOK](../../docs/cross-platform-byok.md)).

## Checks

`make lint-py`, `make format-py-check`, `make typecheck` (Ruff, Bandit, Vulture, Deptry, mypy).
