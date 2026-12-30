/**
 * Strict audio-priority upload scheduler for recorded keeper parts and heartbeats
 * (`D-video-keeper-tiers`, `D-video-keepers-never-transit-turn`, Spike S13 #6058,
 * VID-05 #6050).
 *
 * Priority order is strictly `heartbeat > audio > video`:
 * - `video` uploads (16 MiB multipart chunks or direct-channel parts) never start
 *   while any `heartbeat` or `audio` task is queued, active, or backing off.
 * - `audio` uploads yield to queued/active `heartbeat` tasks.
 * - Optionally aborts and re-queues active `video` tasks without consuming a
 *   retry attempt when `preemptActiveVideo` is enabled.
 * - Pauses dispatch while offline (`"Uploads when the host is online"`) and
 *   resumes in strict priority order when online returns.
 */

import {
  createVideoBudgetGate,
  type LiveCallNetworkMetrics,
} from "./liveCallBudget";
import {
  type EnqueueUploadTaskOptions,
  NonRetryableUploadError,
  OFFLINE_UPLOAD_NOTICE,
  type PacerClock,
  type PacerListener,
  type RetryPolicy,
  type UploadPacerSnapshot,
  type UploadPriorityLane,
  type UploadTaskHandle,
  type VideoPausedReason,
  VideoUploadCancelledError,
  type VideoUploadPacerOptions,
} from "./videoUploadPacerTypes";

export {
  createLiveCallBudgetController,
  deriveLiveCallMetrics,
  LIVE_CALL_AUDIO_BITRATE_BPS,
  LIVE_CALL_HEADROOM_FACTOR,
  LIVE_CALL_JITTER_SPIKE_MS,
  LIVE_CALL_JITTER_SUSTAIN_MS,
  LIVE_CALL_RECOVERY_FACTOR,
  LIVE_CALL_RECOVERY_INTERVAL_MS,
  LIVE_CALL_RTT_SPIKE_DELTA_MS,
  type LiveCallBudgetController,
  type LiveCallBudgetSnapshot,
  type LiveCallNetworkMetrics,
} from "./liveCallBudget";
export {
  type EnqueueUploadTaskOptions,
  NonRetryableUploadError,
  OFFLINE_UPLOAD_NOTICE,
  type PacerClock,
  type PacerListener,
  planMultipartUploadParts,
  type RetryPolicy,
  type UploadPacerSnapshot,
  type UploadPriorityLane,
  type UploadTaskHandle,
  VIDEO_UPLOAD_PART_BYTES,
  type VideoPausedReason,
  VideoUploadCancelledError,
  type VideoUploadPacerOptions,
  type VideoUploadPartSlice,
} from "./videoUploadPacerTypes";

type BackoffRetry = Required<Omit<RetryPolicy, "isRetryable" | "delayMs">>;

class PreemptSignalReason extends Error {
  constructor() {
    super("Preempted by higher-priority upload lane");
    this.name = "PreemptSignalReason";
  }
}

const LANE_ORDER: readonly UploadPriorityLane[] = [
  "heartbeat",
  "audio",
  "video",
];

const DEFAULT_CLOCK: PacerClock = {
  nowMs: () => Date.now(),
  setTimer: (fn, delayMs) => globalThis.setTimeout(fn, delayMs),
  clearTimer: (handle) =>
    globalThis.clearTimeout(handle as ReturnType<typeof setTimeout>),
};

const DEFAULT_RETRY: BackoffRetry = {
  maxAttempts: 3,
  baseBackoffMs: 500,
  maxBackoffMs: 15_000,
  backoffFactor: 2,
};

function sanitizeConcurrency(
  value: number | undefined,
  fallback: number,
): number {
  if (value === undefined || !Number.isFinite(value)) return fallback;
  return Math.max(1, Math.floor(value));
}

function emptyLaneCounts(): Record<UploadPriorityLane, number> {
  return { heartbeat: 0, audio: 0, video: 0 };
}

