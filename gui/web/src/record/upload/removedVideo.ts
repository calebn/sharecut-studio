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

/**
 * Nothing ending this close to the removal is sent: this page's recording clock
 * runs behind the host's, and the host checks the length it measures.
 */
export const REMOVED_VIDEO_MARGIN_SEC = 0.5;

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
      /** Why the file does not go whole. */
      left: "nothing" | "unsent" | "cut";
    };

async function judge(args: {
  dir: FileSystemDirectoryHandle;
  take: number;
  segment: number;
  file: File;
  grant: Pick<Grant, "takes">;
  locked: boolean;
  signal: AbortSignal;
}): Promise<Verdict> {
  const { dir, take, segment, file, grant, locked, signal } = args;
  const stored = await readVideoSegmentRecord(dir, segment);
  const record =
    stored.kind === "record" && stored.record.take === take
      ? stored.record
      : null;
  if (record?.state === "sent") return { kind: "held" };
  if (record?.state === "stopped" && isDiscardedCode(record.code)) {
    return { kind: "nothing" };
  }
  const granted = grant.takes.find((entry) => entry.take_index === take);
  if (!granted || !record || record.state === "stopped") {
    return { kind: "unsent" };
  }
  if (record.state === "open" && !locked) return { kind: "unsent" };
  const facts =
    record.state === "open"
      ? await wholeFragments(file, signal)
      : {
          bytes: record.bytes,
          durationSec: record.durationSec,
          sha256: record.sha256,
        };
  if (!facts || file.size < facts.bytes) return { kind: "unsent" };

  const { v, rung, startSec } = record;
  const startMs = startSec * 1000;
  const endMs = startMs + facts.durationSec * 1000;
  // A page that missed a pause recorded through it, so its file runs well past.
  const missed = granted.pauses.find(
    (pause) =>
      pause.at_ms > startMs + 1 &&
      pause.at_ms < endMs - REMOVED_VIDEO_MARGIN_SEC * 1000,
  );
  const cutSec = Math.min(granted.limit_ms, missed?.at_ms ?? Infinity) / 1000;
  const maxSec = cutSec - REMOVED_VIDEO_MARGIN_SEC - startSec;
  const identity = { v, take, segment, rung, startSec };
  if (facts.durationSec <= maxSec) {
    return {
      kind: "send",
      segment: { ...identity, ...facts },
      left: "nothing",
    };
  }
  if (startSec >= cutSec) return { kind: missed ? "unsent" : "nothing" };
  const left = missed ? "unsent" : "cut";
  const prefix = await wholeFragments(
    file.slice(0, facts.bytes),
    signal,
    maxSec,
  );
  return prefix
    ? { kind: "send", segment: { ...identity, ...prefix }, left }
    : { kind: left };
}

export function createRemovedVideo(deps: {
  participantId: string;
  uploader: Pick<NonNullable<GuestVideoUploader>, "handler">;
  openRoot: () => Promise<FileSystemDirectoryHandle | null>;
  locks: LockManager | null;
}): RemovedVideo {
  const { participantId, uploader, openRoot, locks } = deps;
  // Kept across passes, so a part the host keeps refusing is given up on.
  const uploads = new Map<string, SegmentUpload>();

  return {
    async plan(sessionId, grant, signal) {
      const send: UploadSource[] = [];
      const held: string[] = [];
      const whole = new Set<string>();
      let unsent = 0;
      let cutShort = false;
      let lastTakeIndex = -1;
      // What can't be read counts as unsent, and never holds back the audio.
      const unreadable = () => {
        signal.throwIfAborted();
        unsent += 1;
      };

      const planSegment = async (
        dir: FileSystemDirectoryHandle,
        take: number,
        segment: number,
        locked: boolean,
      ) => {
        const file = await fileIn(dir, videoSegmentFileName(segment));
        if (!file?.size) return;
        lastTakeIndex = Math.max(lastTakeIndex, take);
        if (grant.discarded_takes.includes(take)) return;
        const verdict = await judge({
          dir,
          take,
          segment,
          file,
          grant,
          locked,
          signal,
        });
        const key = videoSendKey(take, segment);
        const left = verdict.kind === "send" ? verdict.left : verdict.kind;
        if (left === "unsent") unsent += 1;
        if (left === "cut") cutShort = true;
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
        if (verdict.left === "nothing") whole.add(key);
      };

      const planTake = async (
        session: FileSystemDirectoryHandle,
        take: number,
      ) => {
        const dir = await orMissing(
          opfsDirHandle(session, [String(take), participantId], false),
        );
        if (!dir) return;
        for (const segment of await names(dir, SEGMENT_FILE)) {
          signal.throwIfAborted();
          const read = (locked: boolean) =>
            planSegment(dir, take, segment, locked);
          // Shared: waits for a segment still being sealed, not for a copy.
          await (locks
            ? locks.request(
                videoSegmentLockName(sessionId, take, participantId, segment),
                { mode: "shared", signal },
                () => read(true),
              )
            : read(false)
          ).catch(unreadable);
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
            await planTake(session, take).catch(unreadable);
          }
        }
      } catch {
        unreadable();
      }
      return { send, held, whole, unsent, cutShort, lastTakeIndex };
    },

    async send(source, signal, onStored) {
      const { take, segment, sha256 } = source.segment;
      const key = `${videoSendKey(take, segment)}:${sha256}`;
      const upload = uploads.get(key) ?? uploader.handler(source);
      uploads.set(key, upload);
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
