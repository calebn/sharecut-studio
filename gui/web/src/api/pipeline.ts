import { isShareProjectKey } from "../shareMode";
import { requestDuckingReplan } from "../state/duckingReplan";
import type {
  PipelineConfigResponse,
  PipelineEvent,
  PipelineJobSnapshot,
  PipelineStatusResponse,
} from "../types/pipeline";
import {
  ApiError,
  modelNeededOfJob,
  notDownloadedLine,
} from "../utils/apiError";
import { isTerminalJobStatus, jobResultPaths } from "../utils/pipeline";
import { apiFetch, HOST_KEY } from "./http";
import { openJobStream } from "./jobStream";

export async function loadPipelineSteps(): Promise<string[]> {
  const res = await apiFetch(HOST_KEY, { host: "/api/pipeline/steps" });
  const data = (await res.json()) as { steps: string[] };
  return data.steps;
}

const knownMusicUnderVoDb = new Map<string, unknown>();

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function readMusicUnderVoDb(config: unknown): unknown {
  if (!isRecord(config)) return undefined;
  if (isRecord(config.mix) && "music_under_vo_db" in config.mix) {
    return config.mix.music_under_vo_db;
  }
  if ("music_under_vo_db" in config) {
    return config.music_under_vo_db;
  }
  return undefined;
}

export async function loadPipelineConfig(
  projectPath: string,
): Promise<PipelineConfigResponse> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Pipeline config is not available for shared guests");
  }
  const res = await apiFetch(HOST_KEY, {
    host: `/api/pipeline/config?path=${encodeURIComponent(projectPath)}`,
  });
  const data = (await res.json()) as PipelineConfigResponse;
  const depth = readMusicUnderVoDb(data?.config);
  if (depth !== undefined) knownMusicUnderVoDb.set(projectPath, depth);
  else knownMusicUnderVoDb.delete(projectPath);
  return data;
}

export async function putPipelineConfig(
  projectPath: string,
  body: {
    config?: Record<string, unknown>;
    enabled_steps?: string[];
    unattended?: boolean;
    reset?: boolean;
  },
): Promise<PipelineConfigResponse> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Pipeline config is not available for shared guests");
  }
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/pipeline/config" },
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: projectPath, ...body }),
    },
  );
  const saved = (await res.json()) as PipelineConfigResponse;
  const hasKnown = knownMusicUnderVoDb.has(projectPath);
  const prevDepth = knownMusicUnderVoDb.get(projectPath);
  const sentDepth = readMusicUnderVoDb(body.config);
  const savedDepth = readMusicUnderVoDb(saved?.config);
  const nextDepth = savedDepth !== undefined ? savedDepth : sentDepth;

  if (hasKnown) {
    if (nextDepth !== undefined)
      knownMusicUnderVoDb.set(projectPath, nextDepth);
    else if (body.reset) knownMusicUnderVoDb.delete(projectPath);
  }

  const shouldReplan =
    body.reset === true ||
    (sentDepth !== undefined &&
      (!hasKnown || !Object.is(prevDepth, nextDepth))) ||
    (hasKnown && savedDepth !== undefined && !Object.is(prevDepth, savedDepth));

  if (shouldReplan) {
    requestDuckingReplan();
  }
  return saved;
}

export async function enqueueSetupRun(projectPath: string): Promise<boolean> {
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/pipeline/setup-run" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: projectPath }),
    },
  );
  const { queued } = (await res.json()) as { queued: boolean };
  return queued;
}

export async function loadPipelineStatus(init?: {
  signal?: AbortSignal;
}): Promise<PipelineStatusResponse> {
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/pipeline/status" },
    { signal: init?.signal },
  );
  return res.json() as Promise<PipelineStatusResponse>;
}

export type TranscriptVocabulary = {
  show_title: string | null;
  prompt_limit: number | null;
  prompt_primer: string;
  terms: string[];
  guest_names: string[];
  revision: string | null;
  needs_retranscription: boolean;
  /** Track ids with hand-edited transcripts; Re-transcribe asks before replacing them. */
  edited_tracks: string[];
};

export async function loadTranscriptVocabulary(
  projectPath: string,
): Promise<TranscriptVocabulary> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Vocabulary is not available for shared guests");
  }
  const params = new URLSearchParams({ path: projectPath });
  const res = await apiFetch("", {
    host: `/api/transcript/vocabulary?${params}`,
  });
  return res.json() as Promise<TranscriptVocabulary>;
}

export type StaleTrack = {
  track_id: string;
  name: string;
  recorded: string;
};

export type TranscriptLanguageStatus = {
  language: string | null;
  stale_tracks: StaleTrack[];
  edited_stale_tracks: StaleTrack[];
};

export async function loadTranscriptLanguageStatus(
  projectPath: string,
  language: string | null,
  init?: { signal?: AbortSignal },
): Promise<TranscriptLanguageStatus> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Language status is not available for shared guests");
  }
  const params = new URLSearchParams({ path: projectPath });
  if (language) params.set("language", language);
  const res = await apiFetch(
    "",
    { host: `/api/transcript/language-status?${params}` },
    { signal: init?.signal },
  );
  return res.json() as Promise<TranscriptLanguageStatus>;
}

