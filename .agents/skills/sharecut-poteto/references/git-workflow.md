# Git policy

Read the active checkout's `AGENTS.md` and `docs/contributing.md`. Keep engineering,
security, UI, product, and CSS approval rules in force throughout native Poteto work.
Do not commit or push directly to `main` unless the user explicitly overrides.

## One implementation PR per lane

A lane is a worker conversation and its disposable worktree. Give each primary
implementation PR a fresh cloud lane, including each PR in an epic and each
separately scoped prerequisite. Never reuse the conversation for a different
issue or PR. This keeps old decisions out of new work. Token savings vary with
caching, compaction, and setup costs.

In Autopilot Full, the coordinator can keep the queue across PRs. Send each
worker only the issue or brief, current constraints and dependencies, links to
the relevant guidance and evidence, and the pinned setup. Start the worktree
from the freshly fetched base as described below. Keep worker transcripts out
of the queue and new conversations.

Keep the same worker through implementation, review, required fixes, rebases,
qualification, and authorized merge or safe handoff. Native review agents stay
independent. Return control to the coordinator after this PR or handoff.
Only the coordinator dispatches the next item to a fresh lane.

### Pause and resume

If context or resources prevent safe progress, stop writes and preserve the
source and artifacts. Record the branch, PR, head and base SHAs, checks and
failures, holds, claim state, and next action in a short handoff. Follow
[release on every exit](issue-claims.md#release-on-every-exit) and record the
outcome. An open linked PR still counts as taken.

Even for a stuck worker, confirm the old worker and its agents have stopped
writing before starting a fresh successor. Resume the same work only with
authorization. For issue-backed work, repeat the
[taken check and claim race](issue-claims.md#check-whether-an-issue-is-taken)
before any changes or gates. Never retire a paused or unmerged lane because
its context is old.

### Retire a completed lane

Archive the lane only after all of these steps pass.

1. Verify the merged state and target branch on the forge. Record the PR link,
   final head SHA, base SHA, merge SHA, and test, CI, and review evidence.
2. [Close fixed issues](issue-claims.md#close-issues) and release owned claims
   and stage labels. Keep the lane open while any owner check remains.
3. Preserve source, artifacts, and failure evidence outside disposable storage.
   Clean up only this run's scratch and disposable worktree. Report any cleanup
   failure to the coordinator and keep the lane open until resolved.

## Prepare and deliver a change

1. Fetch the fresh base branch from `origin` (the base branch in `config/branches.json`, `develop`). Create an isolated implementation worktree from that
   tip. Do not switch or reset another owner's checkout. Use
   `type/short-kebab-description` with `feat`, `fix`, `docs`, `chore`, `refactor`, or `test`.
2. Run `make worktree-setup` there. It provisions hooks, the Python environment
   with CI extras, and `gui/web` dependencies. `make hooks` installs `.githooks`.
   Format staged files through lint-staged. Keep pre-commit hooks check-only.
3. Implement code, relevant tests, and docs together. CI on a PR runs only related
   tests, a smoke set and, when `src/` changes, the fast src tree scans and the route
   inventory, store catalog and process cache tests; the nightly promotion runs the rest,
   so test locally before opening it:
   - Always: `make test-related` after committing, plus focused checks for web changes.
   - Risky changes (shared UI, phone layout, recording, project files): `make ci-full`,
     the whole Python and browser suites on your own machine. CI alone covers Windows,
     the desktop app, Python 3.11, the project compatibility check and the secret scan.
   - Before merging a PR that touches `pyproject.toml`, `uv.lock` or a `conftest.py`,
     dependency bumps included: whoever merges first runs `make test` (the full Python
     suite) on their own machine. No PR check runs it.
   - Do not start GitHub Actions test runs for extra coverage. The runners are shared.
4. When the user authorizes commits or PR delivery, make focused Conventional
   Commits. Run `make docs-sync`. Read each changed doc beside the code it describes.
   Post issue-specific screenshots and receipts on the PR, never in `docs/issue-<n>/`.
5. Push the branch and open a draft PR. Draft PRs do not run CI, so batch fixes into one
   head you believe is final, then mark the PR ready so CI runs once on that head. Independent PRs target the base branch in `config/branches.json` (`develop`).
   A native base-branch stack targets its parent until the parent lands.
   Report the issue selection and draft PR URL to the parent or operator immediately.
   A delegated owner waits for the parent's acknowledgment before any merge.

Put `Fixes #N`, `Closes #N`, or `Resolves #N` on its own line for an issue the PR
finishes. Use `Related #N` for work it touches without completing.
Use `Part of #N` for a non-final part of a series. A bare issue mention does not close it.
These keywords act only on `main`. After the merge to `develop`, close the issue
yourself per [Close issues](issue-claims.md#close-issues).

## Verify an authorized merge

Merge only under the user's current grant. Opening a PR, invoking the companion,
or passing a helper does not grant merge authority.

CI runs before the independent review lanes. Get the required checks green on the head
first, then launch the lanes on that same head, so a CI failure never discards a finished
review. Run the full set of lanes for the first review and after any failed, incomplete,
or unresolved review round. Do not retroactively reduce a review already underway.

For a previously fully passing, ordinary low-risk, non-security PR, follow the native
Poteto Shipping and Autopilot Full incremental review guidance. Compare the actual git
diff against the fully reviewed head; an independent reviewer, not just the author,
must confirm that the change qualifies and record the evidence.

- Clean rebase with an unchanged patch: after fresh required CI, confirm the stable
  `git patch-id` matches the fully reviewed patch and check the actual current
  integration. An independent verifier at the new head may retain the prior native
  Shipping verdict only when its evidence still describes the integrated code and
  artifact, including applicable live user behavior and owner approvals. Rerun any
  affected verification.
- Docs/tests-only or small ordinary low-risk UI/code delta: after fresh required CI,
  run a focused independent gates lane and audit at the new head, including the
  changed behavior on the real user entry point if affected. Obtain a native
  independent Shipping verdict covering the new head; an old verdict alone does not
  cover a changed patch.

In either case, retain earlier lane evidence only for behavior it still covers at
the new head and in the current integration. Prove that the relevant build output
is unchanged apart from documented, reproducible build noise as native Shipping
requires. Rerun the live verification when there is no comparable build output.

Require full review whenever the evidence is uncertain, behavior is unclear or
materially changed, or the PR touches security-sensitive code, safety, data integrity,
CI, permissions, review tooling, review policy, or their enforcement. All security and
safety reviews remain required. Incremental review does not waive exact-head CI,
integration checks, applicable live user verification, owner approvals, the native
Shipping verdict, or any merge predicate.

Require successful `pytest`, `frontend`, `frontend-e2e`, and `gitleaks-history`
checks for the exact final PR head. The Python-floor job is advisory.
After a rebase or any head change, refresh review evidence and required CI.
Resolve review threads and valid findings. Respect `needs-user-input`,
`owner-check` on a PR, `do-not-merge`, and `pipeline:stalled` holds. Keep
`owner-check` out of `HOLD_LABELS` in `scripts/poteto_issue_gate.py` so
follow-up code PRs on an `owner-check` issue are not deadlocked.

Require the native independent per-PR Shipping verdict.
Complete owner audio listening for audio or cut changes, applicable live UI checks,
and product approval before merge. Automated checks cannot stand in for an owner gate.

For an issue-backed PR, run this additional manual, read-only repository predicate
immediately before an authorized merge from the provisioned worktree:

```bash
.venv/bin/python scripts/poteto_issue_gate.py --repo calebn/sharecut-studio \
  --pr <N> --issue <issue-N> --claim-token <token> --wont-do <count>
```

The helper fails closed on required checks, a moved head, a base other than the base branch in `config/branches.json`,
an ambiguous issue link, a missing or lost live claim, missing issue merging or PR review/merging stage,
holds, unresolved review threads, won't-do items, or an unmergeable PR.
Its JSON result is an additional predicate, not the native independent verdict.

The helper runs anywhere `gh` works, including Claude Code cloud sessions, where it
reads review threads from the CCR REST route when GraphQL is unavailable. No PR
requires a Mac run. Run Mac checks only for what only the owner's Mac can check
(signed macOS or iOS builds, TestFlight, the owner's real local projects).

The issue and live claim must be at merging. Keep exactly one PR stage,
`pipeline:review`, while qualifying. Publish `pipeline:merging` only after the
standalone predicate and all other handoff gates pass. Run the predicate again
immediately before an authorized merge.

Collection uses GitHub REST for the pull request, workflow runs, attempt jobs,
check runs, issue, and issue comments. For each required workflow, it selects
the latest eligible PR run for the exact head and checks its current attempt.
Missing, ambiguous, changed, or incomplete evidence blocks qualification.
Review threads prefer GraphQL `reviewThreads` when GraphQL returns HTTP
200. When GraphQL is unavailable, threads come from
`GET .../pulls/{n}/ccr/review_threads`. Only when GraphQL returns 403
(`Resource not accessible by integration`) do threads fall back to
`GET .../pulls/{n}/comments` grouped by walking `in_reply_to_id` to a thread root.
That REST comments path is fail-closed: each group counts as unresolved because
REST exposes no `isResolved`.

Run the helper as its own tool action. Capture the process exit status and
retain the JSON receipt. Before a separate merge action, require all of these:

- The helper exits with status `0`.
- `mergeable` is `true`.
- `head_sha` is non-null and equals the expected verified PR head.
- `blockers` is an empty list.

A command error, malformed or missing JSON, an API failure such as HTTP 503,
or a null head stops the merge invocation. Do not put the helper and merge
on separate unchecked lines in one shell action. For a delegated owner, send
the receipt and exit status to the root. Wait for the root to inspect them
and issue the final merge instruction before invoking the separate merge action.
A previous passing receipt cannot replace this immediate predicate.

When qualifying this procedure, retain a PR-only failure-path demonstration.
Use a harmless command as the merge stand-in. Show that both an exit-1 helper
and an HTTP-503/null-head result invoke no stand-in, and that the all-passing
control invokes it. Retain the commands, JSON, exit statuses, and stand-in count.
Do not invoke a real merge to test a failure path.
Do not invent an issue for a contributor PR to run it.

Before merge, mark the draft ready through the built-in PR tool when available,
or through the resolved forge otherwise. Recheck the exact head, required checks,
review state, and owner gates after that transition.

Merge by rebase, overriding native squash defaults. Match the verified head:

```bash
gh pr merge <N> --rebase --match-head-commit <sha>
```

Clean up only worktrees this run created. Release owned claims on every exit,
including completion, hold, abandon, and failure.

Clean up only scratch this run created, before every handoff, pause, and exit:
temp directories, lab clones, copied audio, and `/tmp/sharecut-e2e-*` left by a
browser run. Run browser e2e only through `npm run test:e2e` (or `:compat`),
which removes its workspaces even on failure and, on its next start, finishes
the cleanup of any earlier run of yours that was killed. Never kill a run with
SIGKILL when SIGTERM works. Never sweep a shared temp pattern: other lanes'
runs may be using it.