type InternalTask = {
  readonly id: string;
  readonly lane: UploadPriorityLane;
  readonly seq: number;
  readonly tag: string | undefined;
  readonly byteLength: number;
  readonly pacingBytes: ((result: unknown) => number) | undefined;
  readonly run: (signal: AbortSignal, attempt: number) => Promise<unknown>;
  readonly retry: BackoffRetry & Pick<RetryPolicy, "isRetryable" | "delayMs">;
  readonly externalSignal: AbortSignal | undefined;
  readonly externalAbortHandler: (() => void) | undefined;
  readonly resolve: (value: unknown) => void;
  readonly reject: (reason?: unknown) => void;
  state: "queued" | "active" | "waiting_retry" | "settled";
  attemptsStarted: number;
  attemptController: AbortController | null;
  retryTimer: unknown;
  preemptRequested: boolean;
  cancelRequested: boolean;
  cancelReason: string | undefined;
};

export type VideoUploadPacer = {
  readonly enqueue: <T>(
    options: EnqueueUploadTaskOptions<T>,
  ) => UploadTaskHandle<T>;
  readonly setOnline: (online: boolean) => void;
  readonly setPaused: (paused: boolean) => void;
  readonly setLiveCallMetrics: (metrics: LiveCallNetworkMetrics | null) => void;
  readonly cancelByTag: (tag: string, reason?: string) => number;
  readonly wakeRetries: (tag: string) => number;
  readonly cancelAll: (reason?: string) => number;
  readonly snapshot: () => UploadPacerSnapshot;
  readonly subscribe: (listener: PacerListener) => () => void;
  readonly drain: () => Promise<void>;
};