export async function saveTranscriptVocabulary(
  projectPath: string,
  vocabulary: Pick<TranscriptVocabulary, "terms" | "guest_names"> & {
    base_revision: string | null;
  },
): Promise<TranscriptVocabulary> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Vocabulary is not available for shared guests");
  }
  const res = await apiFetch(
    "",
    { host: "/api/transcript/vocabulary" },
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: projectPath, ...vocabulary }),
    },
  );
  return res.json() as Promise<TranscriptVocabulary>;
}

export async function startPipelineRun(
  projectPath: string,
  opts?: {
    fromStep?: string;
    onlyStep?: string;
    skipSteps?: string[];
    enabledSteps?: string[];
    unattended?: boolean;
    config?: Record<string, unknown>;
    useWorkingSet?: boolean;
    forceTranscribe?: boolean;
    retimeWords?: boolean;
    overwriteEdited?: boolean;
  },
): Promise<PipelineJobSnapshot> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Pipeline is not available for shared guests");
  }
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/pipeline/run" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: projectPath,
        from_step: opts?.fromStep ?? null,
        only_step: opts?.onlyStep ?? null,
        skip_steps: opts?.skipSteps ?? null,
        enabled_steps: opts?.enabledSteps ?? null,
        unattended: opts?.unattended ?? null,
        config: opts?.config ?? null,
        use_working_set: opts?.useWorkingSet ?? true,
        force_transcribe: opts?.forceTranscribe ?? false,
        retime_words: opts?.retimeWords ?? false,
        overwrite_edited: opts?.overwriteEdited ?? false,
      }),
    },
  );
  const data = (await res.json()) as { job: PipelineJobSnapshot };
  return data.job;
}

export async function retryPipelineJob(
  projectPath: string,
  jobId: string,
): Promise<PipelineJobSnapshot> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Pipeline is not available for shared guests");
  }
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/pipeline/retry" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: projectPath, job_id: jobId }),
    },
  );
  const data = (await res.json()) as { job: PipelineJobSnapshot };
  return data.job;
}

export async function cancelPipelineRun(
  jobId?: string | null,
): Promise<PipelineJobSnapshot> {
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/pipeline/cancel" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ job_id: jobId ?? null }),
    },
  );
  const data = (await res.json()) as { job: PipelineJobSnapshot };
  return data.job;
}

/** Host: async job. Guest edit share: poll its token-scoped render job. */
export async function startRenderPreview(
  projectPath: string,
): Promise<
  | { mode: "job"; job: PipelineJobSnapshot }
  | { mode: "sync"; ok: boolean; cancelled?: boolean }
> {
  if (isShareProjectKey(projectPath)) {
    const res = await apiFetch(
      projectPath,
      { guest: "/daw/render-preview" },
      { method: "POST" },
    );
    const data = (await res.json()) as { job: { id: string } };
    const deadline = Date.now() + 600_000;
    while (Date.now() < deadline) {
      const statusRes = await apiFetch(projectPath, {
        guest: `/daw/render-preview/${encodeURIComponent(data.job.id)}`,
      });
      const status = (await statusRes.json()) as {
        job: { status: string; error: string | null };
      };
      if (status.job.status === "ok") {
        return { mode: "sync", ok: true };
      }
      if (status.job.status === "cancelled") {
        return { mode: "sync", ok: false, cancelled: true };
      }
      // ok and cancelled returned above, so any other terminal status is a failure.
      if (isTerminalJobStatus(status.job.status)) {
        throw new Error(status.job.error ?? "Render preview failed");
      }
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
    throw new Error("Timed out waiting for render preview");
  }
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/pipeline/render-preview" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: projectPath }),
    },
  );
  const data = (await res.json()) as { job: PipelineJobSnapshot };
  return { mode: "job", job: data.job };
}

/** Cooperatively cancel an in-flight host render-preview job; no-op on share keys. */
export async function cancelRenderPreview(
  projectPath: string,
  jobId: string,
): Promise<void> {
  if (isShareProjectKey(projectPath)) {
    return;
  }
  await cancelPipelineRun(jobId);
}

/** A share link starts an export with the host's own formats: no body names any. */
export async function startGuestExport(projectKey: string): Promise<void> {
  await apiFetch(
    projectKey,
    { guest: "/daw/export" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    },
  );
}

/** Whether the newest export job of a share link ended in failure. */
export async function guestExportFailed(projectKey: string): Promise<boolean> {
  const res = await apiFetch(projectKey, { guest: "/daw/export/status" });
  const body = (await res.json()) as { job?: { status?: string } | null };
  return body.job?.status === "error";
}
/**
 * A followed job ended `cancelled`: someone asked it to stop. Not a failure.
 * `job` is the terminal snapshot; a cancel that came after the job wrote its
 * files still lists them in `result.paths`.
 */
export class JobCancelledError extends Error {
  override name = "JobCancelledError";
  readonly job: PipelineJobSnapshot;

