import type { VideoSegmentStatus } from "../../types/api.generated";
import {
  type GuestVideoUploader,
  type HoldReason,
  type UploadSource,
  VideoUploadFaultError,
} from "../upload/videoSegmentUpload";
import {
  createSegmentUploadJob,
  type SegmentOutcomeRecord,
  type SegmentStep,
  type SegmentUploadJob,
  scheduleSegmentUploadStep,
} from "./videoKeeperWriterHelpers";
import {
  hostHolds,
  hostKeeps,
  type ReclaimOutcome,
} from "./videoSegmentReclaim";
import type { SegmentFacts } from "./videoSegmentRecord";
import {
  type UploadTaskHandle,
  VIDEO_UPLOAD_PART_BYTES,
  type VideoUploadPacer,
} from "./videoUploadPacer";

const FAULTS_READ_AS_HELD = 5;
export const UNREADABLE_VIDEO = "unreadable";

export type SendSegment = {
  readonly key: string;
  readonly take: number;
  readonly segment: number;
  readonly durable: boolean;
};

type DeviceCopy = "held" | "removed" | "fixed";

/**
 * What the host last said of a part whose copy was removed before it was on the
 * timeline: it holds it, its take was discarded, or it can't use it any more.
 */
export type FreedAtHost = "has" | "discarded" | "lost";

export type SendEntry = SendSegment &
  (
    | {
        readonly state: "open";
        readonly durableBytes?: number;
        readonly storedBytes?: number;
        readonly reason?: HoldReason | null;
      }
    | ({
        readonly state: "queued" | "held";
        readonly storedBytes: number;
        readonly reason: HoldReason | null;
      } & SegmentFacts)
    | ({
        readonly state: "sent";
        readonly landed: boolean;
        readonly kept: boolean;
        readonly device: DeviceCopy;
        readonly unplaced?: boolean;
        readonly host?: FreedAtHost;
      } & SegmentFacts)
    | { readonly state: "stopped"; readonly code: string }
  );

export type SendBacking = {
  readonly source: UploadSource | null;
  readonly record: SegmentOutcomeRecord | null;
  readonly signal: AbortSignal;
  readonly inFlightReads: Set<Promise<unknown>> | null;
};

export function videoSendKey(take: number, segment: number): string {
  return `${String(take)}:${String(segment)}`;
}

function segmentOf(entry: SendSegment): SendSegment {
  const { key, take, segment, durable } = entry;
  return { key, take, segment, durable };
}

function factsOf(facts: SegmentFacts): SegmentFacts {
  const { bytes, durationSec, sha256 } = facts;
  return { bytes, durationSec, sha256 };
}

export function isDiscardedCode(code: string): boolean {
  return code === "discarded" || code === "take_discarded";
}

export function offersCopy(entry: SendEntry): boolean {
  return (
    entry.state === "queued" ||
    entry.state === "held" ||
    (entry.state === "sent" && entry.unplaced === true) ||
    (entry.state === "stopped" && !isDiscardedCode(entry.code))
  );
}

/**
 * How much still has to go of each take that this page has video of, in whole
 * segments: 0 for a take that needs no more sending, null for one that is being
 * recorded.
 */
export function videoLeftToSend(
  entries: readonly SendEntry[],
): ReadonlyMap<number, number | null> {
  const left = new Map<number, number | null>();
  for (const entry of entries) {
    const before = left.get(entry.take);
    const waits = entry.state === "queued" || entry.state === "held";
    left.set(
      entry.take,
      before === null || entry.state === "open"
        ? null
        : (before ?? 0) + (waits ? entry.bytes : 0),
    );
  }
  return left;
}

type SentEntry = SendEntry & { readonly state: "sent" };

const oldestFirst = (a: SendSegment, b: SendSegment): number =>
  a.take - b.take || a.segment - b.segment;

const rowFor = (
  rows: readonly VideoSegmentStatus[],
  key: string,
): VideoSegmentStatus | undefined =>
  rows.find((row) => videoSendKey(row.take_index, row.segment_index) === key);

