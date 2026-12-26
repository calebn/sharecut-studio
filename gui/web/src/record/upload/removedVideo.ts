/**
 * The video half of a removed guest's send (#6521): the segments on this device,
 * each whole or cut to the leading fragments recorded before the removal. The
 * device files and their sidecars are only read. A cut lives in memory, so a
 * sidecar always describes its whole file.
 */
import { KEEPER_OPFS_ROOT, opfsDirHandle } from "../keeper/opfsPath";
import {
  openSegmentFileSource,
  videoSegmentFileName,
  videoSegmentLockName,
} from "../keeper/videoKeeperWriterHelpers";
import {
  readVideoSegmentRecord,
  type SegmentFacts,
  type SegmentIdentity,
  type VideoSegmentRecord,
} from "../keeper/videoSegmentRecord";
import {
  fileIn,
  names,
  orMissing,
  SEGMENT_FILE,
  wholeFragments,
} from "../keeper/videoSegmentResume";
import { isDiscardedCode, videoSendKey } from "../keeper/videoSendQueue";
import type { RecordUploadStatus } from "./transport";
import {
  type GuestVideoUploader,
  type SegmentUpload,
  type UploadSource,
  VideoUploadFaultError,
} from "./videoSegmentUpload";

type Grant = NonNullable<RecordUploadStatus["removed_send"]>;
type GrantedTake = Grant["takes"][number];

const CLOCK_LAG_MARGIN_SEC = 0.5;

/**
 * Follows one take's segments in order and answers the pause each one's
 * recording clock ran through unheard. A segment that starts where the last one
 * ended is still on that clock.
 */
function followRecordingClock(pauses: GrantedTake["pauses"]) {
  const marginMs = CLOCK_LAG_MARGIN_SEC * 1000;
  let lastEndMs = -Infinity;
  let lastMissedAtMs: number | null = null;
  return (startSec: number, durationSec: number): number | null => {
    const startMs = startSec * 1000;
    const endMs = startMs + durationSec * 1000;
    const inherited =
      Math.abs(startMs - lastEndMs) <= marginMs ? lastMissedAtMs : null;
    const inside = pauses.find(
      (pause) => pause.at_ms > startMs + 1 && pause.at_ms < endMs - marginMs,
    );
    lastEndMs = endMs;
    lastMissedAtMs = inherited ?? inside?.at_ms ?? null;
    return lastMissedAtMs;
  };
}

export type RemovedVideoPlan = {
  send: UploadSource[];
  /** Segments the host already holds whole. */
  held: string[];
  /** Segments of `send` that go whole. */
  whole: ReadonlySet<string>;
  /** Segments with video from before the removal that will not be sent. */
  unsent: number;
  /** The end of some segment from before the removal is left out. */
  cutShort: boolean;
  /** The last take with video on this device, or -1. */
  lastTakeIndex: number;
};

export type RemovedVideo = {
  plan(
    sessionId: string,
    grant: Pick<Grant, "takes" | "discarded_takes">,
    signal: AbortSignal,
  ): Promise<RemovedVideoPlan>;
  /** False when the host will not take it. Throws when it is worth retrying. */
  send(
    source: UploadSource,
    signal: AbortSignal,
    onStored: (bytes: number) => void,
  ): Promise<boolean>;
};

type Verdict =
  | { kind: "nothing" | "held" | "unsent" | "cut" }
  | {
      kind: "send";
      segment: SegmentIdentity & SegmentFacts;
      leftBehind: "nothing" | "unsent" | "cut";
    };

async function ownRecord(
  dir: FileSystemDirectoryHandle,
  take: number,
  segment: number,
): Promise<VideoSegmentRecord | null> {
  const stored = await readVideoSegmentRecord(dir, segment);
  return stored.kind === "record" && stored.record.take === take
    ? stored.record
    : null;
}

/** An open record's facts come from its file, once nothing is writing it. */
async function segmentFacts(
  record: VideoSegmentRecord,
  file: File | null,
  locked: boolean,
  signal: AbortSignal,
): Promise<SegmentFacts | null> {
  if (record.state !== "open") {
    const { bytes, durationSec, sha256 } = record;
    return { bytes, durationSec, sha256 };
  }
  return locked && file ? wholeFragments(file, signal) : null;
}

