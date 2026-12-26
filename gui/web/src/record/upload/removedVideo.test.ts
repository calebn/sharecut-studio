import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";
import { describe, expect, it, vi } from "vitest";
import { commandLocks } from "../../test/commandLocks";
import { createFakeSyncOpfs } from "../../test/fakeSyncOpfs";
import { fmp4Fragment, fmp4Init } from "../../test/fmp4Boxes";
import { scriptedUpload } from "../../test/videoSend";
import { ApiError } from "../../utils/apiError";
import { concatBytes } from "../keeper/fmp4";
import { videoSegmentLockName } from "../keeper/videoKeeperWriterHelpers";
import { createRemovedVideo, type RemovedVideoPlan } from "./removedVideo";
import type { RecordUploadStatus } from "./transport";
import type { VideoTransport } from "./videoHttp";
import {
  createGuestVideoUploader,
  type UploadSource,
  type VideoSegmentUploadHandler,
  VideoUploadFaultError,
} from "./videoSegmentUpload";

type Grant = NonNullable<RecordUploadStatus["removed_send"]>;

const fragments = [0, 1, 2, 3, 4].map((i) =>
  fmp4Fragment({ startSec: i * 2, durationSec: 2, fill: i + 1 }),
);
const upTo = (count: number) =>
  concatBytes(fmp4Init(), ...fragments.slice(0, count));
const whole = upTo(5);
const digest = (bytes: Uint8Array) => bytesToHex(sha256(bytes));
const recording = (durationSec: number) =>
  concatBytes(
    fmp4Init(),
    ...Array.from({ length: Math.ceil(durationSec / 2) }, (_, i) =>
      fmp4Fragment({
        startSec: i * 2,
        durationSec: Math.min(2, durationSec - i * 2),
        fill: 1,
      }),
    ),
  );

const path = (take: number, name: string) =>
  `Sharecut Recordings/s1/${String(take)}/p1/${name}`;

function grant(
  limits: Record<number, number>,
  over: Partial<Grant> & {
    pauses?: Grant["takes"][number]["pauses"];
    cut_running?: boolean;
  } = {},
): Pick<Grant, "takes" | "discarded_takes"> {
  return {
    takes: Object.entries(limits).map(([take, limit_ms]) => ({
      take_index: Number(take),
      limit_ms,
      total_ms: limit_ms,
      cut_running: over.cut_running ?? true,
      pauses: over.pauses ?? [],
    })),
    discarded_takes: over.discarded_takes ?? [],
  };
}

function setup(handler: VideoSegmentUploadHandler = () => done()) {
  const fs = createFakeSyncOpfs({ writable: true });
  const locks = commandLocks();
  const video = createRemovedVideo({
    participantId: "p1",
    uploader: { handler },
    openRoot: async () => fs.root,
    locks,
  });
  const seed = (
    take: number,
    segment: number,
    file: Uint8Array,
    record: {
      state?: string;
      startSec?: number;
      durationSec?: number;
      code?: string;
      unplaced?: boolean;
    } = {},
  ) => {
    const { state = "sealed", startSec = 0, durationSec = 10 } = record;
    fs.seed(path(take, `video-${String(segment)}.mp4`), file);
    fs.seed(
      path(take, `video-${String(segment)}.json`),
      new TextEncoder().encode(
        JSON.stringify({
          v: 1,
          take,
          segment,
          rung: "1080p30",
          startSec,
          state,
          ...(state === "open"
            ? {}
            : {
                bytes: file.byteLength,
                durationSec,
                sha256: digest(file),
              }),
          ...(state === "sent" ? { atMs: 1 } : {}),
          ...(record.code ? { code: record.code } : {}),
          ...(record.unplaced ? { unplaced: true } : {}),
        }),
      ),
    );
  };
  const plan = (of: Pick<Grant, "takes" | "discarded_takes">) =>
    video.plan("s1", of, new AbortController().signal);
  const onDisk = () =>
    Object.fromEntries(
      [...fs.files()].map(([name]) => [name, digest(fs.bytes(name)!)]),
    );
  return { fs, locks, video, seed, plan, onDisk };
}

