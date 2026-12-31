import type { VideoSegmentStatus } from "../../types/api.generated";
import { sharedVideoFiles } from "./videoFiles";
import {
  type createSegmentRecorder,
  readVideoSegmentRecord,
  type SegmentFacts,
  type SegmentIdentity,
} from "./videoSegmentRecord";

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

/**
 * Whether the host saved exactly these bytes and checked them, on the timeline
 * or not. Enough to free a copy only when the device has no room for more.
 */
export function hostHolds(
  row: VideoSegmentStatus | undefined,
  facts: SegmentFacts,
): boolean {
  return (
    row?.on_host === true &&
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
  /** The copy goes for room, so the record says so for a later load of the page. */
  readonly freeing?: boolean;
};

const isMissing = (error: unknown): boolean =>
  error instanceof DOMException && error.name === "NotFoundError";

async function reclaimLocked(deps: ReclaimDeps): Promise<ReclaimOutcome> {
  const { identity, facts, signal, confirm, mayRun } = deps;
  const go = () => !signal.aborted && mayRun();
  const dir = await deps.openDir();
  const recorded = async () => {
    const stored = await readVideoSegmentRecord(dir, identity.segment);
    if (stored.kind !== "record") return null;
    const { record } = stored;
    return record.state !== "open" &&
      record.take === identity.take &&
      record.sha256 === facts.sha256 &&
      record.bytes === facts.bytes
      ? record
      : null;
  };
  let record = await recorded();
  if (record?.state === "sealed") {
    await deps.recorder.sent(identity, facts);
    record = await recorded();
  }
  if (record?.state !== "sent") return "fixed";
  const unplaced = record.unplaced === true;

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
  const digest = await sharedVideoFiles().digest(file, () => {
    if (!go()) throw new Error("The copy may not be removed now");
  });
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
  const markFreed = async (stillUnplaced: boolean) => {
    if (deps.freeing) {
      await deps.recorder.sent(identity, facts, stillUnplaced, true);
    }
  };
  // While the file is here, a piece the host could not add stays marked.
  await markFreed(unplaced);
  try {
    await dir.removeEntry(name);
    // Again: on a full disk the first may not have been written.
    await markFreed(false);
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
