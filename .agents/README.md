# Agent bundle (tool-agnostic)

Canonical agent configuration for **any** MCP-capable client (Cursor, Claude Code, GitHub Copilot, OpenCode, etc.).

| Path | Purpose |
|------|---------|
| [INSTRUCTIONS.md](INSTRUCTIONS.md) | How to change **this repo’s** Python code |
| [rules/engineering-standards.md](rules/engineering-standards.md) | SOLID/DRY, tests-as-you-go, docs-in-sync |
| [Git policy](skills/sharecut-poteto/references/git-workflow.md) | Feature branch → PR → the base branch in `config/branches.json` (no direct pushes to `main`) |
| [rules/gui-styling.md](rules/gui-styling.md) | Theme tokens, rem, `@container`, consent-gated CSS exceptions |
| [Issue claims](skills/sharecut-poteto/references/issue-claims.md) | Claiming GitHub issues (`in-progress`, `pipeline:*` stage labels, claim comment + 6-hour heartbeat) so agents don't collide |
| [skills/](skills/) | Episode workflows and the [native Poteto companion](skills/sharecut-poteto/SKILL.md) |
| [defaults/pipeline.yaml](defaults/pipeline.yaml) | Shared pipeline thresholds |
| [mcp.json](mcp.json) | MCP server (`podcast-mcp` on PATH) |
| [skills/impeccable/](skills/impeccable/) | Upstream UI design skill and version-pinned engine launcher, with Codex hooks in `../.codex/hooks.json` |

## MCP

1. Run `./install.sh` so `podcast-mcp` is on your PATH.
2. Open the repo in a client that loads project agents from `.agents/`. Cursor, Codex and OpenCode read it directly. Claude Code reads `.claude/skills`, a committed symlink to `skills/` here, so every client sees the same skills.
3. Reload MCP servers after install if the IDE was already running.

See [docs/setup.md](../docs/setup.md) for details.

## Model setup per harness

Model names and panel makeup differ by harness, so this shared bundle
holds none. Each harness reads its setup from the place below. The shared skills
and [Poteto companion](skills/sharecut-poteto/SKILL.md) stay model-agnostic.

| Harness | Where its model setup lives | In this repo |
|---------|-----------------------------|--------------|
| Cursor | [`.cursor/rules/pstack-models.mdc`](../.cursor/rules/pstack-models.mdc), an alwaysApply rule | Yes |
| Codex | `~/.agents/pstack-models.md`, first written by `/setup-pstack` (a rerun overwrites the whole file) | No, per machine |
| Claude Code | The same `~/.agents/pstack-models.md` | No. Only a launch guard, [`.claude/hooks/agent-model-guard.sh`](../.claude/hooks/agent-model-guard.sh), which requires an explicit model and does not read that file |

Native poteto reads `~/.cursor/rules/pstack-models.mdc` in Cursor. Cursor Autopilot and
cloud VMs have no `~/.cursor/rules/`, so copy the workspace
`.cursor/rules/pstack-models.mdc` there before spawning Task. Do not copy Cursor
model names into another harness's setup, or another harness's into the Cursor rule.

## Feature docs (for agents)

