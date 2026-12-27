import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { commandLocks } from "../../test/commandLocks";
import { createFakeSyncOpfs } from "../../test/fakeSyncOpfs";
import {
  createSegmentRecordKeeper,
  type OwnedOpfsWriter,
  openOwnedOpfsWriterEntry,
  videoSegmentLockName,
} from "./videoKeeperWriterHelpers";

const DIR = "Sharecut Recordings/s1/0/p1";
const mp4 = (segment: number) => `${DIR}/video-${String(segment)}.mp4`;
const json = (segment: number) => `${DIR}/video-${String(segment)}.json`;
const text = (value: unknown) =>
  new TextEncoder().encode(
    typeof value === "string" ? value : JSON.stringify(value),
  );
const lockName = (segment: number) =>
  videoSegmentLockName("s1", 0, "p1", segment);

const identity = {
  v: 1,
  take: 0,
  segment: 0,
  rung: "1080p30",
  startSec: 5,
} as const;
const facts = { bytes: 3, durationSec: 2, sha256: "a".repeat(64) };

type Fs = ReturnType<typeof createFakeSyncOpfs>;

async function writerOn(
  fs: Fs,
  root: FileSystemDirectoryHandle = fs.root,
): Promise<OwnedOpfsWriter> {
  const entry = await openOwnedOpfsWriterEntry({
    writerKey: "k",
    validSessionId: "s1",
    validParticipantId: "p1",
    validTakeIndex: true,
    takeIndex: 0,
    opfsRoot: root,
    onOpfsDenied: () => undefined,
  });
  return entry!;
}

function mainThread(dir: FileSystemDirectoryHandle): FileSystemDirectoryHandle {
  return Object.assign(Object.create(dir), {
    getDirectoryHandle: async (
      name: string,
      opts?: FileSystemGetDirectoryOptions,
    ) => mainThread(await dir.getDirectoryHandle(name, opts)),
    getFileHandle: async (name: string, opts?: FileSystemGetFileOptions) =>
      Object.assign(await dir.getFileHandle(name, opts), {
        createSyncAccessHandle: undefined,
      }),
    removeEntry: (name: string) => dir.removeEntry(name),
  }) as FileSystemDirectoryHandle;
}

const lockFree = (segment: number) =>
  navigator.locks.request(
    lockName(segment),
    { ifAvailable: true },
    (lock) => lock !== null,
  );

async function record(
  entry: OwnedOpfsWriter,
  segment: number,
  data: Uint8Array,
): Promise<void> {
  const keeper = createSegmentRecordKeeper(entry.records!, 0);
  keeper.opened({
    segmentIndex: segment,
    startSec: 5,
    clockSec: 5,
    atSec: 0,
    rung: "1080p30",
  });
  await entry.writer.append(segment, data);
  await entry.writer.flush(segment);
  await keeper
    .sealed({
      segmentIndex: segment,
      segmentStartedSec: 5,
      segmentEndedSec: 7,
      takeIndex: 0,
      durationSec: 2,
      durableLenBytes: data.length,
      rung: "1080p30",
      sha256: bytesToHex(sha256(data)),
    } as Parameters<typeof keeper.sealed>[0])
    .sealed();
}