async function judge(args: {
  record: VideoSegmentRecord | null;
  facts: SegmentFacts | null;
  file: File;
  granted: GrantedTake | undefined;
  missedAtMs: number | null;
  signal: AbortSignal;
}): Promise<Verdict> {
  const { record, facts, file, granted, missedAtMs, signal } = args;
  if (record?.state === "sent") {
    return { kind: record.unplaced ? "unsent" : "held" };
  }
  if (record?.state === "stopped" && isDiscardedCode(record.code)) {
    return { kind: "nothing" };
  }
  if (!granted || !record || record.state === "stopped") {
    return { kind: "unsent" };
  }
  if (!facts || file.size < facts.bytes) return { kind: "unsent" };

  const { v, take, segment, rung, startSec } = record;
  const missedPause = missedAtMs !== null;
  const cutSec = Math.min(granted.limit_ms, missedAtMs ?? Infinity) / 1000;
  const maxSec = cutSec - CLOCK_LAG_MARGIN_SEC - startSec;
  const recorderHadStopped = !granted.cut_running && !missedPause;
  const wholeSec = recorderHadStopped ? cutSec - startSec : maxSec;
  const identity = { v, take, segment, rung, startSec };
  if (facts.durationSec <= wholeSec) {
    return {
      kind: "send",
      segment: { ...identity, ...facts },
      leftBehind: "nothing",
    };
  }
  if (startSec >= cutSec) return { kind: missedPause ? "unsent" : "nothing" };
  const leftBehind = missedPause ? "unsent" : "cut";
  const prefix = await wholeFragments(
    file.slice(0, facts.bytes),
    signal,
    maxSec,
  );
  return prefix
    ? { kind: "send", segment: { ...identity, ...prefix }, leftBehind }
    : { kind: leftBehind };
}

export function createRemovedVideo(deps: {
  participantId: string;
  uploader: Pick<NonNullable<GuestVideoUploader>, "handler">;
  openRoot: () => Promise<FileSystemDirectoryHandle | null>;
  locks: LockManager | null;
}): RemovedVideo {
  const { participantId, uploader, openRoot, locks } = deps;
  const uploadsAcrossPasses = new Map<string, SegmentUpload>();

  return {
    async plan(sessionId, grant, signal) {
      const send: UploadSource[] = [];
      const held: string[] = [];
      const whole = new Set<string>();
      let unsent = 0;
      let cutShort = false;
      let lastTakeIndex = -1;
      const countUnreadableAsUnsent = () => {
        signal.throwIfAborted();
        unsent += 1;
      };

      const planSegment = async (
        dir: FileSystemDirectoryHandle,
        take: number,
        segment: number,
        locked: boolean,
        granted: GrantedTake | undefined,
        recordingClock: ReturnType<typeof followRecordingClock>,
      ) => {
        const file = await fileIn(dir, videoSegmentFileName(segment));
        if (file?.size) lastTakeIndex = Math.max(lastTakeIndex, take);
        if (grant.discarded_takes.includes(take)) return;
        const record = await ownRecord(dir, take, segment);
        const facts =
          record && (await segmentFacts(record, file, locked, signal));
        const missedAtMs =
          record && facts
            ? recordingClock(record.startSec, facts.durationSec)
            : null;
        if (!file?.size) return;
        const verdict = await judge({
          record,
          facts,
          file,
          granted,
          missedAtMs,
          signal,
        });
        const key = videoSendKey(take, segment);
        const leftBehind =
          verdict.kind === "send" ? verdict.leftBehind : verdict.kind;
        if (leftBehind === "unsent") unsent += 1;
        if (leftBehind === "cut") cutShort = true;
        if (verdict.kind === "held") held.push(key);
        if (verdict.kind !== "send") return;
        const source = await openSegmentFileSource(
          async () => dir,
          verdict.segment,
          signal,
        );
        if (!source) {
          unsent += 1;
          return;
        }
        send.push(source);
        if (verdict.leftBehind === "nothing") whole.add(key);
      };

      const planTake = async (
        session: FileSystemDirectoryHandle,
        take: number,
      ) => {
        const dir = await orMissing(
          opfsDirHandle(session, [String(take), participantId], false),
        );
        if (!dir) return;
        const granted = grant.takes.find((entry) => entry.take_index === take);
        const recordingClock = followRecordingClock(granted?.pauses ?? []);
        for (const segment of await names(dir, SEGMENT_FILE)) {
          signal.throwIfAborted();
          const read = (locked: boolean) =>
            planSegment(dir, take, segment, locked, granted, recordingClock);
          await (locks
            ? locks.request(
                videoSegmentLockName(sessionId, take, participantId, segment),
                { mode: "shared", signal },
                () => read(true),
              )
            : read(false)
          ).catch(countUnreadableAsUnsent);
        }
      };

      try {
        const root = await openRoot();
        const session =
          root &&
          (await orMissing(
            opfsDirHandle(root, [KEEPER_OPFS_ROOT, sessionId], false),
          ));
        if (session) {
          for (const take of await names(session, /^\d+$/)) {
            await planTake(session, take).catch(countUnreadableAsUnsent);
          }
        }
      } catch {
        countUnreadableAsUnsent();
      }
      return { send, held, whole, unsent, cutShort, lastTakeIndex };
    },

    async send(source, signal, onStored) {
      const { take, segment, sha256 } = source.segment;
      const key = `${videoSendKey(take, segment)}:${sha256}`;
      const upload = uploadsAcrossPasses.get(key) ?? uploader.handler(source);
      uploadsAcrossPasses.set(key, upload);
      try {
        while ((await upload.step(signal)) !== "done") {
          onStored(upload.storedBytes());
        }
      } catch (error) {
        if (
          error instanceof VideoUploadFaultError &&
          error.fault.kind !== "retry"
        ) {
          return false;
        }
        throw error;
      }
      onStored(upload.storedBytes());
      return true;
    },
  };
}