  constructor(job: PipelineJobSnapshot, message: string) {
    super(message);
    this.job = job;
  }
}

export class JobFailedError extends Error {
  override name = "JobFailedError";
  readonly job: PipelineJobSnapshot;

  constructor(job: PipelineJobSnapshot, message: string) {
    super(message);
    this.job = job;
  }
}

/**
 * The error a failed job raises: a `model_needed` ApiError when the snapshot
 * names the missing model, so the Model need row can offer the download.
 */
export function jobFailure(
  done: PipelineJobSnapshot,
  failLabel: string,
): Error {
  const model = modelNeededOfJob(done);
  return model
    ? new ApiError(notDownloadedLine(model), "model_needed", 409, model)
    : new JobFailedError(done, done.error || done.message || failLabel);
}

/**
 * Follow a job to its terminal snapshot. Resolves only on `ok`; a cancelled job
 * throws `JobCancelledError`, a failed one an `Error` with its message.
 */
export async function followJobToOk(
  jobId: string,
  failLabel: string,
  opts?: { timeoutMs?: number; signal?: AbortSignal },
): Promise<PipelineJobSnapshot> {
  const done = await waitForPipelineJob(jobId, opts);
  if (done.status === "cancelled") {
    throw new JobCancelledError(done, done.message || failLabel);
  }
  if (done.status !== "ok") {
    throw jobFailure(done, failLabel);
  }
  return done;
}

export async function followExportJob(
  jobId: string,
  failLabel: string,
  opts?: { timeoutMs?: number; signal?: AbortSignal },
): Promise<string[]> {
  return jobResultPaths(await followJobToOk(jobId, failLabel, opts));
}

/**
 * Wait until a Studio job reaches ok|error|cancelled.
 *
 * Checks the current status once (a job can already be terminal), then
 * follows that job's own SSE stream: each subscriber has its own queue, so
 * any number of concurrent callers get the full stream. If the stream
 * closes without a terminal job, a one-shot status re-check either finishes
 * the wait or fails it with "Lost connection…". While the stream is open, a
 * status re-check every `JOB_STREAM_RECHECK_MS` finishes the wait if the
 * stream went silent.
 */
export async function waitForPipelineJob(
  jobId: string,
  opts?: {
    timeoutMs?: number;
    signal?: AbortSignal;
    onJob?: (job: PipelineJobSnapshot) => void;
  },
): Promise<PipelineJobSnapshot> {
  const timeoutMs = opts?.timeoutMs ?? 600_000;
  const callerSignal = opts?.signal;
  const controller = new AbortController();
  const signal = controller.signal;

  const fromStatus = async (): Promise<PipelineJobSnapshot | null> => {
    const st = await loadPipelineStatus({ signal });
    const rows = [st.job, ...(st.jobs ?? [])].filter(
      (job): job is PipelineJobSnapshot => job != null,
    );
    return (
      rows.find((job) => job.id === jobId && isTerminalJobStatus(job.status)) ??
      null
    );
  };

  return new Promise<PipelineJobSnapshot>((resolve, reject) => {
    let settled = false;
    let stream: ReturnType<typeof openJobStream> | undefined;
    const cleanup = () => {
      window.clearTimeout(timeout);
      stream?.close();
      callerSignal?.removeEventListener("abort", onAbort);
      controller.abort();
    };
    const finish = (job: PipelineJobSnapshot) => {
      if (settled) return;
      settled = true;
      cleanup();
      resolve(job);
    };
    const fail = (err: unknown) => {
      if (settled) return;
      settled = true;
      cleanup();
      reject(err);
    };
    const onAbort = () => fail(new DOMException("Aborted", "AbortError"));
    const timeout = window.setTimeout(() => {
      fail(new Error("Timed out waiting for job"));
    }, timeoutMs);
    callerSignal?.addEventListener("abort", onAbort);
    if (callerSignal?.aborted) {
      onAbort();
      return;
    }

    void fromStatus()
      .then((early) => {
        if (settled) return;
        if (early) {
          finish(early);
          return;
        }
        stream = openJobStream<PipelineEvent, PipelineJobSnapshot>({
          url: pipelineEventsUrl(jobId),
          recheck: { check: fromStatus, onResult: (job) => finish(job) },
          onFrame: (data) => {
            const job = data.job;
            if (job?.id !== jobId) return;
            opts?.onJob?.(job);
            if (isTerminalJobStatus(job.status)) finish(job);
          },
          onError: (es) => {
            if (settled) return;
            void fromStatus()
              .then((job) => {
                if (job) {
                  finish(job);
                  return;
                }
                if (es.readyState === EventSource.CLOSED) {
                  fail(new Error("Lost connection while waiting for job"));
                }
              })
              .catch(() => {
                /* ignore transient */
              });
          },
        });
      })
      .catch(fail);
  });
}

export function pipelineEventsUrl(jobId?: string | null): string {
  if (jobId) {
    return `/api/pipeline/events?job_id=${encodeURIComponent(jobId)}`;
  }
  return "/api/pipeline/events";
}
