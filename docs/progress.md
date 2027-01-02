# Progress framework

Cross-adapter contract for user-facing progress on long-running work. CLI flags and JSON event shape for stderr live in [cli-progress.md](cli-progress.md) (adapter detail). This file is the **source of truth**.

## Goals

Users should be able to answer:

1. Is it still working? (indeterminate motion + heartbeat)
2. What is it doing right now? (phase / headline)
3. How far — only when the total is real (honest units; never a fake %)
4. How long have I been waiting? (elapsed companion)
5. Wait, leave, cancel, or act?

**Determinate:** set `total` → bar + units. **Indeterminate:** omit `total` → spinner/pulse + phase + elapsed + heartbeat. Elapsed alone never satisfies compliance.

Narration must map to real work (no LLM filler). Brand: calm status chrome ([ux/pages/brand.md](../ux/pages/brand.md)).

Export on the Deliver stage renders its progress as a `StatusRow` built in
`gui/web/src/stage/hosts/deliverExport.ts` from the job's headline, honest bar,
unit count, elapsed time, and stale status. The Episode file section owns its
starting and cancel copy, errors, and outcomes.

The host DAW export reports media preparation, ZIP packing and publication through the Studio job reporter. Each ZIP member advances the count. Packing checks cancellation between chunks. A cancellation during media preparation takes effect before packing. If Cancel arrives after publication, Deliver reports completion and keeps the ZIP available. Deliver shows elapsed time and the job’s Cancel action, and Activity owns completion feedback when the host leaves the stage.

An auto-frame of all shots (`video_frame`) counts the shots that are done and names the camera it
looks at. It checks for a cancel before every shot and saves only at the end.

A video render counts its 60 s pieces plus the final mux. The mix it makes first reports
its own steps before that count starts. An export of all approved clips counts the clips
that are done and names the one it makes ("Clip 3 of 9: Tea time"). The panel shows the row with elapsed time and
Cancel, also for a render that an earlier visit started.

## Loading placeholders

The shared `Skeleton` keeps its "Still loading…" status after the slow-load
threshold. It offers Retry only when the caller supplies a retry handler.
A retry press invokes that handler and holds "Trying…" for the retry interval,
blocking duplicate presses until Retry returns. The hold confirms the press;
it does not claim that loading succeeded.

## Reviewed edit batches

A group's **Cut all N** in the Review Queue shows `Cutting N…` in place of the
group as soon as the command starts, and the group's buttons are disabled. The
row stays after the group has left the list, because the decision is optimistic.
Elapsed time appears after two seconds and stays outside the static live
headline. There is no percentage or phase estimate, because the host reports no
count for one `ApproveEdits` request.

A server acknowledgment clears the working row and leaves the result toast and
Undo. A refusal clears it, puts the group back and leaves the error. A locally
queued result clears it and leaves the existing `Still sending` notice, because
delivery is still unknown. The existing document queue owns persistence and
replay. This row does not turn queued delivery into a server success or add
another job or save queue.

## Editor pipeline geometry

