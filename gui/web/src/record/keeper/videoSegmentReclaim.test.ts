import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { describe, expect, it, vi } from "vitest";
import { commandLocks } from "../../test/commandLocks";
import { createFakeSyncOpfs } from "../../test/fakeSyncOpfs";
import { statusRow } from "../../test/videoSend";
import type { VideoSegmentStatus } from "../../types/api.generated";
import {
  hostKeeps,
  type ReclaimOutcome,
  reclaimVideoSegment,
} from "./videoSegmentReclaim";
import { createSegmentRecorder } from "./videoSegmentRecord";

vi.mock("./videoUploadPacer", () => ({ VIDEO_UPLOAD_PART_BYTES: 5 }));

const DIR = "seg";
const MP4 = `${DIR}/video-0.mp4`;
const JSON_PATH = `${DIR}/video-0.json`;
const NEXT = `${DIR}/video-1.mp4`;
const LOCK = "sharecut-video:s1:0:p1:0";
const bytes = new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8]);
const identity = {
  v: 1,
  take: 0,
  segment: 0,
  rung: "1080p30",
  startSec: 5,
} as const;
const factsOf = (data: Uint8Array) => ({
  bytes: data.length,
  durationSec: 2,
  sha256: bytesToHex(sha256(data)),
});
const facts = factsOf(bytes);
const sent = { ...identity, ...facts, state: "sent", atMs: 1 };
const encode = (value: unknown) =>
  new TextEncoder().encode(
    typeof value === "string" ? value : JSON.stringify(value),
  );

const row = (over: Partial<VideoSegmentStatus> = {}): VideoSegmentStatus => ({
  ...statusRow(
    {
      segment: { ...identity, ...facts },
      read: async () => new Uint8Array(),
      durable: true,
    },
    "landed",
  ),
  ...over,
});

function setup(options: { data?: Uint8Array; record?: unknown } = {}) {
  const data = options.data ?? bytes;
  const fs = createFakeSyncOpfs({ writable: true });
  fs.seed(MP4, data);
  fs.seed(NEXT, bytes);
  const stored = options.record === undefined ? sent : options.record;
  if (stored !== null) fs.seed(JSON_PATH, encode(stored));
  const openDir = () => fs.root.getDirectoryHandle(DIR);
  const locks = commandLocks();
  const controller = new AbortController();
  const state = { mayRun: true };
  const confirm = vi.fn(async () => true);
  const run = (
    over: Partial<Parameters<typeof reclaimVideoSegment>[0]> = {},
  ): Promise<ReclaimOutcome> =>
    reclaimVideoSegment({
      openDir,
      lockName: LOCK,
      locks,
      identity,
      facts: factsOf(data),
      recorder: createSegmentRecorder({ path: DIR, dir: openDir() }),
      confirm,
      mayRun: () => state.mayRun,
      signal: controller.signal,
      ...over,
    });
  const record = () =>
    JSON.parse(new TextDecoder().decode(fs.bytes(JSON_PATH)!));
  return { fs, locks, controller, state, confirm, run, record, openDir };
}

type Setup = ReturnType<typeof setup>;

async function keeps(h: Setup, outcome: ReclaimOutcome, before = bytes) {
  await expect(h.run()).resolves.toBe(outcome);
  expect(h.fs.bytes(MP4)).toEqual(before);
}

describe("hostKeeps", () => {
  it("is true only for a landed, kept row with the sent bytes", () => {
    expect(hostKeeps(row(), facts)).toBe(true);
  });

  it.each([
    ["a sent row", row({ state: "sent" })],
    ["a staged row", row({ state: "staged" })],
    ["a land_failed row", row({ state: "land_failed" })],
    ["a refused row", row({ state: "refused" })],
    ["a discarded row", row({ state: "discarded" })],
    ["no row", undefined],
    ["kept false", row({ kept: false })],
    ["kept missing", { ...row(), kept: undefined as unknown as boolean }],
    ["another digest", row({ file_sha256: "b".repeat(64) })],
    ["another length", row({ byte_length: bytes.length + 1 })],
  ])("is false for %s", (_, value) => {
    expect(hostKeeps(value, facts)).toBe(false);
  });
});

