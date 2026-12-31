import { createFmp4Splitter } from "./fmp4";
import { KEEPER_OPFS_ROOT, opfsDirHandle } from "./opfsPath";
import { keeperDirPrefix } from "./store";
import { sharedVideoFiles } from "./videoFiles";
import {
  createSegmentOutcomeRecord,
  openSegmentFileSource,
  videoSegmentFileName,
  videoSegmentLockName,
} from "./videoKeeperWriterHelpers";
import {
  createOpfsVideoStorageBackend,
  createVideoOpfsWriter,
} from "./videoOpfsWriter";
import {
  createSegmentRecorder,
  readVideoSegmentRecord,
  type SegmentFacts,
  type SegmentIdentity,
  type VideoSegmentRecord,
} from "./videoSegmentRecord";
import {
  type SendSegment,
  UNREADABLE_VIDEO,
  type VideoSendQueue,
  videoSendKey,
} from "./videoSendQueue";
import { VIDEO_UPLOAD_PART_BYTES } from "./videoUploadPacer";

export type ResumeVideoDeps = {
  readonly root: FileSystemDirectoryHandle;
  readonly sessionId: string;
  readonly participantId: string;
  readonly queue: Pick<
    VideoSendQueue,
    "has" | "add" | "settle" | "runtimeStopped"
  >;
  readonly locks: LockManager | null;
  readonly signal: AbortSignal;
  /** How much the room asked for of a recording of a take, from where to how long. */
  readonly askedForSec?: AskedForSec;
};

export type AskedForSec = (
  take: number,
  startSec: number,
  lengthSec: number,
) => number;

export const SEGMENT_FILE = /^video-(\d+)\.(?:mp4|json)$/;

export const isNamed = (error: unknown, name: string): boolean =>
  error instanceof DOMException && error.name === name;

export async function orMissing<T>(work: Promise<T>): Promise<T | null> {
  try {
    return await work;
  } catch (error) {
    if (isNamed(error, "NotFoundError")) return null;
    throw error;
  }
}

export async function names(
  dir: FileSystemDirectoryHandle,
  pattern: RegExp,
): Promise<number[]> {
  const found = new Set<number>();
  for await (const [name] of dir.entries()) {
    const match = pattern.exec(name);
    if (match) found.add(Number(match[1] ?? match[0]));
  }
  return [...found].sort((a, b) => a - b);
}

export async function fileIn(
  dir: FileSystemDirectoryHandle,
  name: string,
): Promise<File | null> {
  const handle = await orMissing(dir.getFileHandle(name));
  return handle ? handle.getFile() : null;
}

/**
 * The header and the leading whole fragments that end by `maxSec` of media and
 * begin before `overSec`, as a prefix of the file. Null when not one fragment does.
 */
export async function wholeFragments(
  file: Blob,
  signal: AbortSignal,
  maxSec = Number.POSITIVE_INFINITY,
  overSec = Number.POSITIVE_INFINITY,
): Promise<SegmentFacts | null> {
  const split = createFmp4Splitter();
  let bytes = 0;
  let durationSec = 0;
  let firstStartSec: number | null = null;
  let past = false;
  for (let at = 0; !past && at < file.size; at += VIDEO_UPLOAD_PART_BYTES) {
    const slice = file.slice(at, at + VIDEO_UPLOAD_PART_BYTES);
    const chunk = new Uint8Array(await slice.arrayBuffer());
    signal.throwIfAborted();
    for (const fragment of split(chunk)) {
      firstStartSec ??= fragment.startSec;
      const startSec = fragment.startSec - firstStartSec;
      const endSec = startSec + fragment.durationSec;
      past = endSec > maxSec || startSec >= overSec;
      if (past) break;
      if (bytes === 0) bytes = fragment.init.byteLength;
      bytes += fragment.data.byteLength;
      durationSec = endSec;
    }
  }
  if (durationSec <= 0) return null;
  const digest = await sharedVideoFiles().digest(file.slice(0, bytes), () =>
    signal.throwIfAborted(),
  );
  return { bytes, durationSec, sha256: digest };
}

