/**
 * Shared types, error classes, and 16 MiB multipart slice planner for
 * `videoUploadPacer.ts`.
 */

export const VIDEO_UPLOAD_PART_BYTES = 16 * 1024 * 1024;
export const OFFLINE_UPLOAD_NOTICE = "Uploads when the host is online";

export type UploadPriorityLane = "heartbeat" | "audio" | "video";

export type VideoPausedReason =
  | "high_priority_active"
  | "offline"
  | "paused"
  | "concurrency_full"
  | "bandwidth_budget";

export type PacerClock = {
  readonly nowMs: () => number;
  readonly setTimer: (fn: () => void, delayMs: number) => unknown;
  readonly clearTimer: (handle: unknown) => void;
};

export type RetryPolicy = {
  readonly maxAttempts?: number;
  readonly baseBackoffMs?: number;
  readonly maxBackoffMs?: number;
  readonly backoffFactor?: number;
  readonly isRetryable?: (error: unknown, attempt: number) => boolean;
  readonly delayMs?: (error: unknown, attempt: number) => number | null;
};

export type VideoUploadPacerOptions = {
  readonly initialOnline?: boolean;
  readonly initialPaused?: boolean;
  readonly maxHeartbeatConcurrency?: number;
  readonly maxAudioConcurrency?: number;
  readonly maxVideoConcurrency?: number;
  readonly preemptActiveVideo?: boolean;
  readonly blockVideoDuringAudioRetry?: boolean;
  readonly defaultRetry?: RetryPolicy;
  readonly clock?: PacerClock;
};

export type EnqueueUploadTaskOptions<T> = {
  readonly lane: UploadPriorityLane;
  readonly id?: string;
  readonly tag?: string;
  readonly seq?: number;
  readonly byteLength?: number;
  /** Actual bytes transferred by this task for bandwidth pacing; defaults to `byteLength`. */
  readonly pacingBytes?: (result: T) => number;
  readonly signal?: AbortSignal;
  readonly retry?: RetryPolicy;
  readonly run: (signal: AbortSignal, attempt: number) => Promise<T>;
};

export type UploadTaskHandle<T> = {
  readonly id: string;
  readonly lane: UploadPriorityLane;
  readonly seq: number;
  readonly promise: Promise<T>;
  readonly cancel: (reason?: string) => void;
};

export type UploadPacerSnapshot = {
  readonly online: boolean;
  readonly paused: boolean;
  readonly queued: Readonly<Record<UploadPriorityLane, number>>;
  readonly active: Readonly<Record<UploadPriorityLane, number>>;
  readonly waitingRetry: Readonly<Record<UploadPriorityLane, number>>;
  readonly completed: Readonly<Record<UploadPriorityLane, number>>;
  readonly failed: Readonly<Record<UploadPriorityLane, number>>;
  readonly cancelled: Readonly<Record<UploadPriorityLane, number>>;
  readonly queuedVideoBytes: number;
  readonly activeVideoBytes: number;
  readonly audioProtected: boolean;
  readonly videoPausedReason: VideoPausedReason | null;
  readonly videoBudgetBps: number | null;
  readonly videoBudgetMultiplier: number;
  readonly offlineNotice: string | null;
};

export type PacerListener = (snapshot: UploadPacerSnapshot) => void;

export type VideoUploadPartSlice = {
  readonly partNumber: number;
  readonly offsetBytes: number;
  readonly byteLength: number;
};

export class VideoUploadCancelledError extends Error {
  readonly taskId: string;
  readonly lane: UploadPriorityLane;

  constructor(taskId: string, lane: UploadPriorityLane, reason?: string) {
    super(
      reason
        ? `Upload cancelled (${taskId}): ${reason}`
        : `Upload cancelled (${taskId})`,
    );
    this.name = "VideoUploadCancelledError";
    this.taskId = taskId;
    this.lane = lane;
  }
}

export class NonRetryableUploadError extends Error {
  readonly causeError: unknown;

  constructor(message: string, causeError?: unknown) {
    super(message);
    this.name = "NonRetryableUploadError";
    this.causeError = causeError;
  }
}

/**
 * Splits a durable byte range into 1-based S3/R2 multipart slices of up to
 * `VIDEO_UPLOAD_PART_BYTES` (16 MiB).
 */
export function planMultipartUploadParts(
  totalBytes: number,
  partSizeBytes: number = VIDEO_UPLOAD_PART_BYTES,
): readonly VideoUploadPartSlice[] {
  if (!Number.isFinite(totalBytes) || totalBytes < 0) {
    throw new RangeError(`totalBytes must be >= 0 (got ${String(totalBytes)})`);
  }
  if (!Number.isFinite(partSizeBytes) || partSizeBytes <= 0) {
    throw new RangeError(
      `partSizeBytes must be > 0 (got ${String(partSizeBytes)})`,
    );
  }
  const total = Math.floor(totalBytes);
  const partSize = Math.floor(partSizeBytes);
  if (total === 0) return [];

  const slices: VideoUploadPartSlice[] = [];
  let offset = 0;
  let partNumber = 1;
  while (offset < total) {
    const remaining = total - offset;
    const len = Math.min(partSize, remaining);
    slices.push({
      partNumber,
      offsetBytes: offset,
      byteLength: len,
    });
    offset += len;
    partNumber += 1;
  }
  return slices;
}
