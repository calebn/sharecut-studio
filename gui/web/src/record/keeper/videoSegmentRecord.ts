import { decodeJournal, journalPath, keeperDigest } from "./journal";
import { SyncWriterUnavailableError } from "./syncWriterProtocol";
import { VIDEO_RUNG_SPECS } from "./videoCapabilities";
import { sharedVideoFiles, type VideoFiles } from "./videoFiles";
import type { ActiveVideoRungId } from "./videoKeeperJournal";

export type SegmentIdentity = {
  readonly v: 1;
  readonly take: number;
  readonly segment: number;
  readonly rung: ActiveVideoRungId;
  readonly startSec: number;
};

/** Where on the take's clock its recorder began, and how long that had run by its start. */
type RecorderClock = {
  readonly clockSec?: number;
  readonly atSec?: number;
};

export type SegmentFacts = {
  readonly bytes: number;
  readonly durationSec: number;
  readonly sha256: string;
};

export type VideoSegmentRecord = SegmentIdentity &
  (
    | ({ readonly state: "open" } & RecorderClock)
    | ({ readonly state: "sealed" } & SegmentFacts)
    | ({
        readonly state: "sent";
        readonly atMs: number;
        readonly unplaced?: boolean;
        /** Its file was removed for room, maybe before it was on the timeline. */
        readonly freed?: boolean;
      } & SegmentFacts)
    | ({ readonly state: "stopped"; readonly code: string } & SegmentFacts)
  );

export function videoSegmentRecordName(segment: number): string {
  return `video-${String(segment)}.json`;
}

const isCount = (value: unknown): value is number =>
  Number.isSafeInteger(value) && (value as number) >= 0;
const isSeconds = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value) && value >= 0;
const isRung = (value: unknown): value is ActiveVideoRungId =>
  typeof value === "string" &&
  value !== "audio-only" &&
  Object.hasOwn(VIDEO_RUNG_SPECS, value);
const isDigest = (value: unknown): value is string =>
  typeof value === "string" && /^[0-9a-f]{64}$/.test(value);

function identityFields(id: SegmentIdentity): SegmentIdentity {
  const { v, take, segment, rung, startSec } = id;
  return { v, take, segment, rung, startSec };
}

function factFields(facts: SegmentFacts): SegmentFacts {
  const { bytes, durationSec, sha256 } = facts;
  return { bytes, durationSec, sha256 };
}

export function parseVideoSegmentRecord(
  text: string,
  fileIndex: number,
): VideoSegmentRecord | null {
  let raw: Record<string, unknown>;
  try {
    raw = Object(JSON.parse(text));
  } catch {
    return null;
  }
  const { v, take, segment, rung, startSec, clockSec, atSec, state } = raw;
  if (
    v !== 1 ||
    !isCount(take) ||
    segment !== fileIndex ||
    !isRung(rung) ||
    !isSeconds(startSec)
  ) {
    return null;
  }
  const id: SegmentIdentity = { v, take, segment: fileIndex, rung, startSec };
  if (state === "open") {
    return isSeconds(clockSec) && isSeconds(atSec)
      ? { ...id, state, clockSec, atSec }
      : { ...id, state };
  }
  const { bytes, durationSec, sha256, atMs, code, unplaced, freed } = raw;
  if (!isCount(bytes) || !isSeconds(durationSec) || !isDigest(sha256)) {
    return null;
  }
  const sealed = { ...id, bytes, durationSec, sha256 };
  if (state === "sealed") return { ...sealed, state };
  if (state === "sent" && isSeconds(atMs)) {
    const sent = { ...sealed, state: "sent" as const, atMs };
    return {
      ...sent,
      ...(unplaced === true ? { unplaced } : {}),
      ...(freed === true ? { freed } : {}),
    };
  }
  if (state === "stopped" && typeof code === "string" && code !== "") {
    return { ...sealed, state, code };
  }
  return null;
}

export type StoredRecord =
  | { readonly kind: "missing" }
  | { readonly kind: "unreadable" }
  | { readonly kind: "record"; readonly record: VideoSegmentRecord };

const TORN_READ_WAITS_MS = [20, 60];

