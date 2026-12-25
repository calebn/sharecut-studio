import type { UploadSource } from "../upload/videoSegmentUpload";
import { KEEPER_OPFS_ROOT, opfsDirHandle } from "./opfsPath";
import {
  videoSegmentFileName,
  videoSegmentLockName,
} from "./videoKeeperWriterHelpers";
import {
  readVideoSegmentRecord,
  type VideoSegmentRecord,
} from "./videoSegmentRecord";
import { fileIn, names, orMissing, SEGMENT_FILE } from "./videoSegmentResume";
import { isDiscardedCode, videoSendKey } from "./videoSendQueue";
import { VIDEO_UPLOAD_PART_BYTES } from "./videoUploadPacer";

const MP4_TYPE = "video/mp4";
const HOLD_BASE_MS = 5 * 60_000;
const SLOWEST_BYTES_PER_MS = 5_000;

export type OpenedCopy =
  | {
      readonly kind: "ready";
      readonly blob: Blob;
      readonly holdMs: number;
      release(): void;
    }
  | { readonly kind: "busy" | "sent" | "gone" };

export type VideoCopy = {
  readonly key: string;
  readonly take: number;
  readonly segment: number;
  readonly bytes: number;
  readonly span: {
    readonly startSec: number;
    readonly durationSec: number;
  } | null;
  readonly where: "device" | "page";
  readonly writing: boolean;
  open(): Promise<OpenedCopy>;
};

export type VideoCopiesSource = {
  readonly version: string;
  readonly load: (signal: AbortSignal) => Promise<VideoCopyList>;
};

export type VideoCopyList = {
  readonly copies: readonly VideoCopy[];
  readonly sent: ReadonlySet<string>;
  readonly complete: boolean;
};

export function copyHoldMs(bytes: number): number {
  return HOLD_BASE_MS + Math.ceil(bytes / SLOWEST_BYTES_PER_MS);
}

export function videoCopyName(copy: VideoCopy): string {
  const stem = `video-take-${copy.take + 1}-part-${copy.segment + 1}`;
  if (!copy.span) return `${stem}.mp4`;
  const start = Math.floor(copy.span.startSec);
  const two = (value: number) => String(value).padStart(2, "0");
  return `${stem}-from-${two(Math.floor(start / 60))}m${two(start % 60)}s.mp4`;
}

function ready(blob: Blob, drop: () => void): OpenedCopy {
  const holdMs = copyHoldMs(blob.size);
  let released = false;
  const release = () => {
    if (released) return;
    released = true;
    clearTimeout(timer);
    drop();
  };
  const timer = setTimeout(release, holdMs);
  return { kind: "ready", blob, holdMs, release };
}

function holdShared(
  locks: LockManager,
  name: string,
): Promise<(() => void) | null> {
  return new Promise((resolve, reject) => {
    locks
      .request(name, { mode: "shared", ifAvailable: true }, (lock) => {
        if (!lock) {
          resolve(null);
          return;
        }
        return new Promise<void>((release) => resolve(() => release()));
      })
      .catch(reject);
  });
}

async function writersOf(locks: LockManager | null): Promise<Set<string>> {
  const held = (await locks?.query())?.held ?? [];
  return new Set(
    held.flatMap((lock) =>
      lock.mode === "exclusive" && lock.name ? [lock.name] : [],
    ),
  );
}

async function pieceIn(
  dir: FileSystemDirectoryHandle,
  take: number,
  segment: number,
) {
  const stored = await readVideoSegmentRecord(dir, segment);
  const record: VideoSegmentRecord | null =
    stored.kind === "record" && stored.record.take === take
      ? stored.record
      : null;
  if (record?.state === "sent") return { record, file: null, whole: null };
  const file = await orMissing(fileIn(dir, videoSegmentFileName(segment)));
  const whole =
    record && record.state !== "open" && file && file.size >= record.bytes
      ? record
      : null;
  return { record, file, whole };
}

