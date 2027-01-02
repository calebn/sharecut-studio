import {
  MAX_KEEPER_SEGMENTS,
  MAX_KEEPER_TAKES,
} from "../../types/limits.generated";
import { type KeeperClipRegion, parseClipRegions } from "./clipRegions";
import { openGuardedKeeperStream } from "./deletionGuard";
import {
  assertSafePart,
  KEEPER_JOURNAL_SUFFIX,
  KEEPER_OPFS_ROOT,
  keeperSegmentIndex,
} from "./opfsPath";
import { KEEPER_SAMPLE_RATE } from "./pcm";

type KeeperFields = {
  sessionId: string;
  takeIndex: number;
  participantId: string;
  segmentIndex: number;
  sampleRate: number;
  joinOffsetMs: number;
  samplesWritten: number;
  /** Fingerprint of the closed WAV, present on newly finalized segments. */
  fileSha256?: string;
  byteLength?: number;
  clippingRegions?: KeeperClipRegion[];
  /** The segment hit the clip-region cap; later clipping was dropped. */
  clippingTruncated?: boolean;
};

export type PendingKeeperMeta = KeeperFields & { complete: false };
export type FinalizedKeeperMeta = KeeperFields & { complete: true };
export type KeeperMeta = PendingKeeperMeta | FinalizedKeeperMeta;

/** Upper bounds for OPFS keeper enumeration; guards stray or hostile names. */
export { MAX_KEEPER_SEGMENTS, MAX_KEEPER_TAKES };
/** Keep metadata-free orphans for seven days. Any sidecar protects pending audio. */
export const ORPHAN_KEEPER_RETENTION_MS = 7 * 24 * 60 * 60_000;

export type ByteStream = {
  write(bytes: Uint8Array, offset?: number): Promise<void>;
  close(): Promise<void>;
  /**
   * Best-effort release after an open/close deadline passes, e.g. synchronous
   * writer-worker termination or asynchronous swap-file abort. The deletion
   * lease remains held until cleanup finishes. Later writes reject.
   */
  abort?(): void | Promise<void>;
};

export type ByteSink = {
  /** Origin-wide Web Lock name for OPFS deletion versus recovery export. */
  deletionLockName?: string;
  write(path: string, bytes: Uint8Array): Promise<void>;
  read(path: string): Promise<Uint8Array | null>;
  /** Return the native file when available so recovery need not copy large WAVs. */
  readBlob?(path: string): Promise<Blob | null>;
  /** Modification time for bounded-age cleanup, without loading PCM. */
  modifiedAt?(path: string): Promise<number | null>;
  /** Lazy direct children only; maintenance never loads a full inventory. */
  entries?(path: string): AsyncIterable<KeeperDirectoryEntry>;
  /** Replace the leading bytes of an existing file and truncate it to `byteLength`. */
  rewriteHeader?(
    path: string,
    header: Uint8Array,
    byteLength: number,
  ): Promise<void>;
  /**
   * Delete `path`. A missing entry resolves; any other failure (a locked
   * entry, `NoModificationAllowedError`, `InvalidStateError`) rejects so
   * keeper reclaim can tell whether bytes were really freed. Callers doing
   * best-effort cleanup use {@link removeBestEffort}.
   */
  remove(path: string): Promise<void>;
  /**
   * Prefer a stream whose writes are durable as they land (in-place OPFS sync
   * access handle) so a hard tab kill keeps committed PCM; `createWritable()`
   * is the fallback.
   */
  open(path: string, provisional?: boolean): Promise<ByteStream>;
  hasKeeperJournal?(wavPath: string): Promise<boolean>;
  isProvisional?(path: string): Promise<boolean>;
  publishConfirmed?(path: string): Promise<void>;
  nextSegmentIndex(
    sessionId: string,
    takeIndex: number,
    participantId: string,
  ): Promise<number>;
};

export type KeeperDirectoryEntry = {
  name: string;
  kind: "file" | "directory";
};

export { pruneExpiredKeeperWavs } from "./maintenance";
export { createOpfsSink } from "./opfsSink";

export class OpfsUnavailableError extends Error {
  constructor(options?: ErrorOptions) {
    super(
      "This device can't store your full-quality recording because this browser or app does not support private file storage.",
      options,
    );
    this.name = "OpfsUnavailableError";
  }
}

function assertIndex(n: number): string {
  if (!Number.isInteger(n) || !Number.isFinite(n)) {
    throw new Error("invalid keeper path part");
  }
  return assertSafePart(String(n));
}

