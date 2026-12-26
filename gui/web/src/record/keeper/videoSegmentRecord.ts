import { VIDEO_RUNG_SPECS } from "./videoCapabilities";
import type { ActiveVideoRungId } from "./videoKeeperJournal";

export type SegmentIdentity = {
  readonly v: 1;
  readonly take: number;
  readonly segment: number;
  readonly rung: ActiveVideoRungId;
  readonly startSec: number;
};

export type SegmentFacts = {
  readonly bytes: number;
  readonly durationSec: number;
  readonly sha256: string;
};

export type VideoSegmentRecord = SegmentIdentity &
  (
    | { readonly state: "open" }
    | ({ readonly state: "sealed" } & SegmentFacts)
    | ({
        readonly state: "sent";
        readonly atMs: number;
        readonly unplaced?: boolean;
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
  const { v, take, segment, rung, startSec, state } = raw;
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
  if (state === "open") return { ...id, state };
  const { bytes, durationSec, sha256, atMs, code, unplaced } = raw;
  if (!isCount(bytes) || !isSeconds(durationSec) || !isDigest(sha256)) {
    return null;
  }
  const sealed = { ...id, bytes, durationSec, sha256 };
  if (state === "sealed") return { ...sealed, state };
  if (state === "sent" && isSeconds(atMs)) {
    const sent = { ...sealed, state: "sent" as const, atMs };
    return unplaced === true ? { ...sent, unplaced } : sent;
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

export async function readVideoSegmentRecord(
  dir: FileSystemDirectoryHandle,
  segment: number,
): Promise<StoredRecord> {
  let handle: FileSystemFileHandle;
  try {
    handle = await dir.getFileHandle(videoSegmentRecordName(segment));
  } catch (error) {
    if (error instanceof DOMException && error.name === "NotFoundError") {
      return { kind: "missing" };
    }
    throw error;
  }
  let text: string;
  try {
    const file = await handle.getFile();
    text = new TextDecoder().decode(await file.arrayBuffer());
  } catch {
    return { kind: "unreadable" };
  }
  const record = parseVideoSegmentRecord(text, segment);
  return record ? { kind: "record", record } : { kind: "unreadable" };
}

export function createSegmentRecorder(
  dir: FileSystemDirectoryHandle | PromiseLike<FileSystemDirectoryHandle>,
) {
  const tails = new Map<number, Promise<void>>();

  const save = async (record: VideoSegmentRecord): Promise<void> => {
    const folder = await dir;
    const file = await folder.getFileHandle(
      videoSegmentRecordName(record.segment),
      { create: true },
    );
    const writable = await file.createWritable();
    try {
      await writable.write(new TextEncoder().encode(JSON.stringify(record)));
      await writable.close();
    } catch (error) {
      await writable.abort().catch(() => undefined);
      throw error;
    }
  };

  const write = (record: VideoSegmentRecord): Promise<void> => {
    const next = (tails.get(record.segment) ?? Promise.resolve())
      .then(() => save(record))
      .catch(() => undefined);
    tails.set(record.segment, next);
    return next;
  };

  return {
    opened(id: SegmentIdentity): Promise<void> {
      return write({ ...identityFields(id), state: "open" });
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
    ): Promise<void> {
      return write({
        ...identityFields(id),
        ...factFields(facts),
        state: "sent",
        atMs: Date.now(),
        ...(unplaced ? { unplaced } : {}),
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
