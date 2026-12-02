---
name: sharecut-poteto
description: Use for Sharecut repository contributor work, issue implementation, review, PR delivery, or shipping with the installed native poteto-mode skill. Supplies repository Git and claim policy. For episode operations, use the relevant podcast skill.
---

# Sharecut Poteto companion

1. Resolve the active checkout with `git rev-parse --show-toplevel`. Read its
   `AGENTS.md` and the applicable engineering, UI, security, and product rules.
   Resolve repository paths from that checkout, including after a global skill install.
2. Read [Git policy](references/git-workflow.md) and
   [issue claims](references/issue-claims.md) from this companion.
3. Discover the installed native `poteto-mode` through the harness skill catalog.
   If the catalog exposes filesystem skills, check the active harness's user-skill
   directories. These include `~/.agents/skills/`, `~/.codex/skills/`,
   `~/.claude/skills/`, `~/.cursor/skills/`, and `~/.pi/agent/skills/`.
   Read the discovered `poteto-mode/SKILL.md` in full, including Principles and Harness.
   Read its model configuration when the native instructions require it.
   If native Poteto is absent, report the missing dependency and stop contributor
   execution. Do not substitute another workflow or vendor upstream files here.
4. State the observable outcome, acceptance criteria and proof, expected areas
   of change, and non-goals before coding. Follow the
   [scope and verification guidance](../../../docs/contributing.md#bound-the-outcome-before-coding)
   when launching a contributor run and preparing PR verification notes.
5. Route the user's request through native Poteto. Read each selected native
   playbook and routed skill from the discovered installation. Resolve native
   relative paths against that installation, including upstream-source audit paths
   that name another repository. Do not create a local copy of that repository layout.
   Native Poteto owns the procedure, delegation, review, feedback, and Shipping.
   Apply this repository's draft-PR and rebase-merge overrides.
5a. Never edit `docs/design/stages/*` to match the code. Those files are the
   design. A code/spec gap goes on the spec-deviation list, and a swarm audit lane
   files a stale-spec finding instead of fixing the spec. Only an owner-approved
   change may touch them (`Stage-Spec-Approved:` trailer).
5b. Triage every finding with
   [File follow-ups](references/issue-claims.md#file-follow-ups) before filing
   an issue. It overrides any native guidance to file non-blocking notes as
   follow-up issues.
5c. At every merge, and after every issue you file, follow
   [Close issues](references/issue-claims.md#close-issues).
6. Keep the applicable podcast, Impeccable, and product skills active.
   Select the least expensive capable verified runtime model and reasoning effort
   for each role. Follow the operator's model restrictions and assess a specific
   capability need before choosing a premium model. Record the choice and reason.
   Preserve independent native review seats. Do not choose an expensive model
   automatically for a panel. Reuse valid evidence that still covers the current head.
   Exception, Claude Code sessions only (Caleb, 2026-12-02): every design panel
   (architect, arena, interrogate) is one Haiku, one Sonnet and one Opus seat,
   never two seats on one model. Each seat is its own subagent with its own
   agent id and its own `log.sh step` row naming that seat's model. An Opus
   subagent judges (arena cross-judge, architect synthesis), logged as a
   further row whose result starts with `judge`. Before launching the Opus
   seat and the Opus judge, write one `log.sh reason` row for each. Codex
   and other harnesses lack these models and keep their own panel lines in
   `pstack-models.md`.
   Use Standard service when available. Do not use Fast service unless requested.
   Do not claim a service tier or execution model the harness does not expose.
   Native poteto still Reads `~/.cursor/rules/pstack-models.mdc`. Autopilot/cloud
   owners copy workspace `.cursor/rules/pstack-models.mdc` to that path before
   spawning Task. Do not duplicate that copy in this companion.

## Reading CI failures from a cloud session

CI publishes full diagnostics (see
[Browser result publication](../../../docs/testing-ci.md#browser-result-publication)).
GraphQL is blocked in cloud sessions, so use the REST routes. Verified through the proxy.

```sh
R=calebn/sharecut-studio
gh api "repos/$R/actions/runs?branch=<branch>&per_page=5" --jq '.workflow_runs[]|{id,name,conclusion}'
gh api repos/$R/actions/runs/<run>/jobs --jq '.jobs[]|select(.conclusion=="failure")|{id,name}'
gh api repos/$R/actions/jobs/<id>/logs > job.log          # failing test names and errors
gh api repos/$R/actions/runs/<run>/artifacts --jq '.artifacts[]|{id,name}'
gh api repos/$R/actions/artifacts/<artifact>/zip > a.zip  # playwright-reports-*, playwright-test-results-*
```

Unzip each artifact into its own new directory. Artifacts expire after seven days.

The native workflow does not grant permission to merge. Follow the user's current
grant and the repository gates before merge.