export function copyBuffer(bytes: Uint8Array): ArrayBuffer {
  const copy = new ArrayBuffer(bytes.byteLength);
  new Uint8Array(copy).set(bytes);
  return copy;
}

export function keeperWavPath(
  meta: Omit<
    KeeperMeta,
    "sampleRate" | "joinOffsetMs" | "samplesWritten" | "complete"
  >,
): string {
  const segment = assertIndex(meta.segmentIndex);
  return [
    KEEPER_OPFS_ROOT,
    assertSafePart(meta.sessionId),
    assertIndex(meta.takeIndex),
    assertSafePart(meta.participantId),
    `${segment}.wav`,
  ].join("/");
}

export function keeperMetaPath(wavPath: string): string {
  return wavPath.replace(/\.wav$/i, ".json");
}

type PrunedKeeperMarker = {
  pruned: true;
  sessionId: string;
  takeIndex: number;
  participantId: string;
  segmentIndex: number;
};

/** A marker reserves the segment identity after its expired WAV is removed. */
export function prunedKeeperMarker(
  bytes: Uint8Array | null,
  wavPath: string,
): boolean {
  if (!bytes) return false;
  try {
    const value: unknown = JSON.parse(new TextDecoder().decode(bytes));
    if (!value || typeof value !== "object") return false;
    const marker = value as Partial<PrunedKeeperMarker>;
    return (
      marker.pruned === true &&
      typeof marker.sessionId === "string" &&
      typeof marker.participantId === "string" &&
      isIndex(marker.takeIndex) &&
      isIndex(marker.segmentIndex) &&
      keeperWavPath(marker as PrunedKeeperMarker) === wavPath
    );
  } catch {
    return false;
  }
}

/** True when `meta` names exactly the keeper file at `wavPath`. */
export function keeperMetaMatchesPath(
  meta: Pick<
    KeeperMeta,
    "sessionId" | "takeIndex" | "participantId" | "segmentIndex"
  >,
  wavPath: string,
): boolean {
  try {
    return keeperWavPath(meta) === wavPath;
  } catch {
    return false;
  }
}

/** Best-effort delete for disposable files (room tone, probes). */
export async function removeBestEffort(
  sink: ByteSink,
  path: string,
): Promise<boolean> {
  try {
    await sink.remove(path);
    return true;
  } catch {
    return false;
  }
}

