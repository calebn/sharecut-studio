import { capabilityOf, type NeedTarget } from "../../models";
import { clampUnit } from "../../system/progress";
import type { PipelineJobSnapshot } from "../../types/pipeline";
import { plainError } from "../../utils/plainError";
import {
  ownerRow,
  ROW_ACTIVITY,
  ROW_ORDER,
  windowRow,
} from "../../utils/prepareRows";
import { timeLeftText } from "../../utils/timeLeft";
import type { StoppedRun } from "./agentRun";
import { endedAgentRun, ownFailure } from "./agentRun";
import {
  plainRowSentence,
  planRows,
  type RerunPlan,
  terminalRowResult,
  terminalWorkDetail,
} from "./preparePlan";
import {
  isLive,
  ownOperations,
  plural,
  ROW_TITLE,
  reportsInRow,
  reuseDetail,
} from "./prepareShared";
import type { ReadyRowData, ReadyRowId } from "./ReadyList";

export type ReadyInput = {
  sourceCount: number;
  fileCount: number;
  enabledSteps?: readonly string[];
  ingestBusy: boolean;
  transcribed: boolean;
  /** The job was seen with the audio on the tracks now, so it covered every source. */
  jobCoversMedia?: boolean;
  /** A run is being started (auto-run waiting on the slot, or the POST in flight). */
  starting: boolean;
  /** A run was refused because another job holds the pipeline slot. */
  waiting?: boolean;
  waitingForSetup?: boolean;
  /** Starting the run failed for a reason other than a busy slot. */
  startError?: string | null;
  job: PipelineJobSnapshot | null;
  pendingSuggestions: number;
  /** The model a run stopped for: the Transcribe row shows its Model need row. */
  model: NeedTarget | null;
  /** Word timing is missing: the Transcribe row shows its Model need row. */
  approximateTiming: NeedTarget | null;
  /** This device has no word aligner to get: the note stands alone and the row is done. */
  wordTimingUnsupported?: boolean;
  /** A re-transcribe waits on whether to keep hand fixes. */
  keepFixes: { names: readonly string[] } | null;
  /**
   * Audio was added to a project that already ran and nothing has started:
   * the rows are the plan. Left out while a run starts, waits, asks for a
   * model or has failed to start.
   */
  plan?: RerunPlan | null;
  soundScanTime?: string | null;
};

type Outcome = {
  state: "queued" | "running" | "done" | "failed";
  error?: string;
  skipped?: true;
};

export type RowProgress = { value: number; detail?: string; etaSec?: number };

export function rowProgress(
  job: PipelineJobSnapshot | null,
  row: ReadyRowId,
): RowProgress | undefined {
  const figure = job?.step_progress;
  if (!job || !figure || !isLive(job) || figure.total <= 1) return undefined;
  if (rowOutcome(job, row)?.state !== "running") return undefined;
  if (windowRow(figure.step, job.skip_steps) !== row) return undefined;
  const reporting = job.steps.find((step) => step.name === figure.step);
  if (reporting?.status !== "running") return undefined;
  return {
    value: clampUnit(figure.fraction),
    ...(figure.unit === "tracks" && figure.total > 1
      ? { detail: `${figure.current} of ${figure.total} done` }
      : {}),
    ...(figure.unit === "seconds" && figure.eta_sec != null
      ? { etaSec: figure.eta_sec }
      : {}),
  };
}

function withProgress(
  detail: string,
  progress: RowProgress | undefined,
): Pick<ReadyRowData, "detail" | "progress"> {
  if (!progress) return { detail };
  const words = [detail, progress.detail, timeLeftText(progress.etaSec)];
  return {
    detail: words.filter(Boolean).join(", "),
    progress: progress.value,
  };
}