const done = () => scriptedUpload(async () => "done");

const facts = (plan: RemovedVideoPlan) =>
  plan.send.map(({ segment }) => [
    `${String(segment.take)}:${String(segment.segment)}`,
    segment.bytes,
    segment.durationSec,
    segment.sha256,
  ]);
const prefix = (key: string, count: number) => [
  key,
  upTo(count).byteLength,
  count * 2,
  digest(upTo(count)),
];
const sent = async (source: UploadSource) =>
  digest(await source.read(0, source.segment.bytes));

describe("removed video plan", () => {
  it("sends a segment that ends well before the removal whole", async () => {
    const h = setup();
    h.seed(0, 0, whole);
    const plan = await h.plan(grant({ 0: 10_500 }));
    expect(facts(plan)).toEqual([prefix("0:0", 5)]);
    expect(plan).toMatchObject({ unsent: 0, cutShort: false });
    expect([...plan.whole]).toEqual(["0:0"]);
  });

  it.each([
    [8_500, 4],
    [8_499, 3],
    [10_000, 4],
    [2_500, 1],
  ])("cuts at %i ms to %i fragments, 500 ms early", async (limit, count) => {
    const h = setup();
    h.seed(0, 0, whole);
    const before = h.onDisk();

    const plan = await h.plan(grant({ 0: limit }));

    expect(facts(plan)).toEqual([prefix("0:0", count)]);
    expect(await sent(plan.send[0]!)).toBe(digest(upTo(count)));
    expect(plan).toMatchObject({ unsent: 0, cutShort: true });
    expect(plan.whole.size).toBe(0);
    expect(h.onDisk()).toEqual(before);
  });

  it("measures the cut on the recording clock", async () => {
    const h = setup();
    h.seed(0, 0, whole, { startSec: 100 });
    const plan = await h.plan(grant({ 0: 104_600 }));
    expect(facts(plan)).toEqual([prefix("0:0", 2)]);
  });

  it("sends nothing of a segment with no whole fragment before the cut", async () => {
    const h = setup();
    h.seed(0, 0, whole, { startSec: 5 });
    const plan = await h.plan(grant({ 0: 7_000 }));
    expect(plan.send).toEqual([]);
    expect(plan).toMatchObject({ unsent: 0, cutShort: true, lastTakeIndex: 0 });
  });

  it("owes nothing for a segment that starts after the removal", async () => {
    const h = setup();
    h.seed(0, 0, whole, { startSec: 20 });
    const plan = await h.plan(grant({ 0: 15_000 }));
    expect(plan.send).toEqual([]);
    expect(plan).toMatchObject({ unsent: 0, cutShort: false });
  });

  it("cuts a file that recorded through a missed pause at the pause", async () => {
    const h = setup();
    h.seed(0, 0, whole);
    const plan = await h.plan(
      grant({ 0: 60_000 }, { pauses: [{ at_ms: 6_500, length_ms: 4_000 }] }),
    );
    expect(facts(plan)).toEqual([prefix("0:0", 3)]);
    expect(plan.unsent).toBe(1);
  });

  it.each([
    ["ran under 500 ms past the pause", 0, 9_600],
    ["began at the pause", 5, 5_000],
  ])(
    "leaves a heard pause alone when the file %s",
    async (_name, startSec, at_ms) => {
      const h = setup();
      h.seed(0, 0, whole, { startSec });
      const plan = await h.plan(
        grant({ 0: 60_000 }, { pauses: [{ at_ms, length_ms: 4_000 }] }),
      );
      expect(facts(plan)).toEqual([prefix("0:0", 5)]);
      expect(plan.unsent).toBe(0);
    },
  );

  it.each([
    ["goes whole when the recorder had stopped", false, 20_500, 20.05, 20.05],
    ["keeps the margin under a running cut", true, 20_100, 20.05, 18],
    ["ends 500 ms early when past the limit", false, 20_500, 24, 20],
  ])("a file near the limit %s", async (_n, cut_running, limit, has, goes) => {
    const h = setup();
    h.seed(0, 0, recording(has), { durationSec: has });

    const plan = await h.plan(grant({ 0: limit }, { cut_running }));

    expect(plan.send.map((s) => s.segment.durationSec)).toEqual([goes]);
    expect(plan.cutShort).toBe(goes !== has);
    expect(plan.whole.has("0:0")).toBe(goes === has);
  });

  it("keeps the margin at a missed pause when nothing was running", async () => {
    const h = setup();
    h.seed(0, 0, whole);
    const pauses = [{ at_ms: 6_000, length_ms: 4_000 }];
    const plan = await h.plan(
      grant({ 0: 60_000 }, { pauses, cut_running: false }),
    );
    expect(facts(plan)).toEqual([prefix("0:0", 2)]);
  });

  describe("after a missed pause", () => {
    const pauses = [{ at_ms: 295_000, length_ms: 60_000 }];
    const rolledOver = async (
      first: { state?: string; durationSec: number; reclaimed?: boolean },
      second: { startSec: number; durationSec: number },
    ) => {
      const h = setup();
      h.seed(0, 0, recording(first.durationSec), first);
      if (first.reclaimed) h.fs.seed(path(0, "video-0.mp4"), new Uint8Array(0));
      h.seed(0, 1, recording(second.durationSec), second);
      const plan = await h.plan(grant({ 0: 400_000 }, { pauses }));
      return {
        sent: plan.send.map(({ segment }) => [
          segment.segment,
          segment.durationSec,
        ]),
        unsent: plan.unsent,
      };
    };
    const next = { startSec: 300, durationSec: 80 };

    it("leaves the next segment of the same recording behind", async () => {
      expect(await rolledOver({ durationSec: 300 }, next)).toEqual({
        sent: [[0, 294]],
        unsent: 2,
      });
    });

    it.each([
      ["was already sent", { state: "sent", durationSec: 300 }],
      [
        "was sent and freed",
        { state: "sent", durationSec: 300, reclaimed: true },
      ],
      [
        "stopped",
        {
          state: "stopped",
          durationSec: 300,
          code: "video_segment_conflict",
        },
      ],
    ])("does so when the first segment %s", async (name, first) => {
      expect(await rolledOver(first, next)).toEqual({
        sent: [],
        unsent: name === "stopped" ? 2 : 1,
      });
    });

    it("sends a segment that began on a fresh clock", async () => {
      const later = { startSec: 361, durationSec: 20 };
      expect(await rolledOver({ durationSec: 300 }, later)).toEqual({
        sent: [
          [0, 294],
          [1, 20],
        ],
        unsent: 1,
      });
    });

    it("keeps both sides of a pause the page heard", async () => {
      const after = { startSec: 295.1, durationSec: 80 };
      expect(await rolledOver({ durationSec: 295.1 }, after)).toEqual({
        sent: [
          [0, 295.1],
          [1, 80],
        ],
        unsent: 0,
      });
    });
  });

  it("salvages the whole fragments of a file a reload left open", async () => {
    const h = setup();
    const torn = concatBytes(upTo(3), fragments[3]!.subarray(0, -3));
    h.seed(0, 0, torn, { state: "open" });
    const before = h.onDisk();

    const plan = await h.plan(grant({ 0: 60_000 }));

    expect(facts(plan)).toEqual([prefix("0:0", 3)]);
    expect(h.onDisk()).toEqual(before);
  });

  it("waits for a segment that is still being sealed", async () => {
    const h = setup();
    h.seed(0, 0, upTo(1), { state: "open" });
    let seal: () => void = () => undefined;
    void h.locks.request(
      videoSegmentLockName("s1", 0, "p1", 0),
      () => new Promise<void>((resolve) => (seal = resolve)),
    );
    const planning = h.plan(grant({ 0: 60_000 }));
    await new Promise((resolve) => setTimeout(resolve, 20));
    h.seed(0, 0, upTo(3), { durationSec: 6 });
    seal();

    expect(facts(await planning)).toEqual([prefix("0:0", 3)]);
  });

  it("counts a segment it can't read and plans the rest", async () => {
    const h = setup();
    h.seed(0, 0, whole);
    h.seed(0, 1, whole, { startSec: 10 });
    const request = h.locks.request.bind(h.locks);
    vi.spyOn(h.locks, "request").mockImplementationOnce((() =>
      Promise.reject(new DOMException("broken"))) as typeof request);

    const plan = await h.plan(grant({ 0: 60_000 }));

    expect(facts(plan)).toEqual([prefix("0:1", 5)]);
    expect(plan.unsent).toBe(1);
  });

  it("plans beside a copy being saved", async () => {
    const h = setup();
    h.seed(0, 0, whole);
    void h.locks.request(
      videoSegmentLockName("s1", 0, "p1", 0),
      { mode: "shared" },
      () => new Promise(() => undefined),
    );
    expect(facts(await h.plan(grant({ 0: 60_000 })))).toHaveLength(1);
  });

  it("skips discarded and sent segments and counts what has no way out", async () => {
    const h = setup();
    h.seed(0, 0, whole);
    h.seed(1, 0, whole, { state: "sent" });
    h.seed(1, 1, whole, { state: "stopped", code: "video_segment_conflict" });
    h.seed(2, 0, whole);

    const plan = await h.plan(grant({ 1: 60_000 }, { discarded_takes: [0] }));

    expect(plan.send).toEqual([]);
    expect(plan.held).toEqual(["1:0"]);
    expect(plan.unsent).toBe(2);
    expect(plan.lastTakeIndex).toBe(2);
  });

  it("does not count a piece the host could not add as held", async () => {
    const h = setup();
    h.seed(1, 0, whole, { state: "sent", unplaced: true });

    const plan = await h.plan(grant({ 1: 60_000 }));

    expect(plan.send).toEqual([]);
    expect(plan.held).toEqual([]);
    expect(plan.unsent).toBe(1);
  });

  it("finds no video without an empty file or a session folder", async () => {
    const h = setup();
    expect((await h.plan(grant({ 0: 60_000 }))).lastTakeIndex).toBe(-1);
    h.seed(0, 0, new Uint8Array(0), { state: "open" });
    expect(await h.plan(grant({ 0: 60_000 }))).toMatchObject({
      lastTakeIndex: -1,
      unsent: 0,
    });
  });
});