function isIndex(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

/** Parse and type-check keeper metadata; returns null for anything malformed. */
export function parseKeeperMeta(bytes: Uint8Array | null): KeeperMeta | null {
  if (!bytes) return null;
  let value: unknown;
  try {
    value = JSON.parse(new TextDecoder().decode(bytes));
  } catch {
    return null;
  }
  if (!value || typeof value !== "object") return null;
  const raw = value as Record<string, unknown>;
  if (
    "parts" in raw ||
    "waiting" in raw ||
    "excluded" in raw ||
    typeof raw.sessionId !== "string" ||
    typeof raw.participantId !== "string" ||
    !isIndex(raw.takeIndex) ||
    !isIndex(raw.segmentIndex) ||
    !isIndex(raw.samplesWritten) ||
    raw.sampleRate !== KEEPER_SAMPLE_RATE ||
    typeof raw.joinOffsetMs !== "number" ||
    !Number.isFinite(raw.joinOffsetMs) ||
    raw.joinOffsetMs < 0 ||
    typeof raw.complete !== "boolean" ||
    (raw.clippingTruncated !== undefined &&
      typeof raw.clippingTruncated !== "boolean") ||
    (raw.fileSha256 !== undefined &&
      (typeof raw.fileSha256 !== "string" ||
        !/^[0-9a-f]{64}$/.test(raw.fileSha256))) ||
    (raw.byteLength !== undefined && !isIndex(raw.byteLength))
  ) {
    return null;
  }
  const clippingRegions =
    raw.clippingRegions === undefined
      ? undefined
      : parseClipRegions(raw.clippingRegions);
  if (clippingRegions === null) return null;
  return {
    sessionId: raw.sessionId,
    takeIndex: raw.takeIndex,
    participantId: raw.participantId,
    segmentIndex: raw.segmentIndex,
    sampleRate: raw.sampleRate,
    joinOffsetMs: raw.joinOffsetMs,
    samplesWritten: raw.samplesWritten,
    complete: raw.complete,
    ...(raw.fileSha256 === undefined
      ? {}
      : { fileSha256: raw.fileSha256 as string }),
    ...(raw.byteLength === undefined
      ? {}
      : { byteLength: raw.byteLength as number }),
    ...(clippingRegions === undefined ? {} : { clippingRegions }),
    ...(raw.clippingTruncated === undefined
      ? {}
      : { clippingTruncated: raw.clippingTruncated as boolean }),
  };
}

/** The single writer for keeper metadata JSON next to `wavPath`. */
export async function writeKeeperMeta(
  sink: ByteSink,
  wavPath: string,
  meta: KeeperMeta,
): Promise<void> {
  await sink.write(
    keeperMetaPath(wavPath),
    new TextEncoder().encode(`${JSON.stringify(meta, null, 2)}\n`),
  );
  if (
    meta.fileSha256 &&
    meta.byteLength &&
    keeperMetaMatchesPath(meta, wavPath)
  )
    await sink.publishConfirmed?.(wavPath).catch(() => undefined);
}

/** Rewrite the WAV header and truncate `wavPath` to `byteLength` bytes. */
export async function truncateKeeperWav(
  sink: ByteSink,
  wavPath: string,
  header: Uint8Array,
  byteLength: number,
  bounded: <T>(op: Promise<T>, label: string, timeoutMs?: number) => Promise<T>,
  readTimeoutMs: number,
  writeTimeoutMs: number,
): Promise<void> {
  if (sink.rewriteHeader) {
    await bounded(
      sink.rewriteHeader(wavPath, header, byteLength),
      "pause truncate",
      writeTimeoutMs,
    );
    return;
  }
  const existing = await bounded(
    sink.read(wavPath),
    "pause truncate read",
    readTimeoutMs,
  );
  if (!existing || existing.byteLength < byteLength) {
    throw new Error(
      "The finalized full-quality recording changed before its details were saved.",
    );
  }
  const trimmed = new Uint8Array(byteLength);
  trimmed.set(existing.subarray(0, byteLength));
  trimmed.set(header, 0);
  await bounded(
    sink.write(wavPath, trimmed),
    "pause truncate write",
    writeTimeoutMs,
  );
}

export type KeeperSegmentRef = {
  takeIndex: number;
  segmentIndex: number;
  wavPath: string;
};

/** All take indices present in OPFS for a session, unioned with `0..minLastTakeIndex`. */
export async function keeperSessionTakeIndices(
  sink: ByteSink,
  sessionId: string,
  minLastTakeIndex = -1,
): Promise<number[]> {
  const takes = new Set<number>();
  const boundedMin = Math.min(minLastTakeIndex, MAX_KEEPER_TAKES - 1);
  for (let takeIndex = 0; takeIndex <= boundedMin; takeIndex += 1) {
    takes.add(takeIndex);
  }
  if (sink.entries) {
    const sessionPrefix = `${KEEPER_OPFS_ROOT}/${assertSafePart(sessionId)}`;
    for await (const entry of sink.entries(sessionPrefix)) {
      if (entry.kind !== "directory" || !/^\d+$/.test(entry.name)) continue;
      const takeIndex = Number(entry.name);
      if (
        Number.isInteger(takeIndex) &&
        takeIndex >= 0 &&
        takeIndex < MAX_KEEPER_TAKES
      ) {
        takes.add(takeIndex);
      }
    }
  }
  return [...takes].sort((a, b) => a - b);
}

/** Every keeper segment path for one participant, bounded by the MAX_* caps. */
export async function* keeperSegmentPaths(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
  lastTakeIndex: number,
): AsyncGenerator<KeeperSegmentRef> {
  const lastTake = Math.min(lastTakeIndex, MAX_KEEPER_TAKES - 1);
  for (let takeIndex = 0; takeIndex <= lastTake; takeIndex += 1) {
    const count = Math.min(
      await sink.nextSegmentIndex(sessionId, takeIndex, participantId),
      MAX_KEEPER_SEGMENTS,
    );
    for (let segmentIndex = 0; segmentIndex < count; segmentIndex += 1) {
      yield {
        takeIndex,
        segmentIndex,
        wavPath: keeperWavPath({
          sessionId,
          takeIndex,
          participantId,
          segmentIndex,
        }),
      };
    }
  }
}

export function keeperMetaComplete(bytes: Uint8Array | null): boolean {
  const meta = parseKeeperMeta(bytes);
  return meta?.complete === true;
}

/**
 * Single source of truth for why a keeper segment has no local WAV. Callers
 * probe the WAV themselves (upload reads bytes, recovery a `Blob`) and ask
 * here only when it is absent:
 * - `reclaimed`: deleted after confirmed landing; its completion marker
 *   remains. Not lost audio, so recovery and upload skip it.
 * - `missing`: no WAV and no completion marker, i.e. genuinely lost.
 */
export async function missingKeeperWavState(
  sink: ByteSink,
  wavPath: string,
): Promise<"reclaimed" | "pruned" | "missing"> {
  const meta = await sink.read(keeperMetaPath(wavPath));
  if (prunedKeeperMarker(meta, wavPath)) return "pruned";
  return keeperMetaComplete(meta) ? "reclaimed" : "missing";
}

export function keeperDirPrefix(
  sessionId: string,
  takeIndex: number,
  participantId: string,
): string {
  return [
    KEEPER_OPFS_ROOT,
    assertSafePart(sessionId),
    assertIndex(takeIndex),
    assertSafePart(participantId),
  ].join("/");
}

export function roomToneWavPath(
  sessionId: string,
  participantId: string,
): string {
  return [
    KEEPER_OPFS_ROOT,
    assertSafePart(sessionId),
    "room-tone",
    `${assertSafePart(participantId)}.wav`,
  ].join("/");
}

export function roomToneDevicePath(
  sessionId: string,
  participantId: string,
): string {
  return [
    KEEPER_OPFS_ROOT,
    assertSafePart(sessionId),
    "room-tone",
    `${assertSafePart(participantId)}.device.json`,
  ].join("/");
}

export function maxWavIndex(names: string[]): number {
  let max = -1;
  for (const name of names) {
    // Metadata (pending or complete) can outlive its WAV, e.g. after a landed
    // WAV is reclaimed. Count it so a later take never reuses an identity.
    const index = keeperSegmentIndex(name);
    if (index !== null) {
      max = Math.max(max, index);
    }
  }
  return max + 1;
}

export class MemorySink implements ByteSink {
  readonly files = new Map<string, Uint8Array>();
  readonly modified = new Map<string, number>();

  async *entries(path: string): AsyncGenerator<KeeperDirectoryEntry> {
    const prefix = `${path}/`;
    const yielded = new Set<string>();
    for (const key of this.files.keys()) {
      if (!key.startsWith(prefix)) continue;
      const rest = key.slice(prefix.length);
      const name = rest.split("/")[0];
      if (!name || yielded.has(name)) continue;
      yielded.add(name);
      yield { name, kind: rest.includes("/") ? "directory" : "file" };
    }
  }

  async write(path: string, bytes: Uint8Array): Promise<void> {
    this.files.set(path, bytes);
    this.modified.set(path, Date.now());
  }

  async hasKeeperJournal(wavPath: string): Promise<boolean> {
    return [wavPath, keeperMetaPath(wavPath)].some((p) =>
      this.files.has(p + KEEPER_JOURNAL_SUFFIX),
    );
  }

  async modifiedAt(path: string): Promise<number | null> {
    return this.modified.get(path) ?? null;
  }

  async read(path: string): Promise<Uint8Array | null> {
    return this.files.get(path) ?? null;
  }

  async readBlob(path: string): Promise<Blob | null> {
    const bytes = this.files.get(path);
    return bytes ? new Blob([copyBuffer(bytes)]) : null;
  }

  async rewriteHeader(
    path: string,
    header: Uint8Array,
    byteLength: number,
  ): Promise<void> {
    const current = this.files.get(path);
    if (!current)
      throw new Error("The full-quality recording file was not found");
    const next = new Uint8Array(byteLength);
    next.set(current.subarray(0, byteLength));
    next.set(header.subarray(0, byteLength), 0);
    this.files.set(path, next);
  }

  async remove(path: string): Promise<void> {
    this.files.delete(path);
    this.modified.delete(path);
  }

  async open(path: string): Promise<ByteStream> {
    return openGuardedKeeperStream(this, async () => this.openUnguarded(path));
  }

  private openUnguarded(path: string): ByteStream {
    let data = this.files.get(path) ?? new Uint8Array(0);
    return {
      write: async (bytes: Uint8Array, offset = data.length) => {
        const end = offset + bytes.length;
        if (end > data.length) {
          const next = new Uint8Array(end);
          next.set(data);
          data = next;
        }
        data.set(bytes, offset);
        this.files.set(path, data);
        this.modified.set(path, Date.now());
      },
      close: async () => {
        this.files.set(path, data);
        this.modified.set(path, Date.now());
      },
      abort: () => undefined,
    };
  }

  async nextSegmentIndex(
    sessionId: string,
    takeIndex: number,
    participantId: string,
  ): Promise<number> {
    const prefix = `${keeperDirPrefix(sessionId, takeIndex, participantId)}/`;
    const names: string[] = [];
    for (const path of this.files.keys()) {
      if (path.startsWith(prefix)) {
        names.push(path.slice(prefix.length));
      }
    }
    return maxWavIndex(names);
  }
}