export async function resumeVideoSegments(
  deps: ResumeVideoDeps,
): Promise<boolean> {
  const { root, sessionId, participantId, queue, locks, signal } = deps;

  const resumeOne = async (
    take: number,
    segment: number,
    dir: FileSystemDirectoryHandle,
    recorder: ReturnType<typeof createSegmentRecorder>,
  ): Promise<void> => {
    const key = videoSendKey(take, segment);
    const entry: SendSegment = { key, take, segment, durable: true };
    const openDir = async () => dir;
    const unreadable = () => {
      if (!signal.aborted) {
        queue.settle({ ...entry, state: "stopped", code: UNREADABLE_VIDEO });
      }
    };
    const look = async () => {
      const video = await fileIn(dir, videoSegmentFileName(segment));
      const stored = await readVideoSegmentRecord(dir, segment);
      const record = stored.kind === "record" ? stored.record : null;
      return { video, record: record?.take === take ? record : null };
    };
    const lockName = videoSegmentLockName(
      sessionId,
      take,
      participantId,
      segment,
    );
    const outcomeRecord = (identity: SegmentIdentity, facts: SegmentFacts) =>
      createSegmentOutcomeRecord({
        recorder: () => recorder,
        openDir,
        lockName,
        identity,
        facts,
      });
    const send = async (
      identity: SegmentIdentity,
      facts: SegmentFacts,
    ): Promise<void> => {
      const source = await openSegmentFileSource(
        openDir,
        { ...identity, ...facts },
        signal,
      );
      if (signal.aborted) return;
      if (!source) {
        unreadable();
        return;
      }
      queue.add(source, outcomeRecord(identity, facts), signal);
    };
    const settle = async (
      record: VideoSegmentRecord | null,
      onDisk = true,
    ): Promise<void> => {
      if (!record || record.state === "open") {
        unreadable();
        return;
      }
      const { v, rung, startSec, bytes, durationSec, sha256: digest } = record;
      const identity = { v, take, segment, rung, startSec };
      const facts = { bytes, durationSec, sha256: digest };
      if (record.state === "sealed") {
        await send(identity, facts);
      } else if (record.state === "stopped") {
        queue.settle({ ...entry, state: "stopped", code: record.code });
      } else {
        const device = !onDisk ? "removed" : locks ? "held" : "fixed";
        queue.settle(
          {
            ...entry,
            ...facts,
            state: "sent",
            // A copy removed for room may not be on the timeline; the host says.
            landed: !onDisk && !(record.state === "sent" && record.freed),
            kept: false,
            device,
            ...(onDisk && record.state === "sent" && record.unplaced
              ? { unplaced: true }
              : {}),
          },
          {
            source: null,
            record: outcomeRecord(identity, facts),
            signal,
            inFlightReads: null,
          },
        );
      }
    };
    /** A copy longer than what is sent would never be freed. */
    const cutTo = (bytes: number) =>
      createVideoOpfsWriter(
        createOpfsVideoStorageBackend({
          sessionId,
          takeIndex: take,
          participantId,
          root,
        }),
      ).recoverDurableSegment(segment, bytes);
    const salvage = async (manager: LockManager): Promise<void> => {
      const apply = await manager.request(lockName, { signal }, async () => {
        const { video, record } = await look();
        signal.throwIfAborted();
        const nothing = async () => {
          queue.runtimeStopped(new Set([key]));
        };
        if (!video?.size) return nothing;
        if (record?.state !== "open") return () => settle(record);
        let facts = await wholeFragments(video, signal);
        const length = facts?.durationSec ?? 0;
        const { clockSec = record.startSec, atSec = 0 } = record;
        const asked = deps.askedForSec?.(take, clockSec, atSec + length);
        if (asked !== undefined && asked < atSec + length) {
          // Without `atSec` the start may be ahead of the room's clock: keep the file.
          if (record.atSec === undefined && asked <= 0) {
            return async () => unreadable();
          }
          if (asked <= atSec) {
            await cutTo(0).catch(() => undefined);
            return nothing;
          }
          facts = await wholeFragments(video, signal, undefined, asked - atSec);
        }
        if (!facts) return async () => unreadable();
        if (video.size > facts.bytes) {
          await cutTo(facts.bytes).catch(() => undefined);
        }
        const { v, rung, startSec } = record;
        const identity = { v, take, segment, rung, startSec };
        await recorder.sealed(identity, facts);
        return () => send(identity, facts);
      });
      if (!signal.aborted) await apply();
    };

    const { video, record } = await look();
    if (signal.aborted) return;
    if (!video && record?.state === "sent") {
      await settle(record, false);
      return;
    }
    if (!video?.size) return;
    if (record?.state !== "open") {
      await settle(record);
    } else if (!locks) {
      unreadable();
    } else if (queue.settle({ ...entry, state: "open" })) {
      void salvage(locks).catch(unreadable);
    }
  };

  const resumeTake = async (
    session: FileSystemDirectoryHandle,
    take: number,
  ): Promise<void> => {
    const dir = await orMissing(
      opfsDirHandle(session, [String(take), participantId], false),
    );
    if (!dir) return;
    const recorder = createSegmentRecorder({
      path: keeperDirPrefix(sessionId, take, participantId),
      dir,
    });
    for (const segment of await names(dir, SEGMENT_FILE)) {
      if (signal.aborted) return;
      if (queue.has(videoSendKey(take, segment))) continue;
      await resumeOne(take, segment, dir, recorder).catch(() => {
        if (signal.aborted) return;
        queue.settle({
          key: videoSendKey(take, segment),
          take,
          segment,
          durable: true,
          state: "stopped",
          code: UNREADABLE_VIDEO,
        });
      });
    }
  };

  let complete = true;
  try {
    const session = await orMissing(
      opfsDirHandle(root, [KEEPER_OPFS_ROOT, sessionId], false),
    );
    if (!session) return true;
    for (const take of await names(session, /^\d+$/)) {
      if (signal.aborted) return false;
      await resumeTake(session, take).catch(() => {
        complete = false;
      });
    }
  } catch (error) {
    return isNamed(error, "SecurityError");
  }
  return complete;
}
