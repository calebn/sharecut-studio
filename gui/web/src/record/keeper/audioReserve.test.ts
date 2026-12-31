import { afterEach, describe, expect, it, vi } from "vitest";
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
/** What the page writes at a time. */
const STEP = 8 * 1024 * 1024;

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

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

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

it("is made anew after the take in which audio took it", async () => {
  const { fs, workers } = device();
  const page = await openPage();
  page.wantAudioReserve(BYTES);
  await page.audioReserveReady();
  page.setAudioReserveTake(0);
  await expect(page.audioReserveReady()).resolves.toBe(true);
  const path = page.audioReservePath() ?? "";
  await fs.engine().removeEntry(path);
  await expect(page.audioReserveReady()).resolves.toBe(false);
  expect(workers).toHaveLength(1);
  page.setAudioReserveTake(null);
  await expect(page.audioReserveReady()).resolves.toBe(true);
  expect(fs.bytes(path)).toHaveLength(BYTES);
});

it("gives its room to an audio file that only finds the disk full as it closes", async () => {
  const { fs } = device();
  const page = await openPage();
  const { sharedKeeperSyncWriter } = await import("./syncWriterClient");
  page.wantAudioReserve(BYTES);
  await page.audioReserveReady();
  await expect(page.audioReserveHeld()).resolves.toBe(true);
  const audio = `${DIR}/s1/0/p1/1.wav`;
  const stream = await sharedKeeperSyncWriter().open(audio);
  await stream.write(patternBytes(50, 3), 0);
  fs.inject({
    path: audio,
    op: "flush",
    run: () => {
      throw new DOMException("full", "QuotaExceededError");
    },
  });
  await stream.close();
  expect(fs.bytes(audio)).toEqual(patternBytes(50, 3));
  expect(reserves(fs)).toEqual([]);
  await expect(page.audioReserveHeld()).resolves.toBe(false);
});

describe("written in a take", () => {
  /** Each step seems to take `stepMs`. */
  async function inTake(stepMs: number, started = true) {
    const { fs } = device();
    let clock = 0;
    const speed = { stepMs };
    stubSyncWorkers(fs, { engine: { now: () => (clock += speed.stepMs) } });
    const page = await openPage();
    if (started) page.setAudioReserveTake(0);
    page.wantAudioReserve(2 * STEP + 1);
    return { fs, page, speed };
  }
  const pauses = (timers: { mock: { calls: unknown[][] } }, ms: number) =>
    timers.mock.calls.filter(([, wait]) => wait === ms).length;

  it("leaves the disk time for audio between its steps", async () => {
    const { fs, page } = await inTake(50);
    const timers = vi.spyOn(globalThis, "setTimeout");
    await expect(page.audioReserveReady()).resolves.toBe(true);
    expect(pauses(timers, 200)).toBe(2);
    expect(fs.countOf(`flush ${page.audioReservePath() ?? ""}`)).toBe(3);
  });

  it("goes on so when the take starts in the middle", async () => {
    const { fs, page } = await inTake(50, false);
    const run = () => page.setAudioReserveTake(0);
    fs.inject({ path: "", op: "flush", nth: 2, run });
    const timers = vi.spyOn(globalThis, "setTimeout");
    await expect(page.audioReserveReady()).resolves.toBe(true);
    expect(pauses(timers, 200)).toBe(1);
  });

  it("ends for this take at the first slow step", async () => {
    const { fs, page, speed } = await inTake(1_001);
    await expect(page.audioReserveReady()).resolves.toBe(false);
    expect(fs.diskBytes()).toBe(STEP);
    expect(reserves(fs)).toEqual([]);
    await expect(page.audioReserveReady()).resolves.toBe(false);
    expect(fs.diskBytes()).toBe(STEP);
    // Audio is still being saved right after Stop.
    page.setAudioReserveTake(null);
    await expect(page.audioReserveReady()).resolves.toBe(false);
    expect(fs.diskBytes()).toBe(2 * STEP);
    speed.stepMs = 50;
    page.setAudioReserveTake(1);
    // This page was offline when that take ended.
    page.setAudioReserveTake(2);
    const timers = vi.spyOn(globalThis, "setTimeout");
    await expect(page.audioReserveReady()).resolves.toBe(true);
    expect(pauses(timers, 200)).toBe(2);
  });

  it("is kept when only its last step was slow", async () => {
    const { page } = await inTake(1_001);
    page.wantAudioReserve(STEP);
    await expect(page.audioReserveReady()).resolves.toBe(true);
  });

  it("ends when audio takes it half written", async () => {
    const { fs, page } = await inTake(300);
    const run = () => {
      void fs.engine().removeEntry(page.audioReservePath() ?? "");
    };
    fs.inject({ path: "", op: "open", nth: 2, run });
    await expect(page.audioReserveReady()).resolves.toBe(false);
    expect(fs.diskBytes()).toBe(STEP);
    expect(reserves(fs)).toEqual([]);
  });
});