describe("reclaimVideoSegment", () => {
  it("removes exactly the MP4, under the segment lock, once", async () => {
    const h = setup();
    let free: boolean | null = null;
    h.confirm.mockImplementation(async () => {
      free = await h.locks.request(
        LOCK,
        { ifAvailable: true },
        (lock) => lock !== null,
      );
      return true;
    });
    await expect(h.run()).resolves.toBe("removed");
    expect(free).toBe(false);
    expect([...h.fs.files().keys()].sort()).toEqual([JSON_PATH, NEXT]);
    expect(h.record()).toEqual(sent);
    await expect(h.run()).resolves.toBe("gone");
  });

  it("marks a sealed record sent before it removes the MP4", async () => {
    const h = setup({ record: { ...identity, ...facts, state: "sealed" } });
    await expect(h.run()).resolves.toBe("removed");
    expect(h.record()).toMatchObject({ ...identity, ...facts, state: "sent" });
  });

  it("keeps the file when a sealed record cannot be marked sent", async () => {
    const h = setup({ record: { ...identity, ...facts, state: "sealed" } });
    for (let i = 0; i < 2; i += 1) {
      h.fs.inject({ path: JSON_PATH, op: "writable.close", survive: true });
    }
    await keeps(h, "fixed");
  });

  it("keeps the file without a lock manager", async () => {
    const h = setup();
    await expect(h.run({ locks: null })).resolves.toBe("fixed");
    expect(h.fs.bytes(MP4)).toEqual(bytes);
  });

  it("keeps the file while another holds its lock", async () => {
    const h = setup();
    let release: () => void = () => undefined;
    void h.locks.request(
      LOCK,
      () =>
        new Promise<void>((resolve) => {
          release = resolve;
        }),
    );
    await keeps(h, "later");
    release();
  });

  it.each([
    ["no record", null],
    ["a broken record", "{"],
    ["an open record", { ...identity, state: "open" }],
    ["a stopped record", { ...sent, state: "stopped", code: "gone" }],
    ["a record of another take", { ...sent, take: 1 }],
    ["a record with another digest", { ...sent, sha256: "b".repeat(64) }],
    ["a record with another length", { ...sent, bytes: 9 }],
  ])("keeps the file with %s", async (_, record) => {
    const h = setup({ record });
    const json = h.fs.bytes(JSON_PATH);
    await keeps(h, "fixed");
    expect(h.fs.bytes(JSON_PATH)).toEqual(json);
  });

  it.each([
    ["longer", new Uint8Array([...bytes, 9])],
    ["shorter", bytes.subarray(0, 7)],
    ["the same size with one byte changed", new Uint8Array(8).fill(1)],
  ])("keeps a file that is %s than what was sent", async (_, file) => {
    const h = setup();
    h.fs.seed(MP4, file);
    await keeps(h, "fixed", file);
  });

  it("does not hash a file of another size", async () => {
    const h = setup();
    h.fs.seed(MP4, bytes.subarray(0, 7));
    await h.run();
    expect(h.fs.countOf(`file.read ${MP4}`)).toBe(0);
  });

  it.each([
    [
      "the room goes live",
      (h: Setup) => {
        h.state.mayRun = false;
      },
    ],
    ["the scope is aborted", (h: Setup) => h.controller.abort()],
  ])("stops hashing and keeps the file when %s", async (_, stop) => {
    const h = setup();
    h.fs.inject({ path: MP4, op: "file.read", run: () => stop(h) });
    await keeps(h, "later");
    expect(h.fs.countOf(`file.read ${MP4}`)).toBe(1);
    expect(h.confirm).not.toHaveBeenCalled();
  });

  it.each([
    ["the host no longer keeps it", async () => false],
    [
      "the status check fails",
      async () => {
        throw new Error("offline");
      },
    ],
  ])("keeps the file when %s", async (_, confirm) => {
    const h = setup();
    h.confirm.mockImplementation(confirm);
    await keeps(h, "later");
  });

  it.each([
    [
      "the room goes live",
      (h: Setup) => {
        h.state.mayRun = false;
      },
    ],
    ["the scope is aborted", (h: Setup) => h.controller.abort()],
  ])("keeps the file when %s during the status check", async (_, stop) => {
    const h = setup();
    h.confirm.mockImplementation(async () => {
      stop(h);
      return true;
    });
    await keeps(h, "later");
  });

  it.each([
    ["rewritten", bytes],
    ["resized", bytes.subarray(0, 7)],
  ])("keeps a file %s after the hash", async (_, file) => {
    const h = setup();
    h.confirm.mockImplementation(async () => {
      h.fs.seed(MP4, file);
      return true;
    });
    await keeps(h, "later", file);
  });

  it("keeps the file for later when it cannot be removed", async () => {
    const h = setup();
    h.fs.hold(MP4);
    await keeps(h, "later");
  });

  it("keeps a piece the host could not add marked while its file cannot go", async () => {
    const h = setup({ record: { ...sent, unplaced: true } });
    h.fs.hold(MP4);
    await expect(h.run({ freeing: true })).resolves.toBe("later");
    expect(h.record()).toMatchObject({ unplaced: true });
  });

  it("drops the mark once the file is removed for room", async () => {
    const h = setup({ record: { ...sent, unplaced: true } });
    await expect(h.run({ freeing: true })).resolves.toBe("removed");
    expect(h.record()).toMatchObject({ freed: true });
    expect(h.record()).not.toHaveProperty("unplaced");
  });

  it("is gone when the MP4 vanishes just before the delete", async () => {
    const h = setup();
    const openDir = async () =>
      Object.assign(Object.create(await h.openDir()), {
        getFileHandle: async (name: string) =>
          (await h.openDir()).getFileHandle(name),
        removeEntry: async () => {
          throw new DOMException("gone", "NotFoundError");
        },
      }) as FileSystemDirectoryHandle;
    await expect(h.run({ openDir })).resolves.toBe("gone");
  });

  it("keeps the file for later when the folder cannot be opened", async () => {
    const h = setup();
    const openDir = async () => {
      throw new DOMException("disk", "UnknownError");
    };
    await expect(h.run({ openDir })).resolves.toBe("later");
    expect(h.fs.bytes(MP4)).toEqual(bytes);
  });
});