The Prepare stage shows a running pipeline as rows in its Getting ready list
and a transcription bar on each Source card. `prepare-progress.spec.ts` checks
that the bar stays in view without horizontal overflow at a short desktop and a phone
size, in both motion modes. The Pipeline panel bar and the profile scenes that
measured it were removed; their reports stay in the
[retained findings](testing-e2e.md#retained-responsiveness-findings-879).

## API

Domain and pipeline steps use a contextvar reporter. Adapters inject it at choke points.

```python
from podcast_mcp.util.progress import (
    progress_task,
    current_progress,
    current_progress_task,
    resolve_progress,
    resolve_progress_task,
)

with progress_task("align_tracks", "Aligning conversation", total=n_clips) as p:
    p.set_phase("search_bleed", "Scoring bleed windows…")
    p.advance(1, message="Clip host_1")
    with p.child("refine", "Refinement pass 2 of 2"):
        ...

# Engines: update the bound wrap/step task (or open a child). Never orphan start("transcribe").
with resolve_progress_task("transcribe", "Transcribing tracks", total=n, prefer_parent=True) as p:
    p.set_phase("track", f"Track {track_id}")
    p.advance(1)
```

| Call | Role |
|------|------|
| `progress_task` | Context manager: `start` / `end`; on exception `fail` then re-raise; cooperative cancel → `cancel`; a `HandedOff` exception (an assistant's call held for the host) → `end` with its note, then re-raise |
| `set_phase` | Stable phase id + user headline (immediate emit) |
| `advance` | Honest unit progress |
| `message` / `child` | Extra headline / nested task |
| `current_progress()` / `resolve_progress(progress)` | Read bound reporter; engines should prefer `resolve_progress` over `NullProgress()` |
| `current_progress_task()` / `resolve_progress_task(...)` | Innermost handle. **`prefer_parent=True` only at a wrap/leaf entry** (choke-point wrap or pipeline step) so phases/`advance` update that task. Nested multi-phase work (audibility under render, enroll then attribute) must open a **named child** (`prefer_parent=False`, the default) or use `set_phase` only — never stack a different unit scale on the parent. Borrowed parents lock `total`; child ids `start`/`end` themselves. |

`ProgressEvent` kinds: `start` \| `update` \| `message` \| `heartbeat` \| `end` \| `fail` \| `cancel`. Optional `phase` field for stable ids.

### Package layout and reporters

`podcast_mcp.util.progress` is a package. Callers import from the package root, which re-exports the public API.

| Module | Owns |
|--------|------|
| `protocol.py` | `ProgressReporter` (the six-method protocol), `ProgressEvent`, `short_fail_headline`, the cadence constants |
| `task.py` | `ProgressTask`, `progress_task`, `resolve_progress_task`, `bind_progress`, the reporter / task / fail-detail context variables, `CancelledProgress` |
| `sinks.py` | Sink registries (`register_progress_sink`, guest sinks), `compose_progress`, and the MCP and guest wraps (`install_mcp_progress`, `install_guest_tool_progress`) |
| `reporters.py` | `ElapsedProgressMixin` and the in-process reporters: `NullProgress`, `RecordingProgress`, `MultiProgress`, `NotificationProgress` and its `McpNotificationProgress`, `JsonProgressReporter`, `CliProgressReporter` |
| `compliance.py` | The runtime record behind `make generated-check`: wrapped operation ids and per-task richness |

`util/` imports no adapter. The CLI command wrap (`cli_progress_task`, `install_cli_progress`) lives in [`cli/progress.py`](../src/podcast_mcp/cli/progress.py), next to the reporter it binds.

**Every class that implements the protocol derives from `ElapsedProgressMixin`.** The mixin supplies no-op bodies for `start` / `update` / `message` / `end` / `fail` / `cancel`, the open-task bookkeeping, and the single per-sink heartbeat (its thread starts with the first registered task, so `NullProgress` costs no thread). A reporter overrides only the events it acts on. Studio's `JobProgressReporter`, `SsePublishReporter` and `AgentJobFanInReporter`, and the guest `GuestWsProgressReporter` and `GuestMcpProgressContext`, follow the same rule. `tests/test_progress_compliance.py` finds protocol implementers by AST and fails any without the mixin among its ancestors.

### Update cadence

`advance` / `advance_to` coalesce to **at most 4 updates/s per task**
(`PROGRESS_UPDATE_MIN_INTERVAL_SEC = 0.25`), with the latest value and the latest non-`None`
message winning over anything skipped in between (a `None` message never clears a pending
one: the CLI / JSON / job / guest WS sinks keep the current headline on a `None` message —
for guest WS the share-mode reducer `guestProgressToJob` keeps the running task's
last message and shows the label only on a `start`, a new `task_id`, or after a terminal —
while the MCP sinks — `McpNotificationProgress` and the remote MCP bridge — fall back to the
task label, because every MCP notification carries a full message). The first update, a `total`
change, and reaching `total` always emit immediately. A pending coalesced update is
flushed before `set_phase` / `message` / `child` / the terminal `end` / `fail`
/ `cancel`, so those always see the final count. Coalescing therefore relies on the task being
closed: use `progress_task(...)` / `prog.child(...)` as a context manager (or call `end` /
`fail` / `cancel`), or the last throttled value is never sent. `advance*` may be called from
several threads; counts and sends for one task are serialized. Direct `reporter.update(...)`
calls (for example the pipeline runner's `Completed {step}` line, which drives
the GUI step parser) are **not** throttled — only the `ProgressTask.advance*`
path is. Domain loops may still gate by count (`if done % 50 == 0: ...`) to
save the cost of computing progress, but must not rely on that gate alone for
rate limiting; the per-task time coalesce is what caps the emitted events. Guest WS progress
passes through two ≤4/s layers in a row (this per-task coalesce, then `GuestWsProgressReporter`'s
own, which shares the same interval constant); the guest sink publishes its pending value before
a terminal, so the final count always reaches the guest.

One-slot MCP sinks (`McpNotificationProgress` and remote `GuestMcpProgressContext`)
keep a nested `fail` as the last notification: a later parent `end` does not snap
the stored child total to N/N `done`. Studio `JobProgressReporter.fail` writes
`job.error`, `job.message`, and the running step-error only when `task_id` is that
job's owned unit (`pipeline` for a pipeline job; an agent job owns its wrap
`tool_id`). A named child such as `word-probe` still emits `fail` without leaving
a step-error or a status-ok activity whose headline is the child failure after
Propose returns. Guest WS (`GuestWsProgressReporter`) does not close on that nested
`fail`, so the guest still receives the wrap’s terminal progress event.

## Choke points (cannot skip)

Wrap **before** registrars run — do not copy per-tool opt-in decorators.

| Surface | Install |
|---------|---------|
| Host MCP | `install_mcp_progress(mcp)` before `register_all` ([mcp/server.py](../src/podcast_mcp/mcp/server.py)) — wraps `add_tool` + `call_tool` (the `call_tool` wrap goes through the shared `util/mcp_call_tool.py::wrap_call_tool`, also used by `install_tool_errors` and host MCP project injection) (MCP notifications when Context exists) |
| CLI | `install_cli_progress(app)` after `apply_cli_extensions` ([cli/main.py](../src/podcast_mcp/cli/main.py)); its command wrapper and default playback share `cli_progress_task` ([cli/progress.py](../src/podcast_mcp/cli/progress.py)) |
| Pipeline | Runner opens parent `progress_task("pipeline")` + per-step children ([pipeline/runner.py](../src/podcast_mcp/pipeline/runner.py)) |
| GUI jobs | `JobProgressReporter` + `bind_progress` ([services/jobs/reporter.py](../src/podcast_mcp/services/jobs/reporter.py)) |
| Host MCP request cancel | `install_request_cancel(mcp)` ([mcp/request_cancel.py](../src/podcast_mcp/mcp/request_cancel.py)) — wraps `call_tool`; a cancelled request turns `current_cancel_check()` true for the tool, which export, bounce, render preview and pipeline run pass on, and which `render_lock` waits on the tool's thread fall back to ([nl-editing.md](nl-editing.md#cancelling-a-long-tool)) |
| Guest remote MCP | `call_tool` dispatch wrap ([services/remote_mcp/tools.py](../src/podcast_mcp/services/remote_mcp/tools.py)) |

Extensions must register on the **host** `mcp` / Typer `app` instance. Private `MCPServer()` bypasses the wrap.

Skills do **not** get a second progress protocol — relay tool headlines; do not invent status.

## Terminal states

| State | Event | Adapter behavior |
|-------|-------|------------------|
| running | start / phase / update / heartbeat | live headline |
| ok | end | summary + next action when known |
| error | fail | first non-traceback line (paths stripped), else the phase name; exception re-raised. Studio feedback and stderr use that headline |
| cancelled | cancel | distinct from error |
| stale | (soft, adapter) | **Shipped:** The Deliver export row shows “last update Ns ago” when `last_progress_at` is older than 15s. That stamp lives on the live `Job` and is written only by `JobProgressReporter._emit` (domain `start` / `update` / `message` / `heartbeat`, including the mixin heartbeat: one per sink after 5 s with no events, on the innermost open task; tasks on one reporter are assumed to nest). `SsePublishReporter` is publish-only and does not stamp, so `compose_progress` SSE fan-in of domain kinds does not clear stale on the job. The SSE 1s keepalive snapshot also does not bump it. Pulse and elapsed companion stay; no fake moving bar. Same-machine Studio compares `time.time()` to `Date.now()`; a remote client clock ahead by more than 15s can show false stale. |

## Consumer fan-out

Domain emits once on the bound reporter. Adapters attach **only live sinks** via `compose_progress(...)`:

| Sink | Consumer exists when | Skip when |
|------|----------------------|-----------|
| CLI stderr | TTY or `--json-progress`, and `PODCAST_PROGRESS` on | Piped, `PODCAST_PROGRESS=0` |
| MCP | Request carries `progressToken` / Context `report_progress` | No token |
| GUI SSE | Studio `create_app` registered an in-process sink **and** a live job already has an SSE subscriber (per-subscriber queues; any number of concurrent EventSources each get the full stream) | No Studio process, no listeners, or no live job. Do **not** probe `:8765`. |
| GUI agent job | Studio `create_app` registered the job manager in this process (host `/mcp` wrap-level tasks) | No Studio process. Tools that finish in under one second without an intra-operation progress event do not create a job. Cross-process CLI adopt is ROADMAP. |
| Guest WS | Wrap is `install_guest_tool_progress` for **that** token (always attached so last-value can replay to a late guest socket) | Other tokens or host jobs. Payloads never include host paths. A failed task reads `<label> failed` for a crash and appends the exception's text only for a refusal (`util.tool_refusal.guest_failure_detail`, passed to `install_guest_tool_progress`; #1182); host sinks keep the exception text. Tools that finish before the guest progress reporter starts publishing leave no guest announcement. Coalesce ≤4/s. Slow clients keep terminals (drop non-terminal / last-value per `task_id`). |

Zero sinks → `NullProgress`. Same process with Studio job + launching TTY: both get events. Both host job SSE routes (`/api/pipeline/events`, `/api/bootstrap/events`) share `stream_job_events` (`gui/job_events.py`, over the hub in `services/jobs/events.py`): connect snapshot, live events, 1s keepalive snapshot, `done` on terminal. Studio waiters (`waitForPipelineJob`, `waitForBootstrapJob`) follow their job's stream, re-check status on `onerror`, and re-check every 15s (`JOB_STREAM_RECHECK_MS` via the shared `startJobStatusRecheck` in `gui/web/src/api/jobStream.ts`, whose `openJobStream` is the only place a job `EventSource` is opened, pinned by `jobStream.test.ts`) as a backstop for a stream that stays open but goes silent (both the `onerror` and the interval re-check act only on a terminal status, so a stale snapshot never rolls back SSE progress, and nothing reaches `onUpdate` once the wait has settled); only the pipeline waiter has a hard `timeoutMs`. The session-wide `usePipelineJob` hook likewise follows its attached job's stream with no status poll while the stream is open (1 s poll only while it is down, where 5 s without a frame also counts as down; 5 s discover poll for other jobs). In-process host MCP long work lazily creates a `kind=agent` job (`tool_id` + headline) on the same job/SSE plane as `POST /api/pipeline/run`. GUI bounce/export start `kind=bounce` / `kind=export` jobs on the pipeline-slot (return `{job_id, job}`; paths on the terminal `result`). Approving a held de-bleed starts a `kind=debleed` job on the same slot, whose snapshot names the pending item in `item_id`; guests do not see it. Studio keeps the de-bleed in its own field, so another activity does not hide it. The frame announces the selected activity job, falling back to the pipeline job. When more than one activity is running, the announcement includes the count. A `debleed` job is not announced by the job status: the approval reply's toast announces the start, the Queue card and the frame alert (other stages) show its progress, and Studio toasts its outcome. Approving a held `pipeline_run` starts a `kind=pipeline` job on the same slot, whose snapshot also names the item in `item_id`; the Pipeline panel follows it as any run. Host MCP `pipeline_run` takes the pipeline single-flight lock; other agent jobs do not. Typer CLI in another process is not adopted (ROADMAP). `GET /api/pipeline/status` `jobs` includes recent finished archives so poll waiters can resolve after a successor replaces the live slot job. Guest wraps compose MCP `notifications/progress` (when the remote JSON-RPC request carries `progressToken`, streamed as Streamable HTTP SSE `event: message` frames then the JSON-RPC result; requests without a token stay JSON) with a token-keyed guest WS sink (`plane: "progress"`) — ShareCut Studio share mode carries it on the dual-plane `daw/ws`. Host jobs never fan to guests.

## Governance

| Rule | Detail |
|------|--------|
| Wrap everyone | New MCP/CLI/pipeline/guest ops inherit the choke-point wrap |
| No self-skip | Authors cannot classify Instant to opt out |
| Exemptions | [`contracts/progress-exemptions.json`](../contracts/progress-exemptions.json) only with explicit user `approved_by` (`none` or `minimal`) |
| Richness | [`contracts/progress-richness.json`](../contracts/progress-richness.json) lists ops that emit phases/units; checker requires **exempt or rich**. `podcast doctor --bundle` wraps `progress_task("diagnostics")` (collecting → redacting → zipping) and nests under a parent MCP task when present. That id is not a JobStore `kind`; Host Help shows a local **Exporting…** busy control. `podcast doctor` without `--bundle` stays exempt. `pipeline.analyze` (CLI) and `pipeline_analyze_tool` (MCP) are rich: `services.pipeline.suggest_pipeline_tuning` reports a `health` phase, wrapping a named `analyze_health` child around `analyze_cleanup` (which advances once per dialogue track), then a `digital_silence` phase, advancing a named `analyze_silence` child once per dialogue track. `pipeline.config` (CLI `podcast pipeline config`) is a `minimal` exemption (`approved_by: "calebn"`, 2026-09-27) — instant preview computation, no I/O, no persistent store. Studio's GUI Analyze job (`kind=analyze`, `gui:analyze` in the checker) is rich too: its `JobProgressReporter` counts the `analyze_health` and `analyze_silence` units as the job's `current`/`total`, and `cancel_check` stops the scan between tracks (`CancelledProgress`); Analyze, bounce, export and the pipeline runner all check it through `util.progress.raise_if_cancel_requested(cancel_check, message)`. CLI `propose-edits`, MCP `propose_edits`, and pipeline `analyze_fillers_pauses` are rich: Tighten Propose opens a named `word-probe` child (one unit per heard acoustic span; `CancelledProgress` aborts between spans and at short-probe decode boundaries) and does not change the wrap task's total. `speaker.split` (CLI), `speaker_split_tool` (MCP) and Studio's `kind=split_speakers` job are rich too: `attribute_speakers` advances its `speaker-split` task once per embedded window, enrollment windows included (the total is the enrollment windows plus the window count plus two, set once the windows are known, so a task with a locked total reports no units) and checks `cancel_check` after each window, enrollment included; the job's `_KIND_META` counts `speaker-split` as its units. Studio's `kind=debleed` job (a held de-bleed the host approved) counts the `debleed` task's hashing, loading, DSP, room-tone and writing ticks as its units. `cancel_check` runs between ticks and inside the DSP's block loop: a message-only update (`Removing bleed, block 120 of 899`) follows each finished block, and a cancel stops the run within one block (within 0.25 s while blocks run in child processes, which are killed). The check is the job's `cancel_check`, or else the one a pipeline run or MCP request bound (`current_cancel_check`). The work before the first block and after the last is not interrupted. |
| Soft then hard | `make generated-check` (default **warn**); `PODCAST_PROGRESS_COMPLIANCE=error` later after exemption set is approved |
| Dead exemptions / rich ids | Unknown ids fail even in warn mode |

Short word probes check cancellation before and after each decode, including the optional
penalised retry. An in-flight native decode finishes before cancellation takes effect.

```bash
make generated-check
PODCAST_PROGRESS_COMPLIANCE=error make generated-check
```

## Studio progress surfaces

### Decision: Range-export progress runs in a toast with a hairline progress bar and live phase subtitle

<!-- decision
id: D-range-export-hairline-progress-toast
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- #5225 / PR #5560 (2026-12-06, Option A): keep the progress-in-toast bar (rejecting downgrade to static text) with a 2 px (`0.125rem`) hairline progress track, throttled live phase subtitle, elapsed time after 2 s, coarse `aria-live="polite"` quarter-progress milestones, and focus restoration when Cancel unmounts
enforced-by:
- gui/web/src/feedback/FeedbackToast.test.tsx::shows only its running job, speaks coarse changes and restores focus when its action is removed
- gui/web/e2e/export-range.spec.ts::a running range export shows in a toast whose Cancel stops it
- gui/web/e2e/export-range.spec.ts::terminal range export failure restores the focused Cancel to its original Export control
-->

Prepare and the workflow-specific progress views use bars for determinate work and pulses for indeterminate work. The Deliver export row shows elapsed time and the stale-update label. Edit Bounce’s running toast follows only its own active job in the current project: phase, elapsed time once it reports two seconds, and a compact determinate progress bar when total work is known. Phase and quarter-progress milestones reach the existing polite status region without replacing the toast. Deliver and Edit Bounce each announce when progress stalls or resumes for the job their workflow tracks. See [gui-integration.md](gui-integration.md) § Progress. The frame's status live region (`useJobStatusAnnouncement`, mounted by `StatusLive`) keys off status, message, kind, job ID, and the running activity count. Export and Bounce use `runAnnouncedJob` to reserve ownership before the POST, bind only the returned ID before seeding Activity, and hand a verified result or receipt failure to `finishJobResult`. The frame's `reconcileJobAnnouncements` observes the latest job announcement and consumes ready outcomes in one transaction over the single `jobFeedback` registry. Changes to result ownership or the project epoch can also trigger reconciliation without a new job snapshot. Verified copy waits until the selected job becomes terminal or the active selection moves to another job. Receipt failure speaks immediately and replaces progress for that ID. Edit's Export (Bounce) has no Status row, so its owner takes the toast surface: its running state is a toast with Cancel, the chip's lines for that job stay quiet while it is followed or its outcome waits, and a job-reported failure or a cancel that wrote nothing toasts its own copy (#5225). Its delivered-failure record suppresses later generic announcements for that job, including cancellation. A detached follower instead remains unverified and permits ordinary progress, errors and cancellation, but no generic success until project reset. Unrelated jobs remain eligible. Deferred external success retains its first copy, activity count and original start blockers. Failures are sanitized individually before joining trusted progress; only verified fragments enter the success toast. Prepare retains its known-ID `expectJobResult`, `markJobResultsSpoken` and `settleJobResult` calls. Delivered verified outcomes and Prepare acknowledgements enter `spokenJobResultIds`, bounded to the last 16 IDs. Unverified and delivered-failure records have project lifetime, independent of that bound. Project reset clears the registries and spoken history (#704). The automatic mix rebuild (`render_preview`) is not narrated by that generic path: `useMixUpdateAnnouncement` speaks one settled session per burst, "Updating the mix" only when a single rebuild has itself been running for 2 s (a quick rebuild stays silent, also later in the same burst), then "Mix ready" or "Mix update stopped" once no rebuild has run for 3.5 s and the refresh command is idle, even when another job took the status chip meanwhile. A manual Refresh mix keeps the refresh command's own lines. A failure started elsewhere (agent, MCP, another tab) is spoken at once as "Couldn't update mix." plus the plain missing-model line when one applies, never the server text; this tab's own failure is told only by the refresh command's "Refresh failed: ..." line, and a stale finished failure delivered with the first status is not replayed. Guests still hear the raw progress of their progress-plane jobs (kind `agent`) through the generic path. The Episode file section of Deliver draws the same `kind=export` snapshot while it runs (headline, `current/total` steps bar, elapsed, stale copy) and its **Cancel** posts `POST /api/pipeline/cancel`; `export_audio` checks `cancel_check` before mastering, before encoding and while ffmpeg encodes (it stops the running encode), so the terminal state is `cancelled`, distinct from a failure (#1030). The CLI (`podcast pipeline export-audio`, first Ctrl+C; its ffmpeg runs in its own session so only the cancel check stops it) and host MCP (`export_audio_tool`, `notifications/cancelled`) pass the same `cancel_check` (#1164; see [pipeline.md](pipeline.md#export-formats)). Mastering itself is not interrupted: a cancel during it takes effect once the master is ready. Deliverables are written to temps that replace `export/` only after every file is done, so a cancel or failure leaves an earlier export untouched.

When a cancelled export has a verified receipt, Deliver and the announcement
use its file count. For a canonical export, both say "Cancel came too late.
Exported N files to export/". Deliver also lists those files. For a named
receipt with two Broadcast files, both say "Cancel came too late. Exported 2
Broadcast audio files."

`compose_progress` fans to attached consumers (MCP token / CLI / in-process publish-only SSE when a live job has listeners / in-process agent jobs from host MCP / guest WS for the initiating share token). Studio draws waveforms from `.wfpk` pyramids: it polls `GET /api/waveform/status` (`waveform/statusStore.ts`, 1 → 2 → 4 s back-off while anything is generating) and shows a `.lane-waveform-status` lane hint while a pyramid builds (`waveform.build` runs on the two-worker pyramid pool, also with no progress sink). SSE fan-in for these builds stays on the ROADMAP. Remaining: MCP host notification polish, **cross-process CLI job adopt**, activity-history drawer — [ROADMAP.md](../ROADMAP.md).

Automatic clean-source detection in `clean_audio` and `compress_tracks` reports
a source-quality measurement phase and one completed unit per dialogue source.
It checks cancellation between tracks and bounded decoded diagnostic windows;
only positive, unchanged file-revision evidence is reused by the second step.
