import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { afterEach, describe, expect, it, vi } from "vitest";
import { commandLocks } from "../../test/commandLocks";
import {
  createFakeSyncOpfs,
  type FakeSyncOpfs,
  unreadableTake,
} from "../../test/fakeSyncOpfs";
import {
  copyHoldMs,
  listDeviceVideo,
  listOriginVideo,
  type VideoCopy,
  videoCopyName,
} from "./videoCopies";
import { reclaimVideoSegment } from "./videoSegmentReclaim";
import { createSegmentRecorder } from "./videoSegmentRecord";

const ROOT = "Sharecut Recordings/s1";
const dirOf = (take: number, person = "p1") => `${ROOT}/${take}/${person}`;
const lockOf = (take: number, segment: number) =>
  `sharecut-video:s1:${take}:p1:${segment}`;
const data = new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8]);
const digest = bytesToHex(sha256(data));

type State = "open" | "sealed" | "sent" | "stopped";

const record = (
  take: number,
  segment: number,
  state: State,
  over: Record<string, unknown> = {},
) =>
  new TextEncoder().encode(
    JSON.stringify({
      v: 1,
      take,
      segment,
      rung: "1080p30",
      startSec: 300,
      state,
      ...(state === "open"
        ? {}
        : { bytes: data.length, durationSec: 2, sha256: digest }),
      ...(state === "sent" ? { atMs: 1 } : {}),
      ...(state === "stopped" ? { code: "video_segment_conflict" } : {}),
      ...over,
    }),
  );

function seed(
  fs: FakeSyncOpfs,
  take: number,
  segment: number,
  json: Uint8Array | null,
  file: Uint8Array = data,
  person = "p1",
) {
  fs.seed(`${dirOf(take, person)}/video-${segment}.mp4`, file);
  if (json) fs.seed(`${dirOf(take, person)}/video-${segment}.json`, json);
}

const list = (
  root: FileSystemDirectoryHandle,
  locks: LockManager | null = commandLocks(),
) =>
  listDeviceVideo({
    root,
    sessionId: "s1",
    participantId: "p1",
    locks,
    signal: new AbortController().signal,
  });

const keys = (copies: readonly VideoCopy[]) => copies.map((copy) => copy.key);

const bytesOf = async (blob: Blob) => new Uint8Array(await blob.arrayBuffer());

async function ready(copy: VideoCopy) {
  const opened = await copy.open();
  if (opened.kind !== "ready") throw new Error(opened.kind);
  return opened;
}

afterEach(() => {
  vi.useRealTimers();
});

