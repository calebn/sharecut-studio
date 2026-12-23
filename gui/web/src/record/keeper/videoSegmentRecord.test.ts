import { describe, expect, it } from "vitest";
import { createFakeSyncOpfs } from "../../test/fakeSyncOpfs";
import {
  createSegmentRecorder,
  parseVideoSegmentRecord,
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
    const recorder = createSegmentRecorder(fs.root);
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
    fs.inject({ path: "video-3.json", op: "writable.close", survive: true });
    const recorder = createSegmentRecorder(fs.root);
    void recorder.opened(identity);
    await recorder.sealed(identity, facts);
    expect(read(fs)).toEqual(sealed);

    const noDir = createSegmentRecorder(
      Promise.reject(new Error("no directory")),
    );
    void noDir.opened(identity);
    await expect(noDir.sealed(identity, facts)).resolves.toBeUndefined();
  });
});

describe("parseVideoSegmentRecord", () => {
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
