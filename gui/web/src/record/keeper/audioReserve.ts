/**
 * Room on the disk that only audio may use (#6894). No browser tells a page how
 * much is free, so while a guest's camera would be recorded the page holds a
 * file of its own. Audio that finds the disk full takes the file's room, and
 * from then on no video is written (`syncWriterProtocol.ts`).
 *
 * Writing the file competes with audio, so it is done before a take, and after
 * one with care, because audio is still being saved then. In a take it is only
 * written, or finished, when the camera first comes on there.
 */
import { randomUuid } from "../../utils/randomUuid";
import { lockIfFree } from "./lockIfFree";
import { KEEPER_OPFS_ROOT, opfsDirHandle } from "./opfsPath";
import {
  connectSyncWriter,
  inTime,
  type SyncWriterWorker,
} from "./syncWriterConn";
import { contended, isOutOfRoom } from "./syncWriterProtocol";

const PREFIX = ".audio-reserve-";
const BLOCK_BYTES = 1024 * 1024;
const RANDOM_MAX_BYTES = 65_536;
const WORKER_START_MS = 5_000;
/** Written and synced at a time. */
const STEP_BYTES = 8 * BLOCK_BYTES;
/** From the first take on a step takes at least this long (32 MiB/s), */
const CAREFUL_STEP_MS = 250;
/** and one that takes longer than this ends the fill. */
const CAREFUL_STEP_MAX_MS = 1_000;
/** A worker that was ended in the middle of a write lets go of the file late. */
const REMOVE_WAITS_MS = [25, 100, 250, 1_000, 4_000];

const ownName = `${PREFIX}${randomUuid()}`;
const ownPath = `${KEEPER_OPFS_ROOT}/${ownName}`;
const lockName = (name: string) => `sharecut${name}`;

/** Its size while it is wanted, else 0. */
let wantedBytes = 0;
/** One try each time the camera comes on and after each take. */
let mayFill = false;
/** The take that is open. */
let take: number | null = null;
let careful = false;
/** False where audio can't take the room or no page can tell whose file it is. */
let possible = true;
/** This page holds its lock, and does so until it closes. */
let locked = false;
/** Audio took the room, and the file is being written again. */
let rebuilding = false;
/** Kept, because a page that closes gets no time to look the folder up. */
let dir: FileSystemDirectoryHandle | null = null;
let tail: Promise<unknown> = Promise.resolve();

function inOrder<T>(step: () => Promise<T>): Promise<T> {
  const run = tail.then(step);
  tail = run.catch(() => undefined);
  return run;
}

const sleep = (ms: number) =>
  new Promise<void>((resolve) => {
    setTimeout(resolve, ms);
  });

async function folder(create: boolean): Promise<FileSystemDirectoryHandle> {
  const root = await navigator.storage.getDirectory();
  return opfsDirHandle(root, [KEEPER_OPFS_ROOT], create);
}

async function sizeNow(): Promise<number> {
  try {
    const file = await dir?.getFileHandle(ownName);
    return (await file?.getFile())?.size ?? 0;
  } catch {
    return 0;
  }
}

/** One try, made before this returns to its caller. */
async function removeNow(): Promise<void> {
  await dir?.removeEntry(ownName).catch(() => undefined);
}

async function remove(): Promise<void> {
  const held = dir;
  if (!held) return;
  await contended(
    { sleep },
    () => held.removeEntry(ownName),
    REMOVE_WAITS_MS,
  ).catch(() => undefined);
}

function spawn(): SyncWriterWorker | null {
  if (typeof Worker === "undefined") return null;
  return new Worker(new URL("./syncWriter.worker.ts", import.meta.url), {
    type: "module",
    name: "sharecut-audio-reserve",
  }) as unknown as SyncWriterWorker;
}

/** Random bytes, because a file system may store zeros without using room. */
function randomBlock(): Uint8Array<ArrayBuffer> {
  const block = new Uint8Array(BLOCK_BYTES);
  for (let at = 0; at < BLOCK_BYTES; at += RANDOM_MAX_BYTES) {
    crypto.getRandomValues(block.subarray(at, at + RANDOM_MAX_BYTES));
  }
  return block;
}

/**
 * How writing the file ended: whole, short of room (audio taking it counts),
 * or given up for another reason (not wanted, too slow, no worker).
 */
type Filled = "done" | "no_room" | "gave_up";

