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
  readonly recording?: number;
  readonly bytes: number;
  readonly span: {
    readonly startSec: number;
    readonly durationSec: number;
  } | null;
  readonly writing: boolean;
  readonly unplaced?: boolean;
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
  const recording = copy.recording ? `recording-${copy.recording}-` : "";
  const stem = `video-${recording}take-${copy.take + 1}-part-${copy.segment + 1}`;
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

const hostHas = (record: VideoSegmentRecord | null | undefined): boolean =>
  record?.state === "sent" && record.unplaced !== true;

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
  if (hostHas(record)) return { record, file: null, whole: null };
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
    unplaced: boolean,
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
      writing: writers.has(lockName),
      ...(unplaced ? { unplaced } : {}),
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
          if (hostHas(piece?.record)) {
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
      for (const segment of await names(dir, SEGMENT_FILE)) {
        try {
          const { record, file, whole } = await pieceIn(dir, take, segment);
          if (hostHas(record)) {
            sent.add(videoSendKey(take, segment));
          } else if (
            file?.size &&
            !(record?.state === "stopped" && isDiscardedCode(record.code))
          ) {
            copies.push(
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
                record?.state === "sent",
              ),
            );
          }
        } catch {
          complete = false;
        }
      }
    } catch {
      complete = false;
    }
  }
  signal.throwIfAborted();
  return { copies, sent, complete };
}

async function directories(dir: FileSystemDirectoryHandle): Promise<string[]> {
  const found: string[] = [];
  for await (const [name, handle] of dir.entries()) {
    if (handle.kind === "directory" && !name.startsWith(".")) found.push(name);
  }
  return found.sort();
}

async function peopleIn(session: FileSystemDirectoryHandle) {
  const people = new Set<string>();
  let complete = true;
  for (const take of await names(session, /^\d+$/)) {
    try {
      const dir = await orMissing(
        opfsDirHandle(session, [String(take)], false),
      );
      if (!dir) continue;
      for (const person of await directories(dir)) people.add(person);
    } catch {
      complete = false;
    }
  }
  return { people: [...people].sort(), complete };
}

export async function listOriginVideo(params: {
  readonly root: FileSystemDirectoryHandle;
  readonly locks: LockManager | null;
  readonly signal: AbortSignal;
}): Promise<VideoCopyList> {
  const { root, locks, signal } = params;
  const found: { owner: string; list: VideoCopyList }[] = [];
  let complete = true;
  const keepers = await orMissing(
    opfsDirHandle(root, [KEEPER_OPFS_ROOT], false),
  );
  for (const sessionId of keepers ? await directories(keepers) : []) {
    signal.throwIfAborted();
    try {
      const session = await opfsDirHandle(
        root,
        [KEEPER_OPFS_ROOT, sessionId],
        false,
      );
      const scan = await peopleIn(session);
      complete &&= scan.complete;
      for (const participantId of scan.people) {
        const list = await listDeviceVideo({
          root,
          sessionId,
          participantId,
          locks,
          signal,
        });
        complete &&= list.complete;
        if (list.copies.length > 0 || list.sent.size > 0) {
          found.push({ owner: `${sessionId}/${participantId}`, list });
        }
      }
    } catch {
      complete = false;
    }
  }
  signal.throwIfAborted();
  const unsent = found.filter(({ list }) => list.copies.length > 0);
  const several = unsent.length > 1;
  return {
    copies: unsent.flatMap(({ owner, list }, index) =>
      list.copies.map((copy) => ({
        ...copy,
        key: `${owner}/${copy.key}`,
        ...(several ? { recording: index + 1 } : {}),
      })),
    ),
    sent: new Set(
      found.flatMap(({ owner, list }) =>
        [...list.sent].map((key) => `${owner}/${key}`),
      ),
    ),
    complete,
  };
}

/** The last session and take with unsent video of this participant on the device. */
export async function lastUnsentVideoTake(params: {
  readonly root: FileSystemDirectoryHandle;
  readonly participantId: string;
  readonly locks: LockManager | null;
  readonly signal: AbortSignal;
}): Promise<{ sessionId: string; takeIndex: number } | null> {
  const { root, ...rest } = params;
  const keepers = await orMissing(
    opfsDirHandle(root, [KEEPER_OPFS_ROOT], false),
  );
  let last: { sessionId: string; takeIndex: number } | null = null;
  for (const sessionId of keepers ? await directories(keepers) : []) {
    const { copies } = await listDeviceVideo({ root, sessionId, ...rest });
    if (copies.length === 0) continue;
    last = {
      sessionId,
      takeIndex: Math.max(...copies.map((copy) => copy.take)),
    };
  }
  return last;
}