export function createVideoUploadPacer(
  options: VideoUploadPacerOptions = {},
): VideoUploadPacer {
  const clock = options.clock ?? DEFAULT_CLOCK;
  const maxConcurrency: Record<UploadPriorityLane, number> = {
    heartbeat: sanitizeConcurrency(options.maxHeartbeatConcurrency, 2),
    audio: sanitizeConcurrency(options.maxAudioConcurrency, 2),
    video: sanitizeConcurrency(options.maxVideoConcurrency, 1),
  };
  const preemptActiveVideo = options.preemptActiveVideo ?? false;
  const blockVideoDuringAudioRetry = options.blockVideoDuringAudioRetry ?? true;
  const baseRetry = options.defaultRetry;

  let online = options.initialOnline ?? true;
  let paused = options.initialPaused ?? false;
  let nextSeq = 1;
  const budgetGate = createVideoBudgetGate(clock.nowMs());
  let budgetTimer: unknown = null;

  const queued: Record<UploadPriorityLane, InternalTask[]> = {
    heartbeat: [],
    audio: [],
    video: [],
  };
  const active: Record<UploadPriorityLane, Set<InternalTask>> = {
    heartbeat: new Set(),
    audio: new Set(),
    video: new Set(),
  };
  const waitingRetry: Record<UploadPriorityLane, Set<InternalTask>> = {
    heartbeat: new Set(),
    audio: new Set(),
    video: new Set(),
  };

  const completed = emptyLaneCounts();
  const failed = emptyLaneCounts();
  const cancelled = emptyLaneCounts();
  const listeners = new Set<PacerListener>();
  const drainWaiters = new Set<() => void>();

  function totalPendingCount(): number {
    let total = 0;
    for (const lane of LANE_ORDER) {
      total +=
        queued[lane].length + active[lane].size + waitingRetry[lane].size;
    }
    return total;
  }

  function hasHigherPriorityWorkThanAudio(): boolean {
    return (
      queued.heartbeat.length > 0 ||
      active.heartbeat.size > 0 ||
      waitingRetry.heartbeat.size > 0
    );
  }

  function hasHigherPriorityWorkThanVideo(): boolean {
    if (hasHigherPriorityWorkThanAudio()) return true;
    return (
      queued.audio.length > 0 ||
      active.audio.size > 0 ||
      (blockVideoDuringAudioRetry && waitingRetry.audio.size > 0)
    );
  }

  function clearBudgetTimer(): void {
    if (budgetTimer !== null) {
      clock.clearTimer(budgetTimer);
      budgetTimer = null;
    }
  }

  function computeVideoPausedReason(nowMs: number): VideoPausedReason | null {
    const videoWaitingOrActive =
      queued.video.length > 0 ||
      waitingRetry.video.size > 0 ||
      active.video.size > 0;
    if (!videoWaitingOrActive) return null;
    if (paused) return "paused";
    if (!online) return "offline";
    if (hasHigherPriorityWorkThanVideo()) return "high_priority_active";
    if (queued.video.length > 0 && active.video.size >= maxConcurrency.video) {
      return "concurrency_full";
    }
    if (queued.video.length > 0 && budgetGate.waitMs(nowMs) !== null) {
      return "bandwidth_budget";
    }
    return null;
  }

  function buildSnapshot(): UploadPacerSnapshot {
    const nowMs = clock.nowMs();
    const queuedVideoBytes =
      queued.video.reduce((sum, t) => sum + t.byteLength, 0) +
      Array.from(waitingRetry.video).reduce((sum, t) => sum + t.byteLength, 0);
    const activeVideoBytes = Array.from(active.video).reduce(
      (sum, t) => sum + t.byteLength,
      0,
    );
    const videoPausedReason = computeVideoPausedReason(nowMs);
    const budgetState = budgetGate.snapshot(nowMs);
    const hasPendingVideo = queuedVideoBytes > 0 || activeVideoBytes > 0;
    return {
      online,
      paused,
      queued: {
        heartbeat: queued.heartbeat.length,
        audio: queued.audio.length,
        video: queued.video.length,
      },
      active: {
        heartbeat: active.heartbeat.size,
        audio: active.audio.size,
        video: active.video.size,
      },
      waitingRetry: {
        heartbeat: waitingRetry.heartbeat.size,
        audio: waitingRetry.audio.size,
        video: waitingRetry.video.size,
      },
      completed: { ...completed },
      failed: { ...failed },
      cancelled: { ...cancelled },
      queuedVideoBytes,
      activeVideoBytes,
      audioProtected: true,
      videoPausedReason,
      videoBudgetBps: budgetState.effectiveBudgetBps,
      videoBudgetMultiplier: budgetState.multiplier,
      offlineNotice: !online && hasPendingVideo ? OFFLINE_UPLOAD_NOTICE : null,
    };
  }

  function notifyListeners(): void {
    const snap = buildSnapshot();
    for (const listener of listeners) {
      listener(snap);
    }
    if (totalPendingCount() === 0 && drainWaiters.size > 0) {
      const waiters = Array.from(drainWaiters);
      drainWaiters.clear();
      for (const resolve of waiters) resolve();
    }
  }

  function insertSortedFifo(task: InternalTask): void {
    const laneQueue = queued[task.lane];
    let idx = laneQueue.length;
    while (idx > 0 && (laneQueue[idx - 1]?.seq ?? 0) > task.seq) {
      idx -= 1;
    }
    laneQueue.splice(idx, 0, task);
  }

  function cleanupExternalAbort(task: InternalTask): void {
    if (task.externalSignal && task.externalAbortHandler) {
      task.externalSignal.removeEventListener(
        "abort",
        task.externalAbortHandler,
      );
    }
  }

  function settleSuccess(task: InternalTask, value: unknown): void {
    if (task.state === "settled") return;
    task.state = "settled";
    cleanupExternalAbort(task);
    completed[task.lane] += 1;
    task.resolve(value);
  }

  function settleFailure(task: InternalTask, error: unknown): void {
    if (task.state === "settled") return;
    task.state = "settled";
    cleanupExternalAbort(task);
    failed[task.lane] += 1;
    task.reject(error);
  }

  function settleCancel(task: InternalTask, reason?: string): void {
    if (task.state === "settled") return;
    task.state = "settled";
    cleanupExternalAbort(task);
    cancelled[task.lane] += 1;
    task.reject(new VideoUploadCancelledError(task.id, task.lane, reason));
  }

  function cancelTask(task: InternalTask, reason?: string): void {
    if (task.state === "settled" || task.cancelRequested) return;
    task.cancelRequested = true;
    task.cancelReason = reason;

    if (task.state === "queued") {
      const laneQueue = queued[task.lane];
      const idx = laneQueue.indexOf(task);
      if (idx !== -1) laneQueue.splice(idx, 1);
      settleCancel(task, reason);
      notifyListeners();
      schedulePump();
      return;
    }

    if (task.state === "waiting_retry") {
      if (task.retryTimer !== null) {
        clock.clearTimer(task.retryTimer);
        task.retryTimer = null;
      }
      waitingRetry[task.lane].delete(task);
      settleCancel(task, reason);
      notifyListeners();
      schedulePump();
      return;
    }

    if (task.state === "active" && task.attemptController) {
      task.attemptController.abort(
        new VideoUploadCancelledError(task.id, task.lane, reason),
      );
    }
  }

  function requestVideoPreemption(): void {
    if (!preemptActiveVideo || active.video.size === 0) return;
    for (const task of active.video) {
      if (!task.preemptRequested && !task.cancelRequested) {
        task.preemptRequested = true;
        task.attemptController?.abort(new PreemptSignalReason());
      }
    }
  }

  function computeRetryDelayMs(task: InternalTask, error: unknown): number {
    const asked = task.retry.delayMs?.(error, task.attemptsStarted) ?? null;
    if (asked !== null) return asked;
    const exponent = Math.max(0, task.attemptsStarted - 1);
    const raw =
      task.retry.baseBackoffMs * Math.pow(task.retry.backoffFactor, exponent);
    return Math.min(task.retry.maxBackoffMs, Math.max(0, Math.round(raw)));
  }

  function isErrorRetryable(task: InternalTask, error: unknown): boolean {
    if (error instanceof NonRetryableUploadError) return false;
    if (error instanceof VideoUploadCancelledError) return false;
    if (task.retry.isRetryable) {
      return task.retry.isRetryable(error, task.attemptsStarted);
    }
    return true;
  }

  function requeueWaiting(task: InternalTask): void {
    clock.clearTimer(task.retryTimer);
    task.retryTimer = null;
    waitingRetry[task.lane].delete(task);
    task.state = "queued";
    insertSortedFifo(task);
  }

  function startTask(task: InternalTask): void {
    task.state = "active";
    task.preemptRequested = false;
    task.attemptsStarted += 1;
    const controller = new AbortController();
    task.attemptController = controller;
    active[task.lane].add(task);

    const attemptNum = task.attemptsStarted;
    const startedAtMs = clock.nowMs();
    Promise.resolve()
      .then(() => task.run(controller.signal, attemptNum))
      .then(
        (result) => {
          active[task.lane].delete(task);
          task.attemptController = null;
          if (task.cancelRequested) {
            settleCancel(task, task.cancelReason);
          } else {
            if (task.lane === "video") {
              const sentBytes = task.pacingBytes
                ? Math.max(0, task.pacingBytes(result))
                : task.byteLength;
              budgetGate.charge(sentBytes, startedAtMs, clock.nowMs());
            }
            settleSuccess(task, result);
          }
          notifyListeners();
          pump();
        },
        (err: unknown) => {
          active[task.lane].delete(task);
          task.attemptController = null;

          if (task.cancelRequested) {
            settleCancel(task, task.cancelReason);
            notifyListeners();
            pump();
            return;
          }

          if (task.preemptRequested) {
            // Re-queue without spending a retry attempt.
            task.attemptsStarted = Math.max(0, task.attemptsStarted - 1);
            task.preemptRequested = false;
            task.state = "queued";
            insertSortedFifo(task);
            notifyListeners();
            pump();
            return;
          }

          const canRetry =
            task.attemptsStarted < task.retry.maxAttempts &&
            isErrorRetryable(task, err);
          if (!canRetry) {
            settleFailure(task, err);
            notifyListeners();
            pump();
            return;
          }

          const delayMs = computeRetryDelayMs(task, err);
          task.state = "waiting_retry";
          waitingRetry[task.lane].add(task);
          task.retryTimer = clock.setTimer(() => {
            if (task.cancelRequested || task.state !== "waiting_retry") return;
            requeueWaiting(task);
            notifyListeners();
            pump();
          }, delayMs);
          notifyListeners();
          pump();
        },
      );
  }

  function pump(): void {
    if (!online || paused) {
      return;
    }

    let dispatched = true;
    while (dispatched) {
      dispatched = false;

      if (
        queued.heartbeat.length > 0 &&
        active.heartbeat.size < maxConcurrency.heartbeat
      ) {
        const next = queued.heartbeat.shift();
        if (next) {
          startTask(next);
          dispatched = true;
          continue;
        }
      }

      if (
        !hasHigherPriorityWorkThanAudio() &&
        queued.audio.length > 0 &&
        active.audio.size < maxConcurrency.audio
      ) {
        const next = queued.audio.shift();
        if (next) {
          startTask(next);
          dispatched = true;
          continue;
        }
      }

      if (
        !hasHigherPriorityWorkThanVideo() &&
        queued.video.length > 0 &&
        active.video.size < maxConcurrency.video
      ) {
        const delayMs = budgetGate.nextDelayMs(clock.nowMs());
        if (delayMs === null) {
          clearBudgetTimer();
          const next = queued.video.shift();
          if (next) {
            startTask(next);
            dispatched = true;
            continue;
          }
        } else if (Number.isFinite(delayMs) && budgetTimer === null) {
          budgetTimer = clock.setTimer(() => {
            budgetTimer = null;
            notifyListeners();
            pump();
          }, delayMs);
          notifyListeners();
        }
      } else if (queued.video.length === 0) {
        clearBudgetTimer();
      }
    }
  }

  let pumpScheduled = false;
  function schedulePump(): void {
    if (pumpScheduled) return;
    pumpScheduled = true;
    queueMicrotask(() => {
      pumpScheduled = false;
      pump();
    });
  }

  function enqueue<T>(
    taskOptions: EnqueueUploadTaskOptions<T>,
  ): UploadTaskHandle<T> {
    const seq = taskOptions.seq ?? nextSeq++;
    const id = taskOptions.id ?? `${taskOptions.lane}-${seq}`;
    const byteLength = Math.max(0, Math.floor(taskOptions.byteLength ?? 0));
    const retryCfg = {
      maxAttempts: Math.max(
        1,
        Math.floor(
          taskOptions.retry?.maxAttempts ??
            baseRetry?.maxAttempts ??
            DEFAULT_RETRY.maxAttempts,
        ),
      ),
      baseBackoffMs: Math.max(
        0,
        taskOptions.retry?.baseBackoffMs ??
          baseRetry?.baseBackoffMs ??
          DEFAULT_RETRY.baseBackoffMs,
      ),
      maxBackoffMs: Math.max(
        0,
        taskOptions.retry?.maxBackoffMs ??
          baseRetry?.maxBackoffMs ??
          DEFAULT_RETRY.maxBackoffMs,
      ),
      backoffFactor: Math.max(
        1,
        taskOptions.retry?.backoffFactor ??
          baseRetry?.backoffFactor ??
          DEFAULT_RETRY.backoffFactor,
      ),
      isRetryable: taskOptions.retry?.isRetryable ?? baseRetry?.isRetryable,
      delayMs: taskOptions.retry?.delayMs ?? baseRetry?.delayMs,
    };

    let resolveFn!: (value: unknown) => void;
    let rejectFn!: (reason?: unknown) => void;
    const promise = new Promise<T>((resolve, reject) => {
      resolveFn = resolve as (value: unknown) => void;
      rejectFn = reject;
    });

    const task: InternalTask = {
      id,
      lane: taskOptions.lane,
      seq,
      tag: taskOptions.tag,
      byteLength,
      pacingBytes: taskOptions.pacingBytes as
        | ((result: unknown) => number)
        | undefined,
      run: taskOptions.run as (
        signal: AbortSignal,
        attempt: number,
      ) => Promise<unknown>,
      retry: retryCfg,
      externalSignal: taskOptions.signal,
      externalAbortHandler: undefined,
      resolve: resolveFn,
      reject: rejectFn,
      state: "queued",
      attemptsStarted: 0,
      attemptController: null,
      retryTimer: null,
      preemptRequested: false,
      cancelRequested: false,
      cancelReason: undefined,
    };

    if (taskOptions.signal?.aborted) {
      cancelled[task.lane] += 1;
      rejectFn(
        new VideoUploadCancelledError(
          id,
          task.lane,
          typeof taskOptions.signal.reason === "string"
            ? taskOptions.signal.reason
            : "signal already aborted",
        ),
      );
      notifyListeners();
      return {
        id,
        lane: task.lane,
        seq,
        promise,
        cancel: () => undefined,
      };
    }

    if (taskOptions.signal) {
      const handler = () => {
        const reason =
          typeof taskOptions.signal?.reason === "string"
            ? taskOptions.signal.reason
            : "aborted by signal";
        cancelTask(task, reason);
      };
      (
        task as { externalAbortHandler: (() => void) | undefined }
      ).externalAbortHandler = handler;
      taskOptions.signal.addEventListener("abort", handler, { once: true });
    }

    insertSortedFifo(task);
    if (task.lane === "heartbeat" || task.lane === "audio") {
      requestVideoPreemption();
    }
    notifyListeners();
    pump();

    return {
      id,
      lane: task.lane,
      seq,
      promise,
      cancel: (reason?: string) => cancelTask(task, reason),
    };
  }

  function setOnline(nextOnline: boolean): void {
    if (online === nextOnline) return;
    online = nextOnline;
    if (!online) clearBudgetTimer();
    notifyListeners();
    if (online) {
      pump();
    }
  }

  function setPaused(nextPaused: boolean): void {
    if (paused === nextPaused) return;
    paused = nextPaused;
    if (paused) clearBudgetTimer();
    notifyListeners();
    if (!paused) {
      pump();
    }
  }

  function setLiveCallMetrics(metrics: LiveCallNetworkMetrics | null): void {
    budgetGate.observe(metrics, clock.nowMs());
    clearBudgetTimer();
    notifyListeners();
    pump();
  }

  function cancelWhere(
    predicate: (task: InternalTask) => boolean,
    reason?: string,
  ): number {
    const targets: InternalTask[] = [];
    for (const lane of LANE_ORDER) {
      for (const task of queued[lane]) {
        if (predicate(task)) targets.push(task);
      }
      for (const task of waitingRetry[lane]) {
        if (predicate(task)) targets.push(task);
      }
      for (const task of active[lane]) {
        if (predicate(task)) targets.push(task);
      }
    }
    for (const task of targets) {
      cancelTask(task, reason);
    }
    return targets.length;
  }

  function wakeRetries(tag: string): number {
    const woken = LANE_ORDER.flatMap((lane) =>
      Array.from(waitingRetry[lane]).filter((task) => task.tag === tag),
    );
    woken.forEach(requeueWaiting);
    notifyListeners();
    pump();
    return woken.length;
  }

  return {
    enqueue,
    wakeRetries,
    setOnline,
    setPaused,
    setLiveCallMetrics,
    cancelByTag: (tag: string, reason?: string) =>
      cancelWhere((t) => t.tag === tag, reason),
    cancelAll: (reason?: string) => {
      clearBudgetTimer();
      return cancelWhere(() => true, reason);
    },
    snapshot: buildSnapshot,
    subscribe: (listener: PacerListener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    drain: () => {
      if (totalPendingCount() === 0) return Promise.resolve();
      return new Promise<void>((resolve) => {
        drainWaiters.add(resolve);
      });
    },
  };
}