async function fill(): Promise<Filled> {
  const bytes = wantedBytes;
  const conn = connectSyncWriter(spawn, WORKER_START_MS);
  try {
    if (!conn || (await conn.ready) !== "supported") {
      possible = false;
      return "gave_up";
    }
    dir = await folder(true);
    const block = randomBlock();
    for (let offset = 0; offset < bytes; offset += STEP_BYTES) {
      if (wantedBytes === 0 || !possible) return "gave_up";
      const byteLength = Math.min(STEP_BYTES, bytes - offset);
      const took = await inTime(
        conn,
        byteLength,
        conn.request<number>((id) => ({
          type: "fill",
          id,
          path: ownPath,
          block,
          offset,
          byteLength,
        })),
      );
      if (!careful || offset + byteLength === bytes) continue;
      if (took > CAREFUL_STEP_MAX_MS) return "gave_up";
      await sleep(CAREFUL_STEP_MS - took);
    }
    return "done";
  } catch (error) {
    // Not there for its next step: audio took it.
    const taken = (error as Error).name === "NotFoundError";
    return wantedBytes > 0 && (taken || isOutOfRoom(error))
      ? "no_room"
      : "gave_up";
  } finally {
    conn?.worker.terminate();
  }
}

/** Tells which take is recorded or paused now. */
export function setAudioReserveTake(open: number | null): void {
  if (take !== null && open !== take) mayFill = true;
  take = open;
  careful ||= open !== null;
}

/** The camera is on and would be recorded. Returns what ends that. */
export function wantAudioReserve(bytes: number): () => Promise<void> {
  wantedBytes = bytes;
  mayFill = true;
  return () => {
    wantedBytes = 0;
    const gone = removeNow();
    return inOrder(async () => {
      await gone;
      if (wantedBytes === 0) await remove();
    });
  };
}

/**
 * Makes the reserve if it is wanted, not there whole, and may be written now.
 * False without it: then no video is recorded. Where it can't be made at all
 * (no worker that writes in place, no Web Locks to tell a crashed page's file
 * from a live one's) there is none, and video is recorded without.
 */
export function audioReserveReady(): Promise<boolean> {
  return inOrder(async () => {
    if (wantedBytes === 0 || !possible) return true;
    locked ||= typeof (await lockIfFree(lockName(ownName))) === "function";
    possible = locked;
    if (!possible) return true;
    const mayFillNow = mayFill;
    mayFill = false;
    if ((await sizeNow()) === wantedBytes) return true;
    if (mayFillNow) {
      await clearLeftAudioReserves();
      if ((await fill()) === "done") return true;
    }
    await remove();
    return wantedBytes === 0 || !possible;
  });
}

/** The file, whole or not, while this page may have one. */
export function audioReservePath(): string | undefined {
  return wantedBytes > 0 && possible && locked ? ownPath : undefined;
}

/** The file without which the worker writes no video. */
export function videoNeedsPath(): string | undefined {
  const path = audioReservePath();
  // A file that is partly written again doesn't count, so no such file is named.
  return path && rebuilding ? `${path}-rebuilding` : path;
}

/** Whether video may be written, for where the worker can't look itself. */
export async function audioReserveHeld(): Promise<boolean> {
  if (audioReservePath() === undefined) return true;
  return !rebuilding && (await sizeNow()) > 0;
}

/** "kept" when the file is whole, "no_room" when it doesn't fit now. */
export type Rebuilt = "kept" | "no_room" | "gave_up";

/**
 * Writes the file again after audio took its room. Unless it is whole, nothing
 * of it is left. Audio takes it as before, also while it is written: it is open
 * one step at a time (`fill`).
 */
export function rebuildAudioReserve(): Promise<Rebuilt> {
  return inOrder(async () => {
    if (wantedBytes === 0 || !possible || !locked) return "gave_up";
    if ((await sizeNow()) === wantedBytes) return "kept";
    rebuilding = true;
    try {
      const filled = await fill();
      // Audio may have taken it since the last step.
      if (filled === "done" && (await sizeNow()) === wantedBytes) return "kept";
      await remove();
      if (filled !== "done") return filled;
      return wantedBytes > 0 ? "no_room" : "gave_up";
    } finally {
      rebuilding = false;
    }
  });
}

/**
 * For audio that isn't written by the worker, which alone can hand it the room
 * in the middle of a write: the page does without a reserve from now on.
 */
export function giveUpAudioReserve(): Promise<void> {
  possible = false;
  return removeNow();
}

/** Removes what pages that crashed have left. */
export async function clearLeftAudioReserves(): Promise<void> {
  try {
    const left = await folder(false);
    for await (const [name] of left.entries()) {
      if (!name.startsWith(PREFIX) || name === ownName) continue;
      const release = await lockIfFree(lockName(name));
      if (typeof release !== "function") continue;
      await left.removeEntry(name).catch(() => undefined);
      release();
    }
  } catch {
    // No recordings folder, or no storage.
  }
}

/**
 * The browser's estimate, with the reserve counted as free for audio. It is an
 * upper bound only: Chrome gives what is used plus at most 10 GiB, Safari and
 * Firefox a share of the whole disk. So "low" is true, and "enough" isn't known.
 */
export async function storageUpperBound(): Promise<StorageEstimate | null> {
  const storage = globalThis.navigator?.storage;
  if (typeof storage?.estimate !== "function") return null;
  const { quota, usage } = await storage.estimate();
  if (usage === undefined) return { quota, usage };
  return { quota, usage: Math.max(0, usage - (await sizeNow())) };
}
