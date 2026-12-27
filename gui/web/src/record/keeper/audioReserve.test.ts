import { afterEach, expect, it, vi } from "vitest";
import { commandLocks } from "../../test/commandLocks";
import {
  createFakeSyncOpfs,
  type FakeSyncOpfsOptions,
  patternBytes,
} from "../../test/fakeSyncOpfs";
import { stubSyncWorkers } from "../../test/fakeSyncWorker";
import { scanAllOriginKeepers } from "../upload/recovery";
import { pruneExpiredKeeperWavs } from "./maintenance";
import { createOpfsSink } from "./opfsSink";
import { lastUnsentVideoTake, listOriginVideo } from "./videoCopies";

const DIR = "Sharecut Recordings";
const BYTES = 1_500_000;

function device(options: FakeSyncOpfsOptions = {}) {
  const fs = createFakeSyncOpfs({ workerOnly: true, ...options });
  fs.seed(`${DIR}/s1/0/p1/0.wav`, patternBytes(100, 1));
  const locks = commandLocks();
  const estimate = async () => ({ quota: 9_000_000, usage: fs.usedBytes() });
  vi.stubGlobal("navigator", { locks, storage: { ...fs.storage, estimate } });
  return { fs, locks, workers: stubSyncWorkers(fs) };
}

/** Another load of the page: the module's state is the page's. */
async function openPage() {
  vi.resetModules();
  return import("./audioReserve");
}

const reserves = (fs: ReturnType<typeof device>["fs"]) =>
  fs.names(DIR).filter((name) => name.startsWith(".audio-reserve-"));

afterEach(() => vi.unstubAllGlobals());

it("holds real bytes while the camera is on, and lets them go after", async () => {
  const { fs, workers } = device();
  const page = await openPage();
  await expect(page.audioReserveReady()).resolves.toBe(true);
  expect(reserves(fs)).toEqual([]);

  const end = page.wantAudioReserve(BYTES);
  await expect(page.audioReserveReady()).resolves.toBe(true);
  const path = page.audioReservePath() ?? "";
  expect(reserves(fs)).toEqual([path.replace(`${DIR}/`, "")]);
  const held = fs.bytes(path) ?? new Uint8Array();
  expect(held).toHaveLength(BYTES);
  expect(new Set(held.subarray(0, 65_536)).size).toBe(256);

  await expect(page.audioReserveReady()).resolves.toBe(true);
  expect(workers).toHaveLength(1);

  await end();
  expect(page.audioReservePath()).toBeUndefined();
  expect(reserves(fs)).toEqual([]);
});

it("is made anew after audio took it", async () => {
  const { fs } = device();
  const page = await openPage();
  page.wantAudioReserve(BYTES);
  await page.audioReserveReady();
  const path = page.audioReservePath() ?? "";
  await fs.engine().removeEntry(path);
  await expect(page.audioReserveReady()).resolves.toBe(true);
  expect(fs.bytes(path)).toHaveLength(BYTES);
});

it.each(["throws", "short"] as const)(
  "leaves nothing behind where it has no room and a write %s",
  async (fullDisk) => {
    const { fs } = device({ capacity: 1_200_000, fullDisk });
    const page = await openPage();
    page.wantAudioReserve(BYTES);
    await expect(page.audioReserveReady()).resolves.toBe(false);
    expect(page.audioReservePath()).toBeUndefined();
    expect(reserves(fs)).toEqual([]);
    // The room is free again before the file is synced and closed.
    const steps = fs.log.filter((op) => /^(truncate|flush|close) /.test(op));
    expect(steps[0]).toMatch(/^truncate /);
  },
);

it("stops writing when the camera goes off", async () => {
  const { fs } = device();
  const page = await openPage();
  const end = page.wantAudioReserve(50 * BYTES);
  let ended: Promise<void> | undefined;
  const run = () => {
    ended = end();
  };
  fs.inject({ path: "", op: "write", nth: 2, run });
  await page.audioReserveReady();
  await ended;
  expect(reserves(fs)).toEqual([]);
  expect(fs.diskBytes()).toBeLessThan(3 * BYTES);
});

it("removes what a crashed page left, not a live page's", async () => {
  const { fs } = device();
  const live = await openPage();
  live.wantAudioReserve(BYTES);
  await live.audioReserveReady();
  const kept = reserves(fs);
  fs.seed(`${DIR}/.audio-reserve-crashed`, patternBytes(10, 1));

  const next = await openPage();
  await next.clearLeftAudioReserves();
  expect(reserves(fs)).toEqual(kept);

  const end = next.wantAudioReserve(BYTES);
  await next.audioReserveReady();
  expect(reserves(fs)).toHaveLength(2);
  await end();
  expect(reserves(fs)).toEqual(kept);
});

it("does without where no worker can write or no lock can be held", async () => {
  const { fs } = device();
  const storage = fs.storage;
  vi.stubGlobal("navigator", { storage });
  const lockless = await openPage();
  lockless.wantAudioReserve(BYTES);
  await expect(lockless.audioReserveReady()).resolves.toBe(true);
  expect(lockless.audioReservePath()).toBeUndefined();

  vi.stubGlobal("navigator", { storage, locks: commandLocks() });
  stubSyncWorkers(fs, { supported: false });
  const workerless = await openPage();
  workerless.wantAudioReserve(BYTES);
  await expect(workerless.audioReserveReady()).resolves.toBe(true);
  expect(workerless.audioReservePath()).toBeUndefined();
  expect(reserves(fs)).toEqual([]);
});

it("counts as free in the estimate", async () => {
  device();
  const page = await openPage();
  await expect(page.storageUpperBound()).resolves.toEqual({
    quota: 9_000_000,
    usage: 100,
  });
  page.wantAudioReserve(BYTES);
  await page.audioReserveReady();
  await expect(page.storageUpperBound()).resolves.toMatchObject({ usage: 100 });
});

it("is no recording to anything that looks for some", async () => {
  const { fs, locks } = device();
  const page = await openPage();
  page.wantAudioReserve(BYTES);
  await page.audioReserveReady();
  const kept = reserves(fs);
  fs.log.length = 0;

  const sink = await createOpfsSink({ verifyWritable: false });
  const found = await scanAllOriginKeepers(sink);
  expect(found.map((file) => file.sessionId)).toEqual(["s1"]);
  const signal = new AbortController().signal;
  const where = { root: fs.root, locks, signal };
  await expect(listOriginVideo(where)).resolves.toMatchObject({
    copies: [],
    complete: true,
  });
  await expect(
    lastUnsentVideoTake({ ...where, participantId: "p1" }),
  ).resolves.toBeNull();
  const muchLater = Date.now() + 365 * 24 * 3_600_000;
  await pruneExpiredKeeperWavs(sink, () => true, muchLater);

  expect(reserves(fs)).toEqual(kept);
  expect(fs.log.filter((op) => op.includes(".audio-reserve-"))).toEqual([]);
});
