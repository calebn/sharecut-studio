/**
 * Room on the disk that only audio may use (#6894). No browser tells a page how
 * much is free, so while a guest's camera would be recorded the page holds a
 * file of its own. Audio that finds the disk full takes the file's room, and
 * from then on no video is written (`syncWriterProtocol.ts`).
 */
import { randomUuid } from "../../utils/randomUuid";
import { lockIfFree } from "./lockIfFree";
import { KEEPER_OPFS_ROOT, opfsDirHandle } from "./opfsPath";
import {
  connectSyncWriter,
  inTime,
  type SyncWriterWorker,
} from "./syncWriterConn";
import type { SyncWriterInMsg } from "./syncWriterProtocol";

const PREFIX = ".audio-reserve-";
const BLOCK_BYTES = 1024 * 1024;
const RANDOM_MAX_BYTES = 65_536;
const WORKER_START_MS = 5_000;

const ownName = `${PREFIX}${randomUuid()}`;
const ownPath = `${KEEPER_OPFS_ROOT}/${ownName}`;
const lockName = (name: string) => `sharecut${name}`;

/** Its size while the camera is on and would be recorded, else 0. */
let wantedBytes = 0;
/** The file is there, or on its way. */
let present = false;
/** This page holds its lock, and does so until it closes. */
let locked = false;
let tail: Promise<unknown> = Promise.resolve();

function inOrder<T>(step: () => Promise<T>): Promise<T> {
  const run = tail.then(step);
  tail = run.catch(() => undefined);
  return run;
}

async function folder(): Promise<FileSystemDirectoryHandle> {
  const root = await navigator.storage.getDirectory();
  return opfsDirHandle(root, [KEEPER_OPFS_ROOT], false);
}

async function sizeNow(): Promise<number> {
  try {
    const file = await (await folder()).getFileHandle(ownName);
    return (await file.getFile()).size;
  } catch {
    return 0;
  }
}

async function remove(): Promise<void> {
  present = false;
  try {
    await (await folder()).removeEntry(ownName);
  } catch {
    // It isn't there, or the next page removes it.
  }
}

function spawn(): SyncWriterWorker | null {
  if (typeof Worker === "undefined") return null;
  return new Worker(new URL("./syncWriter.worker.ts", import.meta.url), {
    type: "module",
    name: "sharecut-audio-reserve",
  }) as unknown as SyncWriterWorker;
}

/** Random bytes, because a file system may store zeros without using room. */
function randomBlock(): Uint8Array {
  const block = new Uint8Array(BLOCK_BYTES);
  for (let at = 0; at < BLOCK_BYTES; at += RANDOM_MAX_BYTES) {
    crypto.getRandomValues(block.subarray(at, at + RANDOM_MAX_BYTES));
  }
  return block;
}

async function fill(): Promise<"whole" | "failed" | "no_worker"> {
  const bytes = wantedBytes;
  const conn = connectSyncWriter(spawn, WORKER_START_MS);
  if (!conn) return "no_worker";
  if ((await conn.ready) !== "supported") {
    conn.worker.terminate();
    return "no_worker";
  }
  // Any request may have to sync all that was written before it.
  const ask = (
    build: (id: number) => SyncWriterInMsg,
    transfer?: Transferable[],
  ) => inTime(conn, bytes, conn.request(build, transfer));
  try {
    await ask((id) => ({ type: "open", id, path: ownPath }));
    const block = randomBlock();
    for (let offset = 0; offset < bytes; offset += BLOCK_BYTES) {
      if (wantedBytes === 0) throw new Error("The camera was turned off");
      const part = block.slice(0, bytes - offset).buffer as ArrayBuffer;
      await ask((id) => ({ type: "write", id, bytes: part, offset }), [part]);
    }
    await ask((id) => ({ type: "flush", id }));
    return "whole";
  } catch {
    // Before the close, which would first sync what the disk can't hold.
    await ask((id) => ({ type: "truncate", id, byteLength: 0 })).catch(
      () => undefined,
    );
    return "failed";
  } finally {
    await ask((id) => ({ type: "close", id })).catch(() => undefined);
    conn.worker.terminate();
  }
}

/** The camera is on and would be recorded. Returns what ends that. */
export function wantAudioReserve(bytes: number): () => Promise<void> {
  wantedBytes = bytes;
  return () => {
    wantedBytes = 0;
    return inOrder(async () => {
      if (wantedBytes === 0) await remove();
    });
  };
}

/**
 * Makes the reserve if it is wanted and not there whole. False when the device
 * has no room for it. Where it can't be made at all (no worker that writes in
 * place, no Web Locks to tell a crashed page's file from a live one's) there is
 * none, and video is recorded without.
 */
export function audioReserveReady(): Promise<boolean> {
  return inOrder(async () => {
    if (wantedBytes === 0) return true;
    locked ||= typeof (await lockIfFree(lockName(ownName))) === "function";
    if (!locked) return true;
    present = true;
    if ((await sizeNow()) === wantedBytes) return true;
    await clearLeftAudioReserves();
    const filled = await fill();
    if (filled !== "whole") await remove();
    return filled !== "failed";
  });
}

export function audioReservePath(): string | undefined {
  return wantedBytes > 0 && present ? ownPath : undefined;
}

/** Removes what pages that crashed have left. */
export async function clearLeftAudioReserves(): Promise<void> {
  try {
    const dir = await folder();
    for await (const [name] of dir.entries()) {
      if (!name.startsWith(PREFIX) || name === ownName) continue;
      const release = await lockIfFree(lockName(name));
      if (typeof release !== "function") continue;
      await dir.removeEntry(name).catch(() => undefined);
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
  if (usage === undefined || !audioReservePath()) return { quota, usage };
  return { quota, usage: Math.max(0, usage - (await sizeNow())) };
}