async function bytesOf(
  dir: FileSystemDirectoryHandle,
  name: string,
): Promise<Uint8Array | "missing" | "unreadable"> {
  let handle: FileSystemFileHandle;
  try {
    handle = await dir.getFileHandle(name);
  } catch (error) {
    if (error instanceof DOMException && error.name === "NotFoundError") {
      return "missing";
    }
    throw error;
  }
  try {
    return new Uint8Array(await (await handle.getFile()).arrayBuffer());
  } catch {
    return "unreadable";
  }
}

/**
 * A worker writes a record in place, with its journal beside it until the write
 * is whole, so a read that meets a torn record looks again.
 */
export async function readVideoSegmentRecord(
  dir: FileSystemDirectoryHandle,
  segment: number,
): Promise<StoredRecord> {
  const name = videoSegmentRecordName(segment);
  for (let attempt = 0; ; attempt += 1) {
    const journal = await bytesOf(dir, journalPath(name));
    const newest =
      journal instanceof Uint8Array
        ? await decodeJournal(journal, keeperDigest)
        : null;
    const bytes = newest ?? (await bytesOf(dir, name));
    if (bytes === "missing") return { kind: "missing" };
    const record =
      bytes instanceof Uint8Array
        ? parseVideoSegmentRecord(new TextDecoder().decode(bytes), segment)
        : null;
    if (record) return { kind: "record", record };
    const wait = TORN_READ_WAITS_MS[attempt];
    if (wait === undefined) return { kind: "unreadable" };
    await new Promise((resolve) => setTimeout(resolve, wait));
  }
}

/** Writes the records of the segments in one participant's take folder. */
export function createSegmentRecorder(
  folder: {
    readonly path: string;
    readonly dir:
      | FileSystemDirectoryHandle
      | PromiseLike<FileSystemDirectoryHandle>;
  },
  files: Pick<VideoFiles, "writeFile"> = sharedVideoFiles(),
) {
  const tails = new Map<number, Promise<void>>();

  const saveOnPage = async (name: string, bytes: Uint8Array): Promise<void> => {
    const dir = await folder.dir;
    const file = await dir.getFileHandle(name, { create: true });
    const writable = await file.createWritable();
    try {
      await writable.write(new Uint8Array(bytes));
      await writable.close();
    } catch (error) {
      await writable.abort().catch(() => undefined);
      throw error;
    }
    await dir.removeEntry(journalPath(name)).catch(() => undefined);
  };

  const save = async (record: VideoSegmentRecord): Promise<void> => {
    const name = videoSegmentRecordName(record.segment);
    const bytes = new TextEncoder().encode(JSON.stringify(record));
    try {
      await files.writeFile(`${folder.path}/${name}`, bytes);
    } catch (error) {
      if (!(error instanceof SyncWriterUnavailableError)) throw error;
      await saveOnPage(name, bytes);
    }
  };

  const write = (record: VideoSegmentRecord): Promise<void> => {
    const next = (tails.get(record.segment) ?? Promise.resolve())
      .then(() => save(record))
      .catch(() => save(record))
      .catch(() => undefined);
    tails.set(record.segment, next);
    return next;
  };

  return {
    opened(id: SegmentIdentity & RecorderClock): Promise<void> {
      const { clockSec, atSec } = id;
      return write({ ...identityFields(id), clockSec, atSec, state: "open" });
    },
    sealed(id: SegmentIdentity, facts: SegmentFacts): Promise<void> {
      return write({
        ...identityFields(id),
        ...factFields(facts),
        state: "sealed",
      });
    },
    sent(
      id: SegmentIdentity,
      facts: SegmentFacts,
      unplaced = false,
      freed = false,
    ): Promise<void> {
      return write({
        ...identityFields(id),
        ...factFields(facts),
        state: "sent",
        atMs: Date.now(),
        ...(unplaced ? { unplaced } : {}),
        ...(freed ? { freed } : {}),
      });
    },
    stopped(
      id: SegmentIdentity,
      facts: SegmentFacts,
      code: string,
    ): Promise<void> {
      return write({
        ...identityFields(id),
        ...factFields(facts),
        state: "stopped",
        code,
      });
    },
  };
}