describe("removed video send", () => {
  const signal = () => new AbortController().signal;

  async function planned(h: ReturnType<typeof setup>) {
    h.seed(0, 0, whole);
    return (await h.plan(grant({ 0: 60_000 }))).send[0]!;
  }

  it("steps a segment until the host has it", async () => {
    const step = vi
      .fn<() => Promise<"more" | "done">>()
      .mockResolvedValueOnce("more")
      .mockResolvedValue("done");
    const h = setup(() => scriptedUpload(step, () => 4));
    const stored = vi.fn();

    expect(await h.video.send(await planned(h), signal(), stored)).toBe(true);
    expect(step).toHaveBeenCalledTimes(2);
    expect(stored).toHaveBeenLastCalledWith(4);
  });

  it.each([
    { kind: "hold", scope: "segment", reason: "other" } as const,
    { kind: "stop", code: "video_segment_conflict" } as const,
  ])("gives up on a $kind without throwing", async (fault) => {
    const h = setup(() =>
      scriptedUpload(async () => {
        throw new VideoUploadFaultError(fault, null);
      }),
    );
    expect(await h.video.send(await planned(h), signal(), vi.fn())).toBe(false);
  });

  it("gives up on a part the host refuses on every pass", async () => {
    const transport: VideoTransport = {
      presign: async () => {
        throw new ApiError("gone", "video_upload_gone", 409);
      },
      putPart: async () => undefined,
      complete: async () => ({ state: "staged" }) as never,
      status: async () => ({ segments: [] }),
    };
    const uploader = createGuestVideoUploader(transport);
    const h = setup(uploader.handler);
    const source = await planned(h);

    await expect(h.video.send(source, signal(), vi.fn())).rejects.toThrow();
    await expect(h.video.send(source, signal(), vi.fn())).rejects.toThrow();
    expect(await h.video.send(source, signal(), vi.fn())).toBe(false);
  });
});