describe("listDeviceVideo", () => {
  it("lists every unsent piece by take and segment", async () => {
    const fs = createFakeSyncOpfs();
    seed(fs, 1, 0, record(1, 0, "sealed"));
    seed(fs, 0, 2, record(0, 2, "stopped"));
    seed(fs, 0, 0, record(0, 0, "open"));
    seed(fs, 0, 1, new TextEncoder().encode("not json"));
    seed(fs, 0, 3, null);
    seed(fs, 0, 4, record(9, 4, "sealed"));

    const result = await list(fs.root);

    expect(keys(result.copies)).toEqual([
      "0:0",
      "0:1",
      "0:2",
      "0:3",
      "0:4",
      "1:0",
    ]);
    expect(result.complete).toBe(true);
    expect(result.copies.map((copy) => copy.span)).toEqual([
      null,
      null,
      { startSec: 300, durationSec: 2 },
      null,
      null,
      { startSec: 300, durationSec: 2 },
    ]);
  });

  it("omits sent, discarded and empty pieces and other people and sessions", async () => {
    const fs = createFakeSyncOpfs();
    seed(fs, 0, 0, record(0, 0, "sent"));
    seed(fs, 0, 1, record(0, 1, "stopped", { code: "discarded" }));
    seed(fs, 0, 2, record(0, 2, "stopped", { code: "take_discarded" }));
    seed(fs, 0, 3, record(0, 3, "sealed"), new Uint8Array());
    seed(fs, 0, 4, record(0, 4, "sealed"), data, "p2");
    fs.seed("Sharecut Recordings/s2/0/p1/video-5.mp4", data);
    fs.seed(`${dirOf(0)}/video-6.json`, record(0, 6, "sent"));

    const result = await list(fs.root);

    expect(result.copies).toEqual([]);
    expect([...result.sent]).toEqual(["0:0", "0:6"]);
    expect(result.complete).toBe(true);
  });

  it("offers a sent piece the host could not add", async () => {
    const fs = createFakeSyncOpfs();
    seed(fs, 0, 0, record(0, 0, "sent", { unplaced: true }));

    const result = await list(fs.root);

    expect(keys(result.copies)).toEqual(["0:0"]);
    expect(result.copies[0]?.unplaced).toBe(true);
    expect([...result.sent]).toEqual([]);
    const opened = await ready(result.copies[0] as VideoCopy);
    expect(await bytesOf(opened.blob)).toEqual(data);
    opened.release();
  });

  it("is empty and complete with no folder", async () => {
    const result = await list(createFakeSyncOpfs().root);

    expect(result).toEqual({ copies: [], sent: new Set(), complete: true });
  });

  it("keeps the other takes when one cannot be read", async () => {
    const fs = createFakeSyncOpfs();
    seed(fs, 0, 0, record(0, 0, "sealed"));
    seed(fs, 1, 0, record(1, 0, "sealed"));

    const result = await list(unreadableTake(fs.root, "0"));

    expect(keys(result.copies)).toEqual(["1:0"]);
    expect(result.complete).toBe(false);
  });

  it("offers the other pieces of a take when one cannot be read", async () => {
    const fs = createFakeSyncOpfs();
    seed(fs, 0, 0, record(0, 0, "sealed"));
    seed(fs, 0, 1, record(0, 1, "sealed"));
    seed(fs, 0, 2, record(0, 2, "sealed"));
    fs.inject({
      path: "video-1.mp4",
      op: "getFile",
      run: () => {
        throw new DOMException("disk", "NotReadableError");
      },
    });

    const result = await list(fs.root);

    expect(keys(result.copies)).toEqual(["0:0", "0:2"]);
    expect(result.complete).toBe(false);
  });

  it("says a piece is being written only under an exclusive holder", async () => {
    const fs = createFakeSyncOpfs();
    const locks = commandLocks();
    seed(fs, 0, 0, record(0, 0, "open"));
    seed(fs, 0, 1, record(0, 1, "sealed"));
    let release: () => void = () => undefined;
    void locks.request(
      lockOf(0, 0),
      () => new Promise<void>((done) => (release = done)),
    );
    let unshare: () => void = () => undefined;
    void locks.request(
      lockOf(0, 1),
      { mode: "shared" },
      () => new Promise<void>((done) => (unshare = done)),
    );
    await Promise.resolve();

    const result = await list(fs.root, locks);

    expect(result.copies.map((copy) => copy.writing)).toEqual([true, false]);
    release();
    unshare();
  });
});

describe("opening a device copy", () => {
  it("gives the recorded bytes as an MP4", async () => {
    const fs = createFakeSyncOpfs();
    seed(fs, 0, 0, record(0, 0, "sealed"), new Uint8Array([...data, 9, 9]));
    const [copy] = (await list(fs.root)).copies;

    const opened = await ready(copy!);

    expect(await bytesOf(opened.blob)).toEqual(data);
    expect(opened.blob.type).toBe("video/mp4");
    expect(copy!.bytes).toBe(data.length);
    expect(opened.holdMs).toBe(copyHoldMs(data.length));
    opened.release();
  });

  it.each([
    ["the file is shorter than recorded", record(0, 0, "sealed"), 6],
    ["there is no record", null, 6],
    ["the record is open", record(0, 0, "open"), 6],
  ])("gives the whole file when %s", async (_, json, length) => {
    const fs = createFakeSyncOpfs();
    const file = data.slice(0, length);
    seed(fs, 0, 0, json, file);
    const [copy] = (await list(fs.root)).copies;

    const opened = await ready(copy!);

    expect(await bytesOf(opened.blob)).toEqual(file);
    expect(copy!.bytes).toBe(length);
    expect(copy!.span).toBeNull();
    opened.release();
  });

  it("never writes, creates or deletes", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    seed(fs, 0, 0, record(0, 0, "sealed"));
    const before = fs.files();
    const spies = {
      dir: [] as unknown[],
      file: [] as unknown[],
    };
    const wrap = (dir: FileSystemDirectoryHandle): FileSystemDirectoryHandle =>
      Object.assign(Object.create(dir), {
        getDirectoryHandle: async (name: string, opts?: object) => {
          spies.dir.push(opts);
          return wrap(await dir.getDirectoryHandle(name, opts));
        },
        getFileHandle: async (name: string, opts?: object) => {
          spies.file.push(opts);
          return dir.getFileHandle(name, opts);
        },
        entries: () => dir.entries(),
      });

    const [copy] = (await list(wrap(fs.root))).copies;
    (await ready(copy!)).release();

    expect(spies.dir.length).toBeGreaterThan(0);
    expect(spies.file.every((opts) => opts === undefined)).toBe(true);
    expect(spies.dir).not.toContainEqual({ create: true });
    expect(
      fs.log.filter((line) => /^(removeEntry|writable)/.test(line)),
    ).toEqual([]);
    expect(fs.files()).toEqual(before);
  });

  it("says sent when the record turned sent after the list", async () => {
    const fs = createFakeSyncOpfs();
    seed(fs, 0, 0, record(0, 0, "sealed"));
    const [copy] = (await list(fs.root)).copies;
    fs.seed(`${dirOf(0)}/video-0.json`, record(0, 0, "sent"));

    await expect(copy!.open()).resolves.toEqual({ kind: "sent" });
  });

  it("says gone when the file left after the list", async () => {
    const fs = createFakeSyncOpfs();
    const locks = commandLocks();
    seed(fs, 0, 0, record(0, 0, "sealed"));
    const [copy] = (await list(fs.root, locks)).copies;
    const dir = await fs.root.getDirectoryHandle("Sharecut Recordings");
    const take = await (await dir.getDirectoryHandle("s1")).getDirectoryHandle(
      "0",
    );
    await (await take.getDirectoryHandle("p1")).removeEntry("video-0.mp4");

    await expect(copy!.open()).resolves.toEqual({ kind: "gone" });
    await expect(
      locks.request(
        lockOf(0, 0),
        { ifAvailable: true },
        async (lock) => !!lock,
      ),
    ).resolves.toBe(true);
  });

  it("lets go of the piece when the read fails", async () => {
    const fs = createFakeSyncOpfs();
    const locks = commandLocks();
    seed(fs, 0, 0, record(0, 0, "sealed"));
    const [copy] = (await list(fs.root, locks)).copies;
    fs.inject({ path: "video-0.mp4", op: "getFile", survive: true });

    await expect(copy!.open()).rejects.toThrow();
    await expect(
      locks.request(
        lockOf(0, 0),
        { ifAvailable: true },
        async (lock) => !!lock,
      ),
    ).resolves.toBe(true);
  });
});

