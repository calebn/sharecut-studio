import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { commandLocks } from "../../test/commandLocks";
import { createFakeSyncOpfs, unreadableTake } from "../../test/fakeSyncOpfs";
import { fmp4Fragment, fmp4Init } from "../../test/fmp4Boxes";
import { scriptedUpload, testUploader } from "../../test/videoSend";
import type { UploadSource } from "../upload/videoSegmentUpload";
import { concatBytes } from "./fmp4";
import { opfsDirHandle } from "./opfsPath";
import { videoSegmentLockName } from "./videoKeeperWriterHelpers";
import { reclaimVideoSegment } from "./videoSegmentReclaim";
import { createSegmentRecorder } from "./videoSegmentRecord";
import { resumeVideoSegments } from "./videoSegmentResume";
import { createVideoSendQueue } from "./videoSendQueue";
import { createVideoUploadPacer } from "./videoUploadPacer";

const ROOT = "Sharecut Recordings/s1";
const path = (take: number, name: string) =>
  `${ROOT}/${String(take)}/p1/${name}`;
const text = (value: unknown) =>
  new TextEncoder().encode(
    typeof value === "string" ? value : JSON.stringify(value),
  );

const opened = (take: number, segment: number, startSec = 5) => ({
  v: 1,
  take,
  segment,
  rung: "1080p30",
  startSec,
});

const bytes = new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8]);
const facts = {
  bytes: bytes.length,
  durationSec: 2,
  sha256: bytesToHex(sha256(bytes)),
};

const whole = concatBytes(
  fmp4Init(),
  fmp4Fragment({ startSec: 0, durationSec: 2, fill: 1 }),
  fmp4Fragment({ startSec: 2, durationSec: 3, fill: 2 }),
);
const torn = concatBytes(
  whole,
  fmp4Fragment({ startSec: 5, durationSec: 2, fill: 3 }).subarray(0, -3),
);

function setup(options: { locks?: boolean } = {}) {
  const fs = createFakeSyncOpfs({ writable: true });
  const locks = options.locks === false ? null : commandLocks();
  const sources: UploadSource[] = [];
  const pacer = createVideoUploadPacer({ initialPaused: true });
  const uploader = testUploader((source) => {
    sources.push(source);
    return scriptedUpload(async () => "done");
  });
  const queue = createVideoSendQueue({
    pacer: () => pacer,
    uploader: () => uploader,
    onChange: () => undefined,
  });
  const controller = new AbortController();
  const seed = (
    take: number,
    segment: number,
    file: Uint8Array | null,
    record: unknown,
  ) => {
    if (file) fs.seed(path(take, `video-${String(segment)}.mp4`), file);
    if (record !== null) {
      fs.seed(path(take, `video-${String(segment)}.json`), text(record));
    }
  };
  const resume = (
    root = fs.root,
    askedForSec?: Parameters<typeof resumeVideoSegments>[0]["askedForSec"],
  ) =>
    resumeVideoSegments({
      askedForSec,
      root,
      sessionId: "s1",
      participantId: "p1",
      queue,
      locks,
      signal: controller.signal,
    });
  const reclaim = ({ segment }: UploadSource) => {
    const dir = path(segment.take, "").slice(0, -1);
    const openDir = () => opfsDirHandle(fs.root, dir.split("/"), false);
    return reclaimVideoSegment({
      openDir,
      lockName: videoSegmentLockName("s1", segment.take, "p1", segment.segment),
      locks,
      identity: segment,
      facts: segment,
      recorder: createSegmentRecorder({ path: dir, dir: openDir() }),
      confirm: async () => true,
      mayRun: () => true,
      signal: controller.signal,
    });
  };
  const record = (take: number, segment: number) =>
    JSON.parse(
      new TextDecoder().decode(
        fs.bytes(path(take, `video-${String(segment)}.json`))!,
      ),
    );
  return {
    fs,
    locks,
    queue,
    sources,
    controller,
    seed,
    resume,
    reclaim,
    record,
  };
}

const summary = (h: ReturnType<typeof setup>) =>
  h.queue
    .entries()
    .map((e) =>
      e.state === "stopped"
        ? `${e.key} stopped ${e.code}`
        : `${e.key} ${e.state}`,
    );