describe("written again after audio took it, in a take", () => {
  async function taken() {
    const { fs } = device();
    let clock = 0;
    stubSyncWorkers(fs, { engine: { now: () => (clock += 50) } });
    const page = await openPage();
    page.setAudioReserveTake(0);
    page.wantAudioReserve(2 * STEP + 1);
    await page.audioReserveReady();
    const path = page.audioReservePath() ?? "";
    await fs.engine().removeEntry(path);
    await expect(page.audioReserveHeld()).resolves.toBe(false);
    return { fs, page, path };
  }

  it("is whole again, and video may be written", async () => {
    const { fs, page, path } = await taken();
    await expect(page.rebuildAudioReserve()).resolves.toBe("kept");
    expect(fs.bytes(path)).toHaveLength(2 * STEP + 1);
    await expect(page.audioReserveHeld()).resolves.toBe(true);
    expect(page.videoNeedsPath()).toBe(path);
  });

  it("lets no video be written while only part of it is there", async () => {
    const { fs, page, path } = await taken();
    const during: unknown[] = [];
    const run = () => {
      during.push(page.videoNeedsPath());
      void page.audioReserveHeld().then((held) => during.push(held));
    };
    fs.inject({ path, op: "flush", nth: 2, run });
    await expect(page.rebuildAudioReserve()).resolves.toBe("kept");
    expect(during).toEqual([`${path}-rebuilding`, false]);
  });

  it("is left to audio that takes it half written", async () => {
    const { fs, page, path } = await taken();
    const run = () => void fs.engine().removeEntry(path);
    fs.inject({ path, op: "open", nth: 2, run });
    await expect(page.rebuildAudioReserve()).resolves.toBe("no_room");
    expect(reserves(fs)).toEqual([]);
    await expect(page.audioReserveHeld()).resolves.toBe(false);
  });

  it("leaves nothing where there isn't room for all of it", async () => {
    const { fs, page } = await taken();
    fs.setCapacity(fs.usedBytes() + STEP + 1);
    await expect(page.rebuildAudioReserve()).resolves.toBe("no_room");
    expect(reserves(fs)).toEqual([]);
    await expect(page.audioReserveHeld()).resolves.toBe(false);
  });

  it("is given up, not short of room, when the disk is slow", async () => {
    const { fs, page } = await taken();
    let clock = 0;
    stubSyncWorkers(fs, { engine: { now: () => (clock += 1_001) } });
    await expect(page.rebuildAudioReserve()).resolves.toBe("gave_up");
    expect(reserves(fs)).toEqual([]);
  });

  it("isn't written once the camera is off", async () => {
    const { fs, page } = await taken();
    const end = page.wantAudioReserve(2 * STEP + 1);
    await end();
    await expect(page.rebuildAudioReserve()).resolves.toBe("gave_up");
    expect(reserves(fs)).toEqual([]);
  });
});

it("removes what a worker that broke down has written, once it lets go", async () => {
  const { fs, workers } = device();
  const page = await openPage();
  page.wantAudioReserve(BYTES);
  fs.inject({
    path: "",
    op: "flush",
    run: () => workers[0]?.worker.crash(),
  });
  fs.inject({
    path: "",
    op: "removeEntry",
    run: () => {
      throw new DOMException("held", "NoModificationAllowedError");
    },
  });
  await expect(page.audioReserveReady()).resolves.toBe(false);
  expect(reserves(fs)).toEqual([]);
});

it("goes for good before audio is written without a worker", async () => {
  const { fs } = device({ writable: true });
  const page = await openPage();
  const { createOpfsSink: openSink } = await import("./opfsSink");
  page.wantAudioReserve(BYTES);
  await page.audioReserveReady();
  const sink = await openSink({ syncWriter: null, verifyWritable: false });
  fs.log.length = 0;
  await sink.write(`${DIR}/s1/0/p1/0.json`, patternBytes(5, 1));
  expect(
    fs.log.filter((op) => /^(removeEntry .*reserve|writable)/.test(op)),
  ).toEqual([
    expect.stringMatching(/^removeEntry .*audio-reserve/),
    expect.stringMatching(/^writable.write/),
    expect.stringMatching(/^writable.close/),
  ]);
  expect(page.audioReservePath()).toBeUndefined();
  page.setAudioReserveTake(0);
  page.setAudioReserveTake(null);
  await expect(page.audioReserveReady()).resolves.toBe(true);
  expect(reserves(fs)).toEqual([]);
});

it.each(["throws", "short"] as const)(
  "leaves nothing behind where it has no room and a write %s",
  async (fullDisk) => {
    const { fs } = device({ capacity: 1_200_000, fullDisk });
    const page = await openPage();
    page.wantAudioReserve(BYTES);
    await expect(page.audioReserveReady()).resolves.toBe(false);
    expect(reserves(fs)).toEqual([]);
    // The room is free again before the file is synced and closed.
    const steps = fs.log.filter((op) => /^(truncate|flush|close) /.test(op));
    expect(steps[0]).toMatch(/^truncate /);
    // The next preflight doesn't try again, the camera does.
    fs.setCapacity(2 * BYTES);
    await expect(page.audioReserveReady()).resolves.toBe(false);
    page.wantAudioReserve(BYTES);
    await expect(page.audioReserveReady()).resolves.toBe(true);
  },
);

it("stops writing when the camera goes off", async () => {
  const { fs } = device();
  const page = await openPage();
  const end = page.wantAudioReserve(50 * STEP);
  let ended: Promise<void> | undefined;
  const run = () => {
    ended = end();
  };
  fs.inject({ path: "", op: "flush", nth: 2, run });
  await page.audioReserveReady();
  await ended;
  expect(reserves(fs)).toEqual([]);
  expect(fs.diskBytes()).toBe(2 * STEP);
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