export function rowOutcome(
  job: PipelineJobSnapshot | null,
  row: ReadyRowId,
): Outcome | null {
  if (!job) return null;
  const mine = job.steps.filter(
    (step) => windowRow(step.name, job.skip_steps) === row,
  );
  const failed = job.steps.find(
    (step) => step.status === "error" && ownerRow(step.name) === row,
  );
  if (failed) {
    return {
      state: "failed",
      error: failed.error ?? job.error ?? "This step did not finish.",
    };
  }
  if (mine.some((step) => step.status === "running")) {
    return { state: "running" };
  }
  const terminal = terminalRowResult(job, row);
  if (terminal)
    return { state: terminal.kind === "performed" ? "done" : "queued" };
  const operations = ownOperations(row);
  const reportedOwnWork = job.steps.some(
    (step) =>
      operations.some((operation) => operation.step === step.name) &&
      ["ok", "running", "error"].includes(step.status),
  );
  if (
    operations.length > 0 &&
    !reportedOwnWork &&
    operations.every((operation) => job.skip_steps?.includes(operation.step))
  ) {
    return { state: "queued", skipped: true };
  }
  const later = ROW_ORDER.slice(ROW_ORDER.indexOf(row) + 1);
  const movedOn = job.steps.some((step) =>
    later.some((id) => windowRow(step.name, job.skip_steps) === id),
  );
  if (job.status === "ok" || movedOn) return { state: "done" };
  if (job.status === "error" || job.status === "cancelled") {
    const reached = mine.length > 0;
    return reached
      ? { state: "done" }
      : {
          state: "failed",
          error:
            job.status === "cancelled"
              ? "Stopped before this step."
              : (job.error ?? "An earlier step did not finish."),
        };
  }
  return { state: mine.length > 0 ? "running" : "queued" };
}

function stepSummary(
  job: PipelineJobSnapshot | null,
  row: ReadyRowId,
): string | undefined {
  const step = job?.steps.find((s) => reportsInRow(row, s.name) && s.summary);
  return step?.summary ?? undefined;
}

function failedRow(
  id: ReadyRowId,
  error: string,
  detail?: string,
  retry = true,
): ReadyRowData {
  const plain = plainError(error);
  return {
    id,
    state: "failed",
    title: ROW_TITLE[id],
    detail: detail ?? plain,
    action: retry ? { label: "Try again", run: "try-again" } : undefined,
    details: error === plain ? undefined : error,
  };
}

/** The job's `error_code` when a run would have replaced hand fixes. */
export const OVERWRITE_REFUSED = "transcript_overwrite_refused";

function idleTranscribeDetail(
  input: ReadyInput,
  job: ReadyInput["job"],
): string {
  const status =
    job && input.jobCoversMedia ? "Not transcribed yet" : "Not started";
  const promisedSteps = ["transcribe_tracks", "clean_audio", "balance_tracks"];
  if (input.sourceCount > 1) promisedSteps.push("align_tracks");
  const enabledSteps = input.enabledSteps;
  const hasAllPromisedSteps =
    !enabledSteps || promisedSteps.every((step) => enabledSteps.includes(step));
  const what = hasAllPromisedSteps
    ? input.sourceCount === 1
      ? "Transcribes your audio, then cleans and levels it."
      : "Transcribes your audio, then lines up, cleans and levels the tracks."
    : "Runs the steps selected in Advanced.";
  return `${status}. ${what} Time depends on this computer.`;
}