export async function listDeviceVideo(params: {
  readonly root: FileSystemDirectoryHandle;
  readonly sessionId: string;
  readonly participantId: string;
  readonly locks: LockManager | null;
  readonly signal: AbortSignal;
}): Promise<VideoCopyList> {
  const { root, sessionId, participantId, locks, signal } = params;
  const copies: VideoCopy[] = [];
  const sent = new Set<string>();
  let complete = true;
  const session = await orMissing(
    opfsDirHandle(root, [KEEPER_OPFS_ROOT, sessionId], false),
  );
  if (!session) return { copies, sent, complete };
  const writers = await writersOf(locks);
  const openTake = (take: number) =>
    orMissing(opfsDirHandle(session, [String(take), participantId], false));

  const copyOf = (
    take: number,
    segment: number,
    bytes: number,
    span: VideoCopy["span"],
  ): VideoCopy => {
    const lockName = videoSegmentLockName(
      sessionId,
      take,
      participantId,
      segment,
    );
    return {
      key: videoSendKey(take, segment),
      take,
      segment,
      bytes,
      span,
      where: "device",
      writing: writers.has(lockName),
      async open() {
        let unlock: () => void = () => undefined;
        if (locks) {
          const held = await holdShared(locks, lockName);
          if (!held) return { kind: "busy" };
          unlock = held;
        }
        try {
          const dir = await openTake(take);
          const piece = dir ? await pieceIn(dir, take, segment) : null;
          if (piece?.record?.state === "sent") {
            unlock();
            return { kind: "sent" };
          }
          if (!piece?.file?.size) {
            unlock();
            return { kind: "gone" };
          }
          const { file, whole } = piece;
          return ready(
            file.slice(0, whole ? whole.bytes : file.size, MP4_TYPE),
            unlock,
          );
        } catch (error) {
          unlock();
          throw error;
        }
      },
    };
  };

  for (const take of await names(session, /^\d+$/)) {
    signal.throwIfAborted();
    try {
      const dir = await openTake(take);
      if (!dir) continue;
      const found: VideoCopy[] = [];
      for (const segment of await names(dir, SEGMENT_FILE)) {
        const { record, file, whole } = await pieceIn(dir, take, segment);
        if (record?.state === "sent") {
          sent.add(videoSendKey(take, segment));
        } else if (
          file?.size &&
          !(record?.state === "stopped" && isDiscardedCode(record.code))
        ) {
          found.push(
            copyOf(
              take,
              segment,
              whole ? whole.bytes : file.size,
              whole
                ? {
                    startSec: whole.startSec,
                    durationSec: whole.durationSec,
                  }
                : null,
            ),
          );
        }
      }
      copies.push(...found);
    } catch {
      complete = false;
    }
  }
  signal.throwIfAborted();
  return { copies, sent, complete };
}

async function joinParts(source: UploadSource): Promise<Blob> {
  const { bytes } = source.segment;
  const parts: Blob[] = [];
  for (let start = 0; start < bytes; start += VIDEO_UPLOAD_PART_BYTES) {
    const end = Math.min(bytes, start + VIDEO_UPLOAD_PART_BYTES);
    const part = await source.read(start, end);
    if (part.byteLength !== end - start) {
      throw new Error("short read of page-only video");
    }
    parts.push(new Blob([part as Uint8Array<ArrayBuffer>]));
  }
  return new Blob(parts, { type: MP4_TYPE });
}

export function pageVideoCopy(source: UploadSource): VideoCopy {
  const { take, segment, bytes, startSec, durationSec } = source.segment;
  let joined: Blob | null = null;
  return {
    key: videoSendKey(take, segment),
    take,
    segment,
    bytes,
    span: { startSec, durationSec },
    where: "page",
    writing: false,
    async open() {
      joined ??= await joinParts(source);
      return ready(joined, () => {
        joined = null;
      });
    },
  };
}