| Doc | Topic |
|-----|--------|
| [INSTRUCTIONS.md](INSTRUCTIONS.md) | **Required:** undoable `mutate` contract when changing code or skills |
| [rules/engineering-standards.md](rules/engineering-standards.md) | Layering, DRY, non-destructive mutations |
| [docs/contributing.md](../docs/contributing.md#history-non-destructive-undoable-state) | Contributor history contract |
| [docs/history.md](../docs/history.md) | Undo/redo snapshots (operators) |
| [docs/inaudible-cuts.md](../docs/inaudible-cuts.md) | Default cut boundary optimization |
| [docs/nl-editing.md](../docs/nl-editing.md) | NL edit MCP/CLI tools |

`build_edit_context` includes `doc_refs` pointing at these paths.

## Skills

The vendored Impeccable skill comes from
[pbakaus/impeccable](https://github.com/pbakaus/impeccable), under its bundled
Apache-2.0 [license](skills/impeccable/LICENSE). Its skill version lives in
`SKILL.md` metadata and its engine version in `scripts/VERSION`. Setup, updates,
and Codex hook trust: [design hooks](../docs/setup.md#impeccable-design-hooks).
Repo engineering rules govern any changes or detector suppressions it suggests.

Repo skills live under `skills/`, the single source for every client; `.claude/skills` only points here. Optional install into a global skills dir:

```bash
podcast setup --global-skills
```

Each `SKILL.md` YAML `description` is the **discovery field** for clients that load this pack (WHAT + WHEN, trigger phrases, sibling contrast). Agents that connect only `podcast-mcp` rely on MCP tool docstrings instead — write WHEN/NOT there for confusable tools. See [rules/engineering-standards.md](rules/engineering-standards.md) § Skill and MCP descriptions.

## Receipts and the merge gate for Codex and Cursor lanes

`scripts/receipts.py` gives lanes without Claude's tooling a ledger and a local pre-merge check. It sits beside `scripts/poteto_issue_gate.py`, which checks the claim and the PR, and does not replace it. Receipts are **self-attested**: the ledger is a hash chain in the clone's git common dir (`receipts/<issue>.jsonl`), so anyone with write access can forge or delete it. The check is **local and advisory**. No CI job reads it and it posts nothing.

```bash
python3 scripts/receipts.py claim ISSUE --playbook feature --agent IMPLEMENTER
python3 scripts/receipts.py step ISSUE implement --agent IMPLEMENTER --evidence commit:SHA --result done
python3 scripts/receipts.py lane ISSUE --head SHA40 --lane audit --focus security \
  --agent LANE_AGENT --result PASS --output lane-output.txt
python3 scripts/receipts.py show ISSUE
python3 scripts/receipts.py gate ISSUE --pr N --head SHA40
```

`ISSUE`, `N`, `SHA` (a commit, 7 to 40 hex) and `SHA40` (the full 40-hex PR head) are placeholders. The agent that implemented or reviewed an issue may not run a lane, so each lane needs an agent id of its own. The gate needs, for the claimed playbook, every step in `PLAYBOOKS` in the script that has no `?` (`feature`: `bound`, `how`, `architect` or `arena`, `implement`, `self-proof`, `deslop`, `no-comments`, `interrogate`), then one lane each of `gates`, `live`, `regression` and `audit` (two distinct foci) at the PR head. Run `show ISSUE` to see what is still missing.

`gate` reads the PR and its check runs with GET requests, refuses unless `--repo` (optional) equals the origin repo, the PR targets the base branch in `config/branches.json` and `required_jobs` is not empty. It prints every reason it refuses, and on a pass appends a `gate` row and prints `expectedHeadSha`. The ledger is per clone, so run the gate where the lanes were logged. Exit codes: 0 pass, 1 refusal, 2 usage or environment error.

Accepted risks:

- Receipts are self-attested. Free-text results such as `skip: not needed` count as done, as in Claude's ledger.
- Deleting the ledger resets it. Deleting a row together with its evidence blob, or a tail row with no file evidence (a `commit:` step, a gate row), is not detected.
- A crash between storing a blob and writing its row leaves an orphan that blocks the gate. Run `verify`, confirm the named blob is that crash's, and remove it by hand.
- The ledger is per clone, so the gate runs where the lanes were logged.
- `required_jobs` names must equal check-run names. Any github-actions workflow on the commit can report a run with that name.
- Steps are not bound to a head. A step logged before a later change covers the new head. Headless rows are exempt from the cross-head agent rule.
- Issues are independent. A FAIL under one issue does not block another issue gating the same PR and head. The gate does not tie `--pr` to the issue.
- Nothing reads the gate row. A lane logged after a pass is allowed. Re-running the gate sees it.