describe("the hold and reclaim", () => {
  async function setup() {
    const fs = createFakeSyncOpfs({ writable: true });
    const locks = commandLocks();
    seed(fs, 0, 0, record(0, 0, "sealed"));
    const [copy] = (await list(fs.root, locks)).copies;
    const openDir = async () => {
      let dir = fs.root;
      for (const part of dirOf(0).split("/")) {
        dir = await dir.getDirectoryHandle(part);
      }
      return dir;
    };
    const reclaim = (manager: LockManager | null = locks) =>
      reclaimVideoSegment({
        openDir,
        lockName: lockOf(0, 0),
        locks: manager,
        identity: {
          v: 1,
          take: 0,
          segment: 0,
          rung: "1080p30",
          startSec: 300,
        },
        facts: { bytes: data.length, durationSec: 2, sha256: digest },
        recorder: createSegmentRecorder({ path: dirOf(0), dir: openDir() }),
        confirm: async () => true,
        mayRun: () => true,
        signal: new AbortController().signal,
      });
    return { fs, locks, copy: copy!, reclaim };
  }

  it("lasts five minutes and one second for every 5 MB", () => {
    expect(copyHoldMs(0)).toBe(300_000);
    expect(copyHoldMs(50_000_000)).toBe(310_000);
  });

  it("keeps reclaim waiting until it ends", async () => {
    vi.useFakeTimers();
    const h = await setup();
    await ready(h.copy);

    await expect(h.reclaim()).resolves.toBe("later");
    await vi.advanceTimersByTimeAsync(copyHoldMs(data.length) - 1);
    await expect(h.reclaim()).resolves.toBe("later");
    await vi.advanceTimersByTimeAsync(1);
    await expect(h.reclaim()).resolves.toBe("removed");
  });

  it("ends early on release, which can be called twice", async () => {
    const h = await setup();
    const opened = await ready(h.copy);
    opened.release();
    opened.release();

    await expect.poll(() => h.reclaim()).toBe("removed");
  });

  it("lets two holds live side by side", async () => {
    const h = await setup();
    const first = await ready(h.copy);
    const second = await ready(h.copy);
    first.release();

    await expect(h.reclaim()).resolves.toBe("later");
    second.release();
    await expect.poll(() => h.reclaim()).toBe("removed");
  });

  it("says busy while reclaim or a writer holds the piece", async () => {
    const h = await setup();
    let release: () => void = () => undefined;
    void h.locks.request(
      lockOf(0, 0),
      () => new Promise<void>((done) => (release = done)),
    );

    await expect(h.copy.open()).resolves.toEqual({ kind: "busy" });
    release();
  });

  it("says sent once reclaim took the piece", async () => {
    const h = await setup();
    await expect(h.reclaim()).resolves.toBe("removed");

    await expect(h.copy.open()).resolves.toEqual({ kind: "sent" });
  });

  it("still saves without Web Locks, and reclaim never deletes", async () => {
    const h = await setup();
    const [copy] = (await list(h.fs.root, null)).copies;
    (await ready(copy!)).release();

    await expect(h.reclaim(null)).resolves.toBe("fixed");
  });
});

