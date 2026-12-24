import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import type { VideoSegmentStatus } from "../../types/api.generated";
import {
  type createSegmentRecorder,
  readVideoSegmentRecord,
  type SegmentFacts,
  type SegmentIdentity,
} from "./videoSegmentRecord";
import { VIDEO_UPLOAD_PART_BYTES } from "./videoUploadPacer";

export type ReclaimOutcome = "removed" | "gone" | "fixed" | "later";

export function hostKeeps(
  row: VideoSegmentStatus | undefined,
  facts: SegmentFacts,
): boolean {
  return (
    row?.state === "landed" &&
    row.kept === true &&
    row.file_sha256 === facts.sha256 &&
    row.byte_length === facts.bytes
  );
}

type ReclaimDeps = {
  readonly openDir: () => Promise<FileSystemDirectoryHandle>;
  readonly lockName: string;
  readonly locks: LockManager | null;
  readonly identity: SegmentIdentity;
  readonly facts: SegmentFacts;
  readonly recorder: Pick<ReturnType<typeof createSegmentRecorder>, "sent">;
  readonly confirm: () => Promise<boolean>;
  readonly mayRun: () => boolean;
  readonly signal: AbortSignal;
};

const isMissing = (error: unknown): boolean =>
  error instanceof DOMException && error.name === "NotFoundError";

async function digestOf(file: File, go: () => boolean): Promise<string | null> {
  const hash = sha256.create();
  for (let at = 0; at < file.size; at += VIDEO_UPLOAD_PART_BYTES) {
    if (!go()) return null;
    const slice = file.slice(at, at + VIDEO_UPLOAD_PART_BYTES);
    hash.update(new Uint8Array(await slice.arrayBuffer()));
  }
  return go() ? bytesToHex(hash.digest()) : null;
}

async function reclaimLocked(deps: ReclaimDeps): Promise<ReclaimOutcome> {
  const { identity, facts, signal, confirm, mayRun } = deps;
  const go = () => !signal.aborted && mayRun();
  const dir = await deps.openDir();
  const recorded = async () => {
    const stored = await readVideoSegmentRecord(dir, identity.segment);
    if (stored.kind !== "record") return null;
    const { record } = stored;
    return (record.state === "sent" || record.state === "sealed") &&
      record.take === identity.take &&
      record.sha256 === facts.sha256 &&
      record.bytes === facts.bytes
      ? record.state
      : null;
  };
  let state = await recorded();
  if (state === "sealed") {
    await deps.recorder.sent(identity, facts);
    state = await recorded();
  }
  if (state !== "sent") return "fixed";

  const name = `video-${String(identity.segment)}.mp4`;
  const fileNow = async () => (await dir.getFileHandle(name)).getFile();
  let file: File;
  try {
    file = await fileNow();
  } catch (error) {
    if (isMissing(error)) return "gone";
    throw error;
  }
  if (file.size !== facts.bytes) return "fixed";
  const digest = await digestOf(file, go);
  if (digest === null) return "later";
  if (digest !== facts.sha256) return "fixed";
  if (!(await confirm())) return "later";
  const still = await fileNow();
  if (
    still.size !== file.size ||
    still.lastModified !== file.lastModified ||
    !go()
  ) {
    return "later";
  }
  try {
    await dir.removeEntry(name);
  } catch (error) {
    if (isMissing(error)) return "gone";
    throw error;
  }
  return "removed";
}

export async function reclaimVideoSegment(
  deps: ReclaimDeps,
): Promise<ReclaimOutcome> {
  const { locks, lockName } = deps;
  if (!locks) return "fixed";
  try {
    return await locks.request(lockName, { ifAvailable: true }, (lock) =>
      lock ? reclaimLocked(deps) : Promise.resolve<ReclaimOutcome>("later"),
    );
  } catch {
    return "later";
  }
}