beforeEach(() => {
  vi.stubGlobal("navigator", { locks: commandLocks() });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("a guest video segment index", () => {
  it.each([
    ["sent", { ...identity, ...facts, state: "sent", atMs: 1 }],
    ["sealed", { ...identity, ...facts, state: "sealed" }],
    ["stopped", { ...identity, ...facts, state: "stopped", code: "gone" }],
    ["broken", "{"],
  ])(
    "is not reused when its record is %s and the MP4 is gone",
    async (_, stored) => {
      const fs = createFakeSyncOpfs({ writable: true });
      fs.seed(json(0), text(stored));
      const { writer } = await writerOn(fs);

      await expect(writer.open(0, "avc1")).resolves.toBe(1);
      expect(fs.exists(mp4(0))).toBe(false);
      await writer.closeAll();
    },
  );

  it.each([
    ["an open record", { ...identity, state: "open" }],
    ["no record", null],
  ])("is used again for an empty MP4 with %s", async (_, stored) => {
    const fs = createFakeSyncOpfs({ writable: true });
    fs.seed(mp4(0), new Uint8Array(0));
    if (stored) fs.seed(json(0), text(stored));
    const { writer } = await writerOn(fs);

    await expect(writer.open(0, "avc1")).resolves.toBe(0);
    await writer.closeAll();
  });

  it("is never shared by two writers on one disk", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    const first = await writerOn(fs);
    const second = await writerOn(fs);

    const a = (await first.writer.open(0, "avc1")) as number;
    const b = (await second.writer.open(0, "avc1")) as number;
    await first.writer.append(a, new Uint8Array([1, 1, 1]));
    await second.writer.append(b, new Uint8Array([2, 2]));
    await first.writer.flush(a);
    await second.writer.flush(b);

    expect([a, b]).toEqual([0, 1]);
    expect(fs.bytes(mp4(0))).toEqual(new Uint8Array([1, 1, 1]));
    expect(fs.bytes(mp4(1))).toEqual(new Uint8Array([2, 2]));
    await first.writer.closeAll();
    await second.writer.closeAll();
  });

  it("is skipped by the same page once its MP4 was removed", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    const entry = await writerOn(fs, mainThread(fs.root));
    await entry.writer.open(0, "avc1");
    await record(entry, 0, new Uint8Array([1, 2, 3]));
    await waitFor(async () => expect(await lockFree(0)).toBe(true));
    await (await entry.records!.openDir()).removeEntry("video-0.mp4");

    await expect(entry.writer.open(0, "avc1")).resolves.toBe(1);
    expect(fs.exists(mp4(0))).toBe(false);
    await entry.writer.closeAll();
  });

  it("is skipped while something else holds its lock", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    let done: () => void = () => undefined;
    const salvage = navigator.locks.request(
      lockName(0),
      () =>
        new Promise<void>((resolve) => {
          done = resolve;
        }),
    );
    const { writer } = await writerOn(fs);

    await expect(writer.open(0, "avc1")).resolves.toBe(1);
    expect(fs.exists(mp4(0))).toBe(false);
    done();
    await salvage;
    await writer.closeAll();
  });

  it("is locked from open until the sealed record is written", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    const entry = await writerOn(fs);
    await entry.writer.open(0, "avc1");
    expect(await lockFree(0)).toBe(false);

    await record(entry, 0, new Uint8Array([1, 2, 3]));
    await waitFor(async () => expect(await lockFree(0)).toBe(true));
    expect(
      JSON.parse(new TextDecoder().decode(fs.bytes(json(0))!)),
    ).toMatchObject({ state: "sealed" });
    await entry.writer.closeAll();
  });

  it("is unlocked when the file cannot be opened", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    fs.inject({
      path: mp4(0),
      op: "getFileHandle",
      survive: true,
    });
    const { writer } = await writerOn(fs);

    await expect(writer.open(0, "avc1")).rejects.toThrow("fake crash");
    await waitFor(async () => expect(await lockFree(0)).toBe(true));
  });

  it("is unlocked by closeAll when nothing recorded it", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    const { writer } = await writerOn(fs);
    await writer.open(0, "avc1");
    expect(await lockFree(0)).toBe(false);

    await writer.closeAll();
    await waitFor(async () => expect(await lockFree(0)).toBe(true));
  });

  it.each([
    ["there is no lock manager", {}],
    [
      "the lock manager refuses",
      { locks: { request: () => Promise.reject(new Error("denied")) } },
    ],
  ])("is still read from its record when %s", async (_, stub) => {
    vi.stubGlobal("navigator", stub);
    const fs = createFakeSyncOpfs({ writable: true });
    fs.seed(json(0), text({ ...identity, ...facts, state: "sealed" }));
    const { writer } = await writerOn(fs);

    await expect(writer.open(0, "avc1")).resolves.toBe(1);
    await writer.closeAll();
  });

  it("is not guessed when the folder cannot be opened", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    const broken = Object.assign(Object.create(fs.root), {
      getDirectoryHandle: async () => {
        throw new DOMException("disk", "UnknownError");
      },
    }) as FileSystemDirectoryHandle;
    const { writer } = await writerOn(fs, broken);

    await expect(writer.open(0, "avc1")).rejects.toThrow("disk");
    await waitFor(async () => expect(await lockFree(0)).toBe(true));
  });
});