describe("resumeVideoSegments", () => {
  it("finds nothing without a session folder", async () => {
    const h = setup();
    await h.resume();
    expect(h.queue.entries()).toEqual([]);
    expect([...h.fs.files()]).toEqual([]);
  });

  it("skips a segment with no video or an empty one", async () => {
    const h = setup();
    h.seed(0, 0, null, { ...opened(0, 0), ...facts, state: "sealed" });
    h.seed(0, 1, new Uint8Array(0), { ...opened(0, 1), state: "open" });
    await h.resume();
    expect(h.queue.entries()).toEqual([]);
  });

  it("settles what each record says, takes and segments ascending", async () => {
    const h = setup();
    const sealed = (take: number, segment: number) => ({
      ...opened(take, segment),
      ...facts,
      state: "sealed",
    });
    h.seed(10, 0, bytes, sealed(10, 0));
    h.seed(2, 10, bytes, {
      ...sealed(2, 10),
      state: "stopped",
      code: "take_discarded",
    });
    h.seed(2, 2, bytes, { ...sealed(2, 2), state: "sent", atMs: 1 });
    h.seed(2, 3, bytes.subarray(0, 3), sealed(2, 3));
    h.seed(2, 4, bytes, null);
    h.seed(2, 5, bytes, "{");
    const before = h.fs.files();
    await h.resume();
    expect(summary(h)).toEqual([
      "2:2 sent",
      "2:3 stopped unreadable",
      "2:4 stopped unreadable",
      "2:5 stopped unreadable",
      "2:10 stopped take_discarded",
      "10:0 queued",
    ]);
    expect(h.fs.files()).toEqual(before);
    const [source] = h.sources;
    expect(source!.segment).toEqual({ ...opened(10, 0), ...facts });
    expect(source!.durable).toBe(true);
    expect(await source!.read(2, 6)).toEqual(bytes.subarray(2, 6));
    expect(h.fs.log.filter((op) => op.startsWith("open "))).toEqual([]);
  });

  it("lists a sent segment whose video was removed, and no other", async () => {
    const h = setup();
    const at = (segment: number, state: string) => ({
      ...opened(0, segment),
      ...facts,
      state,
      atMs: 1,
      code: "take_discarded",
    });
    h.seed(0, 0, null, at(0, "sent"));
    h.seed(0, 1, null, at(1, "sealed"));
    h.seed(0, 2, null, at(2, "stopped"));
    h.seed(0, 3, null, { ...opened(0, 3), state: "open" });
    h.seed(0, 4, new Uint8Array(0), at(4, "sent"));
    h.seed(0, 5, bytes, at(5, "sent"));
    await h.resume();
    expect(h.queue.entries()).toMatchObject([
      {
        key: "0:0",
        state: "sent",
        device: "removed",
        kept: false,
        landed: true,
      },
      {
        key: "0:5",
        state: "sent",
        device: "held",
        kept: false,
        landed: false,
      },
    ]);
    expect(h.sources).toEqual([]);
  });

  it("doesn't take a piece removed for room to be on the timeline", async () => {
    const h = setup();
    h.seed(0, 0, null, {
      ...opened(0, 0),
      ...facts,
      state: "sent",
      atMs: 1,
      freed: true,
    });
    await h.resume();
    expect(h.queue.entries()).toMatchObject([
      { key: "0:0", state: "sent", device: "removed", landed: false },
    ]);
  });

  it("keeps a sent piece the host could not add offered after a reload", async () => {
    const h = setup();
    h.seed(0, 0, bytes, {
      ...opened(0, 0),
      ...facts,
      state: "sent",
      atMs: 1,
      unplaced: true,
    });
    await h.resume();
    expect(h.queue.entries()).toMatchObject([
      { key: "0:0", state: "sent", landed: false, unplaced: true },
    ]);
  });

  it("leaves a segment the queue already has", async () => {
    const h = setup();
    h.seed(0, 0, bytes, { ...opened(0, 0), ...facts, state: "sealed" });
    h.queue.opened(0, 0, true);
    await h.resume();
    expect(summary(h)).toEqual(["0:0 open"]);
    expect(h.sources).toEqual([]);
  });

  it("cuts a torn file to its whole fragments, so that it is freed once sent", async () => {
    const h = setup();
    h.seed(0, 0, torn, { ...opened(0, 0, 40), state: "open" });
    await h.resume();
    await waitFor(() => expect(h.sources).toHaveLength(1));
    const expected = {
      ...opened(0, 0, 40),
      bytes: whole.length,
      durationSec: 5,
      sha256: bytesToHex(sha256(whole)),
    };
    expect(h.sources[0]!.segment).toEqual(expected);
    expect(h.record(0, 0)).toEqual({ ...expected, state: "sealed" });
    expect(h.fs.bytes(path(0, "video-0.mp4"))).toEqual(whole);
    expect(summary(h)).toEqual(["0:0 queued"]);

    const reclaimed = await h.reclaim(h.sources[0]!);
    expect(reclaimed).toBe("removed");
    expect(h.fs.exists(path(0, "video-0.mp4"))).toBe(false);
  });

  it("leaves out what a crashed page recorded after a pause", async () => {
    const h = setup();
    // The recorder began at 40 s and had run for 300 s; it missed a pause, so by the
    // room's clock the segment doesn't start at 340 s.
    const cutFromIt = { clockSec: 40, atSec: 300, state: "open" };
    h.seed(0, 0, whole, { ...opened(0, 0, 340), ...cutFromIt });
    h.seed(0, 1, whole, { ...opened(0, 1, 50), state: "open" });
    const asked: number[][] = [];
    // The next pause came 1.5 s into the first segment, and long after the second.
    await h.resume(h.fs.root, (_take, clockSec, lengthSec) => {
      asked.push([clockSec, lengthSec]);
      return clockSec === 40 ? 301.5 : lengthSec;
    });
    await waitFor(() => expect(h.sources).toHaveLength(2));
    expect(asked).toEqual([
      [40, 305],
      [50, 5],
    ]);
    const [first, second] = [0, 1].map(
      (at) => h.sources.find(({ segment }) => segment.segment === at)?.segment,
    );
    expect([first?.durationSec, second?.durationSec]).toEqual([2, 5]);
    expect(h.fs.bytes(path(0, "video-0.mp4"))?.length).toBe(first?.bytes);
  });

  it("sends nothing of a segment that a crashed page began after a pause", async () => {
    const h = setup();
    const cutFromIt = { clockSec: 40, atSec: 300, state: "open" };
    h.seed(0, 0, whole, { ...opened(0, 0, 340), ...cutFromIt });
    await h.resume(h.fs.root, () => 290);
    await waitFor(() => expect(summary(h)).toEqual([]));
    expect(h.sources).toEqual([]);
    expect(h.fs.bytes(path(0, "video-0.mp4"))?.length).toBe(0);
  });

  it("keeps the file of an older page that seems to begin after a pause", async () => {
    const h = setup();
    h.seed(0, 0, whole, { ...opened(0, 0, 340), state: "open" });
    await h.resume(h.fs.root, () => 0);
    await waitFor(() => expect(summary(h)).toEqual(["0:0 stopped unreadable"]));
    expect(h.fs.bytes(path(0, "video-0.mp4"))).toEqual(whole);
  });

  it("sends the whole fragments also when the file cannot be cut", async () => {
    const h = setup();
    h.seed(0, 0, torn, { ...opened(0, 0), state: "open" });
    h.fs.inject({ path: "video-0.mp4", op: "writable.close", survive: true });
    await h.resume();
    await waitFor(() => expect(h.sources).toHaveLength(1));
    expect(h.sources[0]!.segment.bytes).toBe(whole.length);
    expect(h.fs.bytes(path(0, "video-0.mp4"))).toEqual(torn);
  });

  it.each([
    ["no whole fragment", torn.subarray(0, fmp4Init().length + 12)],
    ["not MP4", new Uint8Array(32).fill(1)],
  ])("stops an open file with %s without touching it", async (_, file) => {
    const h = setup();
    h.seed(0, 0, file, { ...opened(0, 0), state: "open" });
    await h.resume();
    await waitFor(() => expect(summary(h)).toEqual(["0:0 stopped unreadable"]));
    expect(h.fs.bytes(path(0, "video-0.mp4"))).toEqual(file);
    expect(h.record(0, 0).state).toBe("open");
  });

  it("waits for a locked segment, then sends the sealed facts once", async () => {
    const h = setup();
    h.seed(0, 0, whole, { ...opened(0, 0), state: "open" });
    let release: () => void = () => undefined;
    let held = false;
    void h.locks!.request(videoSegmentLockName("s1", 0, "p1", 0), () => {
      held = true;
      return new Promise<void>((resolve) => {
        release = resolve;
      });
    });
    await waitFor(() => expect(held).toBe(true));
    await h.resume();
    await h.resume();
    expect(summary(h)).toEqual(["0:0 open"]);
    h.seed(0, 0, null, { ...opened(0, 0), ...facts, state: "sealed" });
    release();
    await waitFor(() => expect(h.sources).toHaveLength(1));
    expect(h.sources[0]!.segment).toEqual({ ...opened(0, 0), ...facts });
  });

  it("drops a locked segment that ended up empty", async () => {
    const h = setup();
    h.seed(0, 0, whole, { ...opened(0, 0), state: "open" });
    let release: () => void = () => undefined;
    void h.locks!.request(
      videoSegmentLockName("s1", 0, "p1", 0),
      () =>
        new Promise<void>((resolve) => {
          release = resolve;
        }),
    );
    await h.resume();
    h.seed(0, 0, new Uint8Array(0), null);
    release();
    await waitFor(() => expect(h.queue.entries()).toEqual([]));
  });

  it("without locks stops an open segment and still sends a sealed one", async () => {
    const h = setup({ locks: false });
    h.seed(0, 0, whole, { ...opened(0, 0), state: "open" });
    h.seed(0, 1, bytes, { ...opened(0, 1), ...facts, state: "sealed" });
    await h.resume();
    expect(summary(h)).toEqual(["0:0 stopped unreadable", "0:1 queued"]);
  });

  it("reads the other takes and says so when one folder cannot be read", async () => {
    const h = setup();
    for (const take of [0, 1]) {
      h.seed(take, 0, bytes, { ...opened(take, 0), ...facts, state: "sealed" });
    }
    expect(await h.resume(unreadableTake(h.fs.root, "0"))).toBe(false);
    expect(summary(h)).toEqual(["1:0 queued"]);
    expect(await h.resume()).toBe(true);
    expect(summary(h)).toEqual(["1:0 queued", "0:0 queued"]);
  });

  it("settles nothing once aborted", async () => {
    const h = setup();
    h.seed(0, 0, bytes, { ...opened(0, 0), ...facts, state: "sealed" });
    const running = h.resume();
    h.controller.abort();
    await running;
    expect(h.queue.entries()).toEqual([]);
  });
});