function freedAtHost(
  row: VideoSegmentStatus | undefined,
  facts: SegmentFacts,
): FreedAtHost {
  if (hostHolds(row, facts) || hostKeeps(row, facts)) return "has";
  return row?.state === "discarded" ? "discarded" : "lost";
}

const AFTER_RECLAIM: Record<ReclaimOutcome, DeviceCopy> = {
  removed: "removed",
  gone: "removed",
  fixed: "fixed",
  later: "held",
};

export function createVideoSendQueue(deps: {
  readonly pacer: () => VideoUploadPacer | null;
  readonly uploader: () => GuestVideoUploader;
  readonly onChange: () => void;
}) {
  const entries = new Map<string, SendEntry>();
  const backings = new Map<string, SendBacking>();
  const jobs = new Map<string, SegmentUploadJob>();
  const faults = new Map<string, number>();
  const failed = new Map<string, SegmentUploadJob>();
  const tasks = new Set<UploadTaskHandle<void>>();
  let generation = 0;

  const put = (entry: SendEntry): void => {
    entries.set(entry.key, entry);
    deps.onChange();
  };

  const reclaimable = (): SentEntry[] =>
    [...entries.values()].filter(
      (entry): entry is SentEntry =>
        entry.state === "sent" && entry.kept && entry.device === "held",
    );

  const stopEntry = (entry: SendEntry, code: string): void => {
    put({ ...segmentOf(entry), state: "stopped", code });
  };

  const unsentEntry = (key: string) => {
    const entry = entries.get(key);
    return entry?.state === "queued" || entry?.state === "held" ? entry : null;
  };

  const onStep = (job: SegmentUploadJob, step: SegmentStep): void => {
    const raw = entries.get(job.key);
    if (!raw) return;
    const storedBytes = job.upload.storedBytes();
    if (raw.state === "open") {
      if (step === "more") {
        faults.delete(job.key);
        put({ ...raw, storedBytes, reason: null });
        return;
      }
      if (step === "wait") {
        if ((raw.storedBytes ?? 0) !== storedBytes) {
          put({ ...raw, storedBytes });
        }
        return;
      }
      const { fault } = step;
      if (fault.kind === "stop") return;
      if (fault.kind === "hold") {
        put({ ...raw, storedBytes, reason: fault.reason });
        return;
      }
      const count = (faults.get(job.key) ?? 0) + 1;
      faults.set(job.key, count);
      if (count >= FAULTS_READ_AS_HELD) {
        put({ ...raw, storedBytes, reason: "other" });
      } else if ((raw.storedBytes ?? 0) !== storedBytes) {
        put({ ...raw, storedBytes });
      }
      return;
    }
    const entry = unsentEntry(job.key);
    if (!entry) return;
    if (step === "more") {
      faults.delete(job.key);
      put({ ...entry, state: "queued", reason: null, storedBytes });
      return;
    }
    if (step === "wait") {
      if (entry.storedBytes !== storedBytes) {
        put({ ...entry, storedBytes });
      }
      return;
    }
    const { fault } = step;
    if (fault.kind === "stop") return;
    if (fault.kind === "hold") {
      put({ ...entry, state: "held", reason: fault.reason, storedBytes });
      return;
    }
    const count = (faults.get(job.key) ?? 0) + 1;
    faults.set(job.key, count);
    if (entry.state === "queued" && count >= FAULTS_READ_AS_HELD) {
      put({ ...entry, state: "held", reason: "other", storedBytes });
    } else if (entry.storedBytes !== storedBytes) {
      put({ ...entry, storedBytes });
    }
  };

  const schedule = (job: SegmentUploadJob): void => {
    const pacer = deps.pacer();
    if (!pacer) return;
    const startedIn = generation;
    const isActive = () => generation === startedIn;
    scheduleSegmentUploadStep({
      job,
      pacer,
      isActive,
      activeTasks: tasks,
      onStep: (stepped, step) => {
        if (isActive()) onStep(stepped, step);
      },
      onSuccess: (key) => {
        jobs.delete(key);
        const entry = unsentEntry(key);
        if (!entry) return;
        faults.delete(key);
        const canDelete = backings.get(key)?.record && navigator.locks;
        put({
          ...segmentOf(entry),
          ...factsOf(entry),
          state: "sent",
          landed: false,
          kept: false,
          device: canDelete ? "held" : "fixed",
        });
      },
      onFailure: (failedJob, error) => {
        const entry = entries.get(failedJob.key);
        if (
          !entry ||
          (entry.state !== "open" &&
            entry.state !== "queued" &&
            entry.state !== "held")
        ) {
          return;
        }
        if (
          failedJob.stopped &&
          error instanceof VideoUploadFaultError &&
          error.fault.kind === "stop"
        ) {
          jobs.delete(failedJob.key);
          stopEntry(entry, error.fault.code);
          return;
        }
        failed.set(failedJob.key, failedJob);
        if (entry.state === "open") {
          put({
            ...entry,
            storedBytes: failedJob.upload.storedBytes(),
            reason: "other",
          });
          return;
        }
        put({ ...entry, state: "held", reason: "other" });
      },
    });
  };

  const enqueue = (
    segment: SendSegment,
    backing: SendBacking,
    source: UploadSource,
  ): void => {
    const uploader = deps.uploader();
    if (!uploader) return;
    backings.set(segment.key, backing);
    faults.delete(segment.key);
    put({
      ...segment,
      ...factsOf(source.segment),
      state: "queued",
      storedBytes: 0,
      reason: null,
    });
    const job = createSegmentUploadJob({
      source,
      record: backing.record,
      signal: backing.signal,
      handler: uploader.handler,
      inFlightReads: backing.inFlightReads,
    });
    jobs.set(segment.key, job);
    schedule(job);
  };

  const resend = async (
    entry: SendEntry & { readonly state: "sent" },
  ): Promise<void> => {
    const backing = backings.get(entry.key);
    if (!backing) return;
    const startedIn = generation;
    const unchanged = () =>
      generation === startedIn &&
      !backing.signal.aborted &&
      entries.get(entry.key) === entry;
    await backing.record?.sealed();
    if (!unchanged()) return;
    const source = backing.record
      ? await backing.record.reopen(backing.signal).catch(() => null)
      : backing.source;
    if (!unchanged()) return;
    if (!source) {
      stopEntry(entry, UNREADABLE_VIDEO);
      return;
    }
    enqueue(segmentOf(entry), { ...backing, inFlightReads: null }, source);
  };

  /**
   * Removes one device copy if the host still says, asked again just before,
   * that it has these bytes. `settles` picks which outcomes the entry takes on.
   */
  const removeCopy = async (
    entry: SentEntry,
    holds: typeof hostKeeps,
    given: {
      readonly rows: () => Promise<readonly VideoSegmentStatus[]>;
      readonly mayRun: () => boolean;
      readonly signal: AbortSignal;
    },
    settles: (outcome: ReclaimOutcome) => boolean,
  ): Promise<boolean> => {
    const record = backings.get(entry.key)?.record;
    if (!record) return false;
    const current = (): SentEntry | null => {
      const now = entries.get(entry.key);
      return now?.state === "sent" && now.sha256 === entry.sha256 ? now : null;
    };
    const outcome = await record.reclaim({
      confirm: async () => holds(rowFor(await given.rows(), entry.key), entry),
      mayRun: () => given.mayRun() && current() !== null,
      signal: given.signal,
      ...(holds === hostHolds ? { freeing: true } : {}),
    });
    const now = current();
    if (!now || !settles(outcome)) return false;
    const device = AFTER_RECLAIM[outcome];
    // What is gone from the device is no longer "still on this device".
    const unplaced = device === "removed" ? false : now.unplaced;
    put({
      ...now,
      device,
      unplaced,
      ...(holds === hostHolds && device === "removed"
        ? { host: "has" as const }
        : {}),
    });
    return device === "removed";
  };

  return {
    opened(
      take: number,
      segment: number,
      durable: boolean,
      backing?: SendBacking,
    ): void {
      const key = videoSendKey(take, segment);
      const existing = entries.get(key);
      if (backing && (!existing || existing.state === "open")) {
        backings.set(key, backing);
      }
      if (existing) return;
      put({ key, take, segment, durable, state: "open" });
    },

    durable(
      take: number,
      segment: number,
      durableBytes: number,
      _durableDurationSec?: number,
    ): void {
      const key = videoSendKey(take, segment);
      const entry = entries.get(key);
      if (!entry || entry.state !== "open") return;
      const storedBytes = entry.storedBytes ?? 0;
      if (entry.durableBytes !== durableBytes) {
        put({ ...entry, durableBytes });
      }
      const uploadableBytes =
        Math.floor(durableBytes / VIDEO_UPLOAD_PART_BYTES) *
        VIDEO_UPLOAD_PART_BYTES;
      if (uploadableBytes <= storedBytes) return;
      const backing = backings.get(key);
      if (!backing?.source || backing.signal.aborted) return;
      const existingJob = jobs.get(key);
      if (existingJob) {
        existingJob.byteLength = uploadableBytes;
        if (existingJob.active) {
          existingJob.wakeRequested = true;
        } else if (existingJob.waiting) {
          schedule(existingJob);
        }
        return;
      }
      const uploader = deps.uploader();
      if (!uploader) return;
      const job = createSegmentUploadJob({
        source: backing.source,
        record: null,
        signal: backing.signal,
        handler: uploader.handler,
        inFlightReads: backing.inFlightReads,
      });
      job.byteLength = uploadableBytes;
      jobs.set(key, job);
      schedule(job);
    },

    runtimeStopped(keys: ReadonlySet<string>, lost = false): boolean {
      let left = false;
      for (const key of keys) {
        const entry = entries.get(key);
        if (entry?.state !== "open") continue;
        const job = jobs.get(key);
        if (job) {
          jobs.delete(key);
          failed.delete(key);
          faults.delete(key);
          job.currentTask?.cancel("runtime-stopped");
          job.release();
        }
        backings.delete(key);
        left = true;
        if (lost) stopEntry(entry, UNREADABLE_VIDEO);
        else entries.delete(key);
      }
      if (left) deps.onChange();
      return left;
    },

    add(
      source: UploadSource,
      record: SegmentOutcomeRecord | null,
      signal: AbortSignal,
      inFlightReads: Set<Promise<unknown>> | null = null,
    ): void {
      if (signal.aborted) return;
      const { take, segment } = source.segment;
      const key = videoSendKey(take, segment);
      const known = entries.get(key);
      if (known?.state === "stopped" && known.code !== UNREADABLE_VIDEO) {
        void record?.stopped(known.code);
        return;
      }
      const replaceable =
        known?.state === "open" ||
        (known?.state === "stopped" && known.code === UNREADABLE_VIDEO);
      if (known && !replaceable) return;
      const existingJob = known?.state === "open" ? jobs.get(key) : undefined;
      if (known?.state === "open" && existingJob) {
        backings.set(key, { source, record, signal, inFlightReads });
        existingJob.record = record;
        existingJob.byteLength = source.segment.bytes;
        const storedBytes = Math.min(
          source.segment.bytes,
          Math.max(known.storedBytes ?? 0, existingJob.upload.storedBytes()),
        );
        const heldReason = known.reason ?? null;
        if (failed.has(key)) {
          put({
            ...segmentOf(known),
            ...factsOf(source.segment),
            state: "held",
            storedBytes,
            reason: heldReason ?? "other",
          });
          return;
        }
        put({
          ...segmentOf(known),
          ...factsOf(source.segment),
          state: heldReason ? "held" : "queued",
          storedBytes,
          reason: heldReason,
        });
        if (existingJob.active) {
          existingJob.wakeRequested = true;
        } else if (existingJob.waiting) {
          schedule(existingJob);
        }
        return;
      }
      enqueue(
        { key, take, segment, durable: source.durable },
        { source, record, signal, inFlightReads },
        source,
      );
    },

    settle(entry: SendEntry, backing?: SendBacking): boolean {
      const known = entries.get(entry.key);
      if (known && (known.state !== "open" || entry.state === "open")) {
        return false;
      }
      if (backing) backings.set(entry.key, backing);
      put(entry);
      return true;
    },

    has: (key: string): boolean => entries.has(key),

    retry(): void {
      deps.uploader()?.retryNow();
      const jobs = [...failed.values()];
      failed.clear();
      for (const job of jobs) schedule(job);
      deps.pacer()?.wakeRetries("video-segment");
    },

    async reconcile(
      rows: readonly VideoSegmentStatus[],
      before: readonly SendEntry[],
    ): Promise<void> {
      const byKey = new Map(
        rows.map((row) => [
          videoSendKey(row.take_index, row.segment_index),
          row,
        ]),
      );
      for (const entry of before) {
        if (entry.state !== "sent") continue;
        if (entries.get(entry.key) !== entry) continue;
        const row = byKey.get(entry.key);
        const freed = entry.device === "removed";
        const freedForRoom =
          freed && (!entry.landed || entry.host !== undefined);
        const host = freedForRoom ? freedAtHost(row, entry) : entry.host;
        if (row?.file_sha256 !== entry.sha256) {
          if (host !== entry.host) put({ ...entry, host, kept: false });
          continue;
        }
        const landed = entry.landed || row.state === "landed";
        const kept = hostKeeps(row, entry);
        const wasUnplaced = entry.unplaced === true;
        const unplaced =
          !landed && !freed && (wasUnplaced || row.state === "land_failed");
        if (unplaced !== wasUnplaced) {
          await backings.get(entry.key)?.record?.unplaced(unplaced);
          if (entries.get(entry.key) !== entry) continue;
        }
        if (
          landed !== entry.landed ||
          kept !== entry.kept ||
          unplaced !== wasUnplaced ||
          host !== entry.host
        ) {
          put({ ...entry, landed, kept, unplaced, host });
        }
        // A freed part is never sent again: there is no copy left to send.
        if (landed || freed) continue;
        if (row.state === "refused" || row.state === "discarded") {
          await backings.get(entry.key)?.record?.stopped(row.state);
          if (entries.get(entry.key) === entry) stopEntry(entry, row.state);
        } else if (row.state === "failed") {
          await resend(entry);
        }
      }
    },

    entries: (): readonly SendEntry[] => [...entries.values()],

    reclaimable,

    async reclaim(
      key: string,
      given: {
        readonly rows: () => Promise<readonly VideoSegmentStatus[]>;
        readonly mayRun: () => boolean;
        readonly signal: AbortSignal;
      },
    ): Promise<void> {
      const entry = reclaimable().find((candidate) => candidate.key === key);
      if (entry) await removeCopy(entry, hostKeeps, given, () => true);
    },

    /**
     * For a device with no room left: removes the oldest copy that the host
     * holds and checked, on the timeline or not. False when there is none, or
     * when the host didn't answer. A copy that can't be freed now stays as it was.
     */
    async freeOldest(given: {
      readonly rows: () => Promise<readonly VideoSegmentStatus[]>;
      readonly signal: AbortSignal;
    }): Promise<boolean> {
      const sent = [...entries.values()]
        .filter(
          (entry): entry is SentEntry =>
            entry.state === "sent" && entry.device === "held",
        )
        .sort(oldestFirst);
      if (sent.length === 0) return false;
      let unanswered = false;
      const ask = async () => {
        try {
          return await given.rows();
        } catch (error) {
          unanswered = true;
          throw error;
        }
      };
      const rows = await ask();
      for (const entry of sent) {
        if (given.signal.aborted) return false;
        if (!hostHolds(rowFor(rows, entry.key), entry)) continue;
        const freed = await removeCopy(
          entry,
          hostHolds,
          { rows: ask, signal: given.signal, mayRun: () => true },
          (outcome) => outcome === "removed" || outcome === "gone",
        );
        if (freed) return true;
        // The next would be asked about in vain too, while the write waits.
        if (unanswered) return false;
      }
      return false;
    },

    reset(): void {
      generation += 1;
      for (const task of tasks) task.cancel("retired");
      tasks.clear();
      for (const job of jobs.values()) job.release();
      jobs.clear();
      entries.clear();
      backings.clear();
      faults.clear();
      failed.clear();
      deps.onChange();
    },
  };
}

export type VideoSendQueue = ReturnType<typeof createVideoSendQueue>;
