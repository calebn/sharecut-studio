import { describe, expect, it } from "vitest";
import {
  createFakeSyncOpfs,
  type FakeSyncOpfs,
  loopbackSyncWriter,
  testJournal,
} from "../../test/fakeSyncOpfs";
import {
  createSegmentRecorder,
  parseVideoSegmentRecord,
  readVideoSegmentRecord,
  type SegmentFacts,
  type SegmentIdentity,
} from "./videoSegmentRecord";

const identity: SegmentIdentity = {
  v: 1,
  take: 2,
  segment: 3,
  rung: "1080p30",
  startSec: 12.5,
};
const facts: SegmentFacts = {
  bytes: 10,
  durationSec: 4,
  sha256: "a".repeat(64),
};
const open = { ...identity, state: "open" } as const;
const sealed = { ...identity, ...facts, state: "sealed" } as const;

const read = (fs: ReturnType<typeof createFakeSyncOpfs>) =>
  JSON.parse(new TextDecoder().decode(fs.bytes("video-3.json") ?? undefined));

describe("createSegmentRecorder", () => {
  it("writes each state of a segment in the order asked, with only the record fields", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    const recorder = createSegmentRecorder({ path: "", dir: fs.root });
    const extra = { ...identity, token: "secret" } as SegmentIdentity;

    void recorder.opened(extra);
    const writes = [
      recorder.sealed(extra, { ...facts, url: "u" } as SegmentFacts),
      recorder.sent(extra, facts),
    ];
    await writes[0];
    await writes[1];
    expect(read(fs)).toEqual({
      ...identity,
      ...facts,
      state: "sent",
      atMs: expect.any(Number),
    });

    await recorder.stopped(extra, facts, "take_discarded");
    expect(read(fs)).toEqual({
      ...identity,
      ...facts,
      state: "stopped",
      code: "take_discarded",
    });
  });

  it("never rejects when a write or the directory fails, and keeps writing afterwards", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    for (let i = 0; i < 2; i += 1) {
      fs.inject({ path: "video-3.json", op: "writable.close", survive: true });
    }
    const recorder = createSegmentRecorder({ path: "", dir: fs.root });
    void recorder.opened(identity);
    await recorder.sealed(identity, facts);
    expect(read(fs)).toEqual(sealed);

    const noDir = createSegmentRecorder({
      path: "",
      dir: Promise.reject(new Error("no directory")),
    });
    void noDir.opened(identity);
    await expect(noDir.sealed(identity, facts)).resolves.toBeUndefined();
  });
});

describe("a record a worker writes", () => {
  const worker = (fs: FakeSyncOpfs) =>
    createSegmentRecorder({ path: "", dir: fs.root }, loopbackSyncWriter(fs));
  const stored = (state: unknown) =>
    new TextEncoder().encode(JSON.stringify(state));

  it("needs no createWritable, and replaces one the page wrote", async () => {
    const fs = createFakeSyncOpfs({ workerOnly: true });
    fs.seed("video-3.json", stored({ ...sealed, startSec: 12.500000001 }));
    await worker(fs).opened(identity);
    expect(read(fs)).toEqual(open);
    expect(fs.names("")).toEqual(["video-3.json"]);
  });

  it.each([
    ["the new record is torn", "write", "video-3.json", sealed],
    ["its journal is torn", "write", "video-3.json.sharecut-next", open],
  ])("is whole after a crash while %s", async (_name, op, path, expected) => {
    const fs = createFakeSyncOpfs({ workerOnly: true });
    fs.seed("video-3.json", stored(open));
    fs.inject({ op, path, tear: true });
    await worker(fs).sealed(identity, facts);
    fs.restart();
    await expect(readVideoSegmentRecord(fs.root, 3)).resolves.toEqual({
      kind: "record",
      record: expected,
    });
  });

  it("is written once more when the first try fails", async () => {
    const fs = createFakeSyncOpfs({ workerOnly: true });
    fs.inject({
      op: "write",
      path: "video-3.json",
      run: () => {
        throw new DOMException("busy disk", "UnknownError");
      },
    });
    await worker(fs).opened(identity);
    expect(read(fs)).toEqual(open);
  });

  it("is read again when the read fell in the middle of the write", async () => {
    const fs = createFakeSyncOpfs({ workerOnly: true });
    fs.seed("video-3.json", stored(open).subarray(0, 20));
    fs.inject({
      op: "getFile",
      path: "video-3.json",
      nth: 2,
      run: () => fs.seed("video-3.json", stored(sealed)),
    });
    await expect(readVideoSegmentRecord(fs.root, 3)).resolves.toEqual({
      kind: "record",
      record: sealed,
    });
  });

  it("leaves no journal that outlives a later write from the page", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    fs.seed("video-3.json.sharecut-next", testJournal(stored(open)));
    await createSegmentRecorder({ path: "", dir: fs.root }).sealed(
      identity,
      facts,
    );
    await expect(readVideoSegmentRecord(fs.root, 3)).resolves.toEqual({
      kind: "record",
      record: sealed,
    });
  });
});

describe("parseVideoSegmentRecord", () => {
  it("keeps where the recorder of an open segment began, and reads one without it", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    const recorder = createSegmentRecorder({ path: "", dir: fs.root });
    await recorder.opened({ ...identity, clockSec: 11, atSec: 300 });
    const stored = parseVideoSegmentRecord(JSON.stringify(read(fs)), 3);
    expect(stored).toEqual({ ...open, clockSec: 11, atSec: 300 });
    for (const wrong of [{ clockSec: "x", atSec: 300 }, { clockSec: 11 }]) {
      const text = JSON.stringify({ ...open, ...wrong });
      expect(parseVideoSegmentRecord(text, 3)).toEqual(open);
    }
  });

  it("reads every state", () => {
    for (const record of [
      open,
      sealed,
      { ...sealed, state: "sent", atMs: 5 },
      { ...sealed, state: "stopped", code: "video_segment_too_large" },
    ]) {
      expect(parseVideoSegmentRecord(JSON.stringify(record), 3)).toEqual(
        record,
      );
    }
  });

  it("rejects bad JSON, a wrong index and bad fields", () => {
    expect(parseVideoSegmentRecord("{", 3)).toBeNull();
    expect(parseVideoSegmentRecord("null", 3)).toBeNull();
    expect(parseVideoSegmentRecord(JSON.stringify(open), 4)).toBeNull();
    for (const bad of [
      { ...open, v: 2 },
      { ...open, take: -1 },
      { ...open, rung: "audio-only" },
      { ...open, rung: "8k" },
      { ...open, startSec: "1" },
      { ...open, state: "landed" },
      { ...sealed, bytes: 1.5 },
      { ...sealed, sha256: "abc" },
      { ...sealed, durationSec: -1 },
      { ...sealed, state: "sent" },
      { ...sealed, state: "stopped", code: "" },
    ]) {
      expect(parseVideoSegmentRecord(JSON.stringify(bad), 3)).toBeNull();
    }
  });
});