export function readyRows(input: ReadyInput): ReadyRowData[] {
  if (input.sourceCount === 0) return [];
  if (input.plan) return planRows(input.plan);
  // A finished run says nothing about audio that arrived after it, unless it
  // ran on this audio and a source simply has no speech to show.
  const agentRun = endedAgentRun(input.job);
  const job =
    agentRun ||
    (input.job?.status === "ok" && !input.transcribed && !input.jobCoversMedia)
      ? null
      : input.job;
  const outcomeOf = (row: ReadyRowId) =>
    agentRun ? ownFailure(agentRun, row) : rowOutcome(job, row);
  const failed = (id: ReadyRowId, error: string, detail?: string) =>
    failedRow(id, error, detail, !agentRun);
  const live = isLive(job);
  const jobless = job === null;
  const settled = jobless && input.transcribed && !input.starting;
  const rows: ReadyRowData[] = [];
  const files = plural(input.fileCount, "file", "files");
  const addOutcome = outcomeOf("add");
  if (input.ingestBusy || addOutcome?.state === "running") {
    rows.push({
      id: "add",
      state: "running",
      title: ROW_TITLE.add,
      detail: "Adding files",
    });
  } else if (addOutcome?.state === "failed") {
    rows.push(failed("add", addOutcome.error ?? ""));
  } else {
    rows.push({
      id: "add",
      state: "done",
      title: ROW_TITLE.add,
      detail: files,
    });
  }

  const transcribe = outcomeOf("transcribe");
  const terminalTranscribe = terminalRowResult(job, "transcribe");
  const speakers = plural(input.sourceCount, "speaker", "speakers");
  if (input.waitingForSetup && !live && !input.model) {
    rows.push({
      id: "transcribe",
      state: "queued",
      title: ROW_TITLE.transcribe,
      detail: "Waiting for setup",
    });
  } else if (input.model) {
    rows.push({
      id: "transcribe",
      state: "needs-you",
      title: ROW_TITLE.transcribe,
      detail: `Waiting for ${capabilityOf(input.model.id, input.model.label).what}`,
      model: input.model,
    });
  } else if (input.keepFixes) {
    const who = input.keepFixes.names.join(", ");
    rows.push({
      id: "transcribe",
      state: "needs-you",
      title: ROW_TITLE.transcribe,
      detail: who ? `You fixed words on ${who}` : "You fixed words",
      body: {
        kind: "keep-fixes",
        text: "Transcribing again would change words you fixed by hand. Keep them, or replace them with the new transcript.",
      },
    });
  } else if (input.waiting && !live) {
    rows.push({
      id: "transcribe",
      state: "needs-you",
      title: ROW_TITLE.transcribe,
      detail:
        "Another job is running. This starts when it finishes, or press Run to try now.",
      action: { label: "Run", run: "try-again" },
    });
  } else if (input.startError && !live) {
    rows.push(failedRow("transcribe", input.startError));
  } else if (transcribe?.state === "failed") {
    rows.push(
      job?.error_code === OVERWRITE_REFUSED
        ? failed(
            "transcribe",
            transcribe.error ?? "",
            "The audio changed on a track with hand fixes.",
          )
        : failed("transcribe", transcribe.error ?? ""),
    );
  } else if (transcribe?.state === "running") {
    rows.push({
      id: "transcribe",
      state: "running",
      title: ROW_TITLE.transcribe,
      ...withProgress(
        `Listening to ${plural(input.sourceCount, "track", "tracks")}`,
        rowProgress(job, "transcribe"),
      ),
    });
  } else if (
    transcribe?.state === "done" ||
    settled ||
    ((terminalTranscribe?.kind === "omitted" || transcribe?.skipped) &&
      input.transcribed)
  ) {
    const kept = terminalTranscribe?.kind === "omitted" || transcribe?.skipped;
    const noWords =
      input.jobCoversMedia &&
      !kept &&
      !job?.skip_steps?.includes("transcribe_tracks") &&
      terminalTranscribe?.kind === "performed" &&
      terminalTranscribe.work.some(({ timing }) =>
        /^\d+ processed, \d+ reused, 0 words(?:,|$)/.test(timing.summary ?? ""),
      )
        ? "No words found in this run"
        : undefined;
    const reuse = reuseDetail(job, "transcribe");
    const approximateDetail = `${kept ? "Existing transcripts kept" : (noWords ?? "Transcribed")}. Word timing is approximate, so cuts may clip word edges.`;
    rows.push(
      input.approximateTiming
        ? {
            id: "transcribe",
            state: input.wordTimingUnsupported ? "done" : "needs-you",
            title: ROW_TITLE.transcribe,
            detail: approximateDetail,
            ...(terminalTranscribe?.kind === "omitted"
              ? { runDisposition: "omitted" as const }
              : {}),
            ...(input.wordTimingUnsupported
              ? {}
              : {
                  model: input.approximateTiming,
                  modelGetAction: "get-word-timing" as const,
                }),
          }
        : {
            id: "transcribe",
            state: "done",
            title: ROW_TITLE.transcribe,
            detail: kept
              ? "Existing transcripts kept"
              : noWords
                ? [noWords, reuse].filter(Boolean).join(" · ")
                : (reuse ?? speakers),
            ...(terminalTranscribe?.kind === "omitted"
              ? { runDisposition: "omitted" as const }
              : {}),
          },
    );
  } else if (transcribe?.skipped) {
    rows.push({
      id: "transcribe",
      state: "queued",
      title: ROW_TITLE.transcribe,
      detail: "Skipped this run",
    });
  } else if (terminalTranscribe?.kind === "omitted") {
    rows.push({
      id: "transcribe",
      state: "queued",
      title: ROW_TITLE.transcribe,
      detail: terminalTranscribe.detail,
      runDisposition: "omitted",
    });
  } else {
    rows.push({
      id: "transcribe",
      state: "queued",
      title: ROW_TITLE.transcribe,
      detail:
        input.starting || live
          ? "Starts in a moment"
          : idleTranscribeDetail(input, job),
      action:
        input.starting || live || input.ingestBusy
          ? undefined
          : { label: "Prepare audio", run: "try-again" },
    });
  }

  const fallback: Record<"align" | "clean" | "suggest", string> = {
    align: plainRowSentence("align", input.sourceCount),
    clean: plainRowSentence("clean", input.sourceCount),
    suggest:
      input.pendingSuggestions > 0
        ? plural(input.pendingSuggestions, "suggestion", "suggestions")
        : "None to decide yet",
  };
  const tail = {
    align: reuseDetail(job, "align") ?? fallback.align,
    clean: reuseDetail(job, "clean") ?? fallback.clean,
    suggest: fallback.suggest,
  };
  for (const id of ["align", "clean", "suggest"] as const) {
    const outcome = outcomeOf(id);
    const terminal = terminalRowResult(job, id);
    if (outcome?.state === "failed") {
      rows.push(failed(id, outcome.error ?? ""));
    } else if (outcome?.state === "running") {
      rows.push({
        id,
        state: "running",
        title: ROW_TITLE[id],
        ...withProgress(ROW_ACTIVITY[id], rowProgress(job, id)),
      });
    } else if (outcome?.skipped) {
      rows.push({
        id,
        state: "queued",
        title: ROW_TITLE[id],
        detail: "Skipped this run",
      });
    } else if (terminal?.kind === "omitted") {
      rows.push({
        id,
        state: "queued",
        title: ROW_TITLE[id],
        detail: terminal.detail,
        runDisposition: "omitted",
      });
    } else if (terminal?.kind === "performed") {
      rows.push({
        id,
        state: "done",
        title: ROW_TITLE[id],
        ...terminalWorkDetail(terminal, id, fallback[id]),
        ...(terminal.partial ? { runDisposition: "partial" as const } : {}),
      });
    } else if (outcome?.state === "done" || settled) {
      rows.push({
        id,
        state: "done",
        title: ROW_TITLE[id],
        detail: tail[id],
        ...(id === "suggest" ? {} : { details: stepSummary(job, id) }),
      });
    } else {
      rows.push({
        id,
        state: "queued",
        title: ROW_TITLE[id],
        ...(id === "suggest" && input.soundScanTime
          ? { detail: `Sound actions take ${input.soundScanTime}` }
          : {}),
      });
    }
  }
  return rows;
}

export function readySummary(
  rows: readonly ReadyRowData[],
  newAudio = false,
  stoppedRun?: StoppedRun,
): string {
  if (rows.length === 0) return "";
  if (newAudio) return "Getting ready: new audio waiting";
  const failed = rows.find((row) => row.state === "failed");
  if (failed) return `Getting ready: ${failed.title} failed`;
  if (stoppedRun)
    return stoppedRun.status === "cancelled"
      ? "Getting ready: processing stopped"
      : "Getting ready: processing failed";
  const done = rows.filter((row) => row.state === "done").length;
  const needs = rows.filter((row) => row.state === "needs-you");
  if (
    needs.length === 0 &&
    rows.some((row) => row.runDisposition !== undefined) &&
    rows.every(
      (row) =>
        row.state === "done" ||
        (row.state === "queued" && row.runDisposition === "omitted"),
    )
  ) {
    return "Getting ready: selected work finished";
  }
  if (done === rows.length) return "Getting ready: all done";
  const progress = `Getting ready: ${done} of ${rows.length} done`;
  if (needs.length === 0) return progress;
  return needs.length === 1
    ? `${progress}, ${needs[0]?.title ?? ""} needs you`
    : `${progress}, ${needs.length} need you`;
}