describe("videoCopyName", () => {
  const copy: VideoCopy = {
    key: "1:0",
    take: 1,
    segment: 0,
    bytes: 8,
    span: { startSec: 3_725, durationSec: 5 },
    writing: false,
    open: async () => ({ kind: "gone" }),
  };

  it("names the take, part and start", () => {
    expect(videoCopyName(copy)).toBe("video-take-2-part-1-from-62m05s.mp4");
  });

  it("leaves the start out without a record", () => {
    expect(videoCopyName({ ...copy, span: null })).toBe(
      "video-take-2-part-1.mp4",
    );
  });
});

const origin = (
  root: FileSystemDirectoryHandle,
  signal = new AbortController().signal,
) => listOriginVideo({ root, locks: commandLocks(), signal });

describe("listOriginVideo", () => {
  it("lists unsent pieces from every session and person under distinct keys", async () => {
    const fs = createFakeSyncOpfs();
    seed(fs, 0, 0, record(0, 0, "sealed"));
    seed(fs, 0, 0, record(0, 0, "sealed"), data, "p2");
    seed(fs, 0, 1, record(0, 1, "sent"), data, "p2");
    fs.seed("Sharecut Recordings/s2/0/p1/video-0.mp4", data);
    fs.seed("Sharecut Recordings/s3/0/p1/0.wav", data);

    const result = await origin(fs.root);

    expect(keys(result.copies)).toEqual([
      "s1/p1/0:0",
      "s1/p2/0:0",
      "s2/p1/0:0",
    ]);
    expect(result.copies.map((copy) => copy.recording)).toEqual([1, 2, 3]);
    expect(videoCopyName(result.copies[1] as VideoCopy)).toBe(
      "video-recording-2-take-1-part-1-from-05m00s.mp4",
    );
    expect([...result.sent]).toEqual(["s1/p2/0:1"]);
    expect(result.complete).toBe(true);
    expect(
      await bytesOf((await ready(result.copies[2] as VideoCopy)).blob),
    ).toEqual(data);
  });

  it("leaves a single recording unnumbered", async () => {
    const fs = createFakeSyncOpfs();
    seed(fs, 0, 0, record(0, 0, "sealed"));

    const [copy] = (await origin(fs.root)).copies;

    expect(copy?.recording).toBeUndefined();
  });

  it("leaves the only unsent recording unnumbered beside sent ones", async () => {
    const fs = createFakeSyncOpfs();
    seed(fs, 0, 0, record(0, 0, "sent"));
    seed(fs, 0, 0, record(0, 0, "sealed"), data, "p2");

    const result = await origin(fs.root);

    expect(result.copies.map((copy) => copy.recording)).toEqual([undefined]);
    expect([...result.sent]).toEqual(["s1/p1/0:0"]);
  });

  it("numbers only the recordings with unsent pieces", async () => {
    const fs = createFakeSyncOpfs();
    seed(fs, 0, 0, record(0, 0, "sealed"));
    seed(fs, 0, 0, record(0, 0, "sent"), data, "p2");
    seed(fs, 0, 0, record(0, 0, "sealed"), data, "p3");

    const result = await origin(fs.root);

    expect(result.copies.map((copy) => copy.recording)).toEqual([1, 2]);
  });

  it("reads an empty device as complete", async () => {
    const result = await origin(createFakeSyncOpfs().root);

    expect(result).toEqual({ copies: [], sent: new Set(), complete: true });
  });

  it("is incomplete when a take cannot be read, and keeps the rest", async () => {
    const fs = createFakeSyncOpfs();
    seed(fs, 0, 0, record(0, 0, "sealed"));
    seed(fs, 1, 0, record(1, 0, "sealed"));

    const result = await origin(unreadableTake(fs.root, "1"));

    expect(keys(result.copies)).toEqual(["s1/p1/0:0"]);
    expect(result.complete).toBe(false);
  });

  it("stops when aborted", async () => {
    const fs = createFakeSyncOpfs();
    seed(fs, 0, 0, record(0, 0, "sealed"));
    const controller = new AbortController();
    controller.abort();

    await expect(origin(fs.root, controller.signal)).rejects.toThrow();
  });
});
