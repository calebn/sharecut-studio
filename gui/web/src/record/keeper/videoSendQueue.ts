import type { VideoSegmentStatus } from "../../types/api.generated";
import {
  type GuestVideoUploader,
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
import type { SegmentFacts } from "./videoSegmentRecord";
import type { UploadTaskHandle, VideoUploadPacer } from "./videoUploadPacer";

const FAULTS_READ_AS_HELD = 5;
export const UNREADABLE_VIDEO = "unreadable";

export type SendSegment = {
  readonly key: string;
  readonly take: number;
  readonly segment: number;
  readonly durable: boolean;
};

export type SendEntry = SendSegment &
  (
    | { readonly state: "open" }
    | ({
        readonly state: "queued" | "held";
        readonly storedBytes: number;
        readonly reason: "no_bucket" | "other" | null;
      } & SegmentFacts)
    | ({ readonly state: "sent"; readonly landed: boolean } & SegmentFacts)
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

export function createVideoSendQueue(deps: {
  readonly pacer: () => VideoUploadPacer | null;
  readonly uploader: () => GuestVideoUploader;
  readonly onChange: () => void;
}) {
  const entries = new Map<string, SendEntry>();
  const backings = new Map<string, SendBacking>();
  const faults = new Map<string, number>();
  const failed = new Map<string, SegmentUploadJob>();
  const tasks = new Set<UploadTaskHandle<void>>();
  let generation = 0;

  const put = (entry: SendEntry): void => {
    entries.set(entry.key, entry);
    deps.onChange();
  };

  const stopEntry = (entry: SendEntry, code: string): void => {
    put({ ...segmentOf(entry), state: "stopped", code });
  };

  const unsentEntry = (key: string) => {
    const entry = entries.get(key);
    return entry?.state === "queued" || entry?.state === "held" ? entry : null;
  };

  const onStep = (job: SegmentUploadJob, step: SegmentStep): void => {
    const entry = unsentEntry(job.key);
    if (!entry) return;
    const storedBytes = job.upload.storedBytes();
    if (step === "more") {
      faults.delete(job.key);
      put({ ...entry, state: "queued", reason: null, storedBytes });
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
        const entry = unsentEntry(key);
        if (!entry) return;
        faults.delete(key);
        put({
          ...segmentOf(entry),
          ...factsOf(entry),
          state: "sent",
          landed: false,
        });
      },
      onFailure: (failedJob, error) => {
        const entry = unsentEntry(failedJob.key);
        if (!entry) return;
        if (
          failedJob.stopped &&
          error instanceof VideoUploadFaultError &&
          error.fault.kind === "stop"
        ) {
          stopEntry(entry, error.fault.code);
          return;
        }
        failed.set(failedJob.key, failedJob);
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
    schedule(
      createSegmentUploadJob({
        source,
        record: backing.record,
        signal: backing.signal,
        handler: uploader.handler,
        inFlightReads: backing.inFlightReads,
      }),
    );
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

  return {
    opened(take: number, segment: number, durable: boolean): void {
      const key = videoSendKey(take, segment);
      if (entries.has(key)) return;
      put({ key, take, segment, durable, state: "open" });
    },

    runtimeStopped(keys: ReadonlySet<string>, lost = false): boolean {
      let left = false;
      for (const key of keys) {
        const entry = entries.get(key);
        if (entry?.state !== "open") continue;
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
      const replaceable =
        known?.state === "open" ||
        (known?.state === "stopped" && known.code === UNREADABLE_VIDEO);
      if (known && !replaceable) return;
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
        if (entry.state !== "sent" || entry.landed) continue;
        if (entries.get(entry.key) !== entry) continue;
        const row = byKey.get(entry.key);
        if (row?.file_sha256 !== entry.sha256) continue;
        if (row.state === "landed") {
          put({ ...entry, landed: true });
        } else if (row.state === "refused" || row.state === "discarded") {
          await backings.get(entry.key)?.record?.stopped(row.state);
          if (entries.get(entry.key) === entry) stopEntry(entry, row.state);
        } else if (row.state === "failed") {
          await resend(entry);
        }
      }
    },

    entries: (): readonly SendEntry[] => [...entries.values()],

    reset(): void {
      generation += 1;
      for (const task of tasks) task.cancel("retired");
      tasks.clear();
      entries.clear();
      backings.clear();
      faults.clear();
      failed.clear();
      deps.onChange();
    },
  };
}

export type VideoSendQueue = ReturnType<typeof createVideoSendQueue>;
