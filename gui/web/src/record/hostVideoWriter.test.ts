import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../utils/apiError";
import type { HostVideoHttp } from "./hostVideoHttp";
import {
  createHostVideoWriter,
  HELD_MAX_BYTES,
  type HostVideoState,
} from "./hostVideoWriter";

const MIB = 1024 * 1024;
const bytes = (length: number, fill = 1) => new Uint8Array(length).fill(fill);
const refusal = (status: number, code: string) =>
  new ApiError("no", code, status);
const settle = () => vi.advanceTimersByTimeAsync(0);

/** The server's side, which keeps what it is sent. */
function server() {
  const files: number[][] = [];
  const log: string[] = [];
  const state: { error: unknown; at: string } = { error: null, at: "" };
  const answer = async (line: string) => {
    log.push(line);
    if (state.error && line.startsWith(state.at)) throw state.error;
  };
  const http: HostVideoHttp = {
    open: async ({ take_index, start_session_sec, rung_id }) => {
      await answer(
        `open ${String(take_index)} ${String(start_session_sec)} ${rung_id}`,
      );
      return files.push([]) - 1;
    },
    append: async (take, segment, offset, data) => {
      await answer(
        `append ${String(take)}/${String(segment)} at ${String(offset)}`,
      );
      expect(files[segment]).toHaveLength(offset);
      if (data.byteLength < MIB) files[segment]?.push(...data);
      else files[segment] = { length: offset + data.byteLength } as number[];
    },
    finish: (take, segment, { byte_length }) =>
      answer(
        `finish ${String(take)}/${String(segment)} ${String(byte_length)}`,
      ),
    status: () => Promise.reject(new Error("not asked here")),
  };
  return { http, files, log, state };
}

function setup() {
  const at = server();
  const writer = createHostVideoWriter(at.http);
  const seen: HostVideoState[] = [];
  writer.subscribe((state) => seen.push(state));
  const start = (startSec = 0, takeIndex = 2) => {
    void writer.open(0, "avc1");
    writer.opened?.(takeIndex, {
      segmentIndex: 0,
      startSec,
      clockSec: startSec,
      atSec: 0,
      rung: "1080p30",
    });
  };
  const now = () => seen.at(-1);
  return { ...at, writer, seen, start, now };
}

describe("createHostVideoWriter", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("writes each fragment as it comes, in order, and finishes the segment", async () => {
    const { writer, start, now, files, log } = setup();
    expect(now()).toEqual({
      saving: false,
      stopped: null,
      held: false,
      stuck: false,
    });
    start(12.5);
    void writer.append(0, bytes(2, 1));
    await settle();
    void writer.append(0, bytes(3, 2));
    await settle();
    expect(files).toEqual([[1, 1, 2, 2, 2]]);
    expect(now()?.saving).toBe(true);
    writer.finish?.(0, 5);
    // The next segment is under way before the last one is finished there.
    start(16.5);
    void writer.append(0, bytes(1, 3));
    writer.finish?.(0, 1);
    await settle();
    expect(log).toEqual([
      "open 2 12.5 1080p30",
      "append 2/0 at 0",
      "append 2/0 at 2",
      "finish 2/0 5",
      "open 2 16.5 1080p30",
      "append 2/1 at 0",
      "finish 2/1 1",
    ]);
    expect(now()?.saving).toBe(false);
  });

  it("asks nothing of the server for a segment without video", async () => {
    const { writer, now, log } = setup();
    void writer.open(0, "avc1");
    writer.finish?.(0, 0);
    await settle();
    expect(log).toEqual([]);
    expect(now()?.saving).toBe(false);
  });

  it("is saving from when the camera records, also where one segment follows another", async () => {
    const { writer, seen, now } = setup();
    void writer.open(0, "avc1");
    expect(now()?.saving).toBe(true);
    const first = seen.length;
    writer.opened?.(2, {
      segmentIndex: 0,
      startSec: 0,
      clockSec: 0,
      atSec: 0,
      rung: "1080p30",
    });
    void writer.append(0, bytes(2));
    writer.finish?.(0, 2);
    void writer.open(1, "avc1");
    await settle();
    expect(seen.slice(first).every(({ saving }) => saving)).toBe(true);
    writer.finish?.(1, 0);
    await settle();
    expect(now()?.saving).toBe(false);
  });

  it("has the server drop a segment whose video all came after a pause", async () => {
    const { writer, start, now, log } = setup();
    start();
    void writer.append(0, bytes(3));
    await settle();
    writer.finish?.(0, 0);
    await settle();
    expect(log.at(-1)).toBe("finish 2/0 0");
    expect(now()?.saving).toBe(false);
  });

  it("sends a large fragment in pieces the server takes", async () => {
    const { writer, start, log } = setup();
    start();
    void writer.append(0, bytes(9 * MIB));
    await settle();
    expect(log.slice(1)).toEqual([
      "append 2/0 at 0",
      `append 2/0 at ${String(4 * MIB)}`,
      `append 2/0 at ${String(8 * MIB)}`,
    ]);
  });

  it.each([
    ["is away", new ApiError("gone", "network_error")],
    ["is busy", refusal(503, "video_store_error")],
    ["can't find the project's disk", refusal(404, "project_not_found")],
    ["answers too late", new DOMException("late", "TimeoutError")],
  ])("goes on where it was when the server %s", async (_name, error) => {
    const { writer, start, now, files, log, state } = setup();
    start();
    void writer.append(0, bytes(2));
    await settle();
    state.error = error;
    void writer.append(0, bytes(2, 2));
    writer.finish?.(0, 4);
    await vi.advanceTimersByTimeAsync(2000);
    expect(now()?.stuck).toBe(false);
    await vi.advanceTimersByTimeAsync(18_000);
    expect(now()).toEqual({
      saving: true,
      stopped: null,
      held: false,
      stuck: true,
    });
    // Not a request each moment, but one at least every five seconds.
    const tries = log.length;
    expect(tries).toBeLessThan(10);
    state.error = null;
    await vi.advanceTimersByTimeAsync(5000);
    expect(files).toEqual([[1, 1, 2, 2]]);
    expect(now()).toMatchObject({ saving: false, stuck: false });
  });

  it("stops once it is too far ahead of the server, and not before", async () => {
    const { writer, start, now, state } = setup();
    state.error = new ApiError("gone", "network_error");
    start();
    void writer.append(0, bytes(HELD_MAX_BYTES));
    expect(now()?.stopped).toBeNull();
    void writer.append(0, bytes(1));
    expect(now()).toEqual({
      saving: false,
      stopped: { why: "behind", takeIndex: 2 },
      held: true,
      stuck: false,
    });
  });

  it.each([
    [507, "disk_full", "disk_full"],
    [409, "video_gap", "failed"],
    [413, "video_segment_too_large", "failed"],
    [429, "video_quota_exceeded", "failed"],
  ])(
    "stops for good on %i %s until it may try again",
    async (status, code, why) => {
      const stopped = { why, takeIndex: 2 };
      const { writer, start, now, log, state } = setup();
      start();
      void writer.append(0, bytes(2));
      await settle();
      state.error = refusal(status, code);
      void writer.append(0, bytes(2));
      void writer.append(0, bytes(2));
      await settle();
      expect(now()).toEqual({
        saving: false,
        stopped,
        held: true,
        stuck: false,
      });
      const asked = log.length;
      void writer.append(0, bytes(2));
      writer.finish?.(0, 8);
      await vi.advanceTimersByTimeAsync(60_000);
      expect(log).toHaveLength(asked);

      // The reason stands until some is saved again, so no line blinks.
      writer.allow();
      expect(now()).toEqual({
        saving: false,
        stopped,
        held: false,
        stuck: false,
      });
      start(30);
      await settle();
      expect(now()).toEqual({
        saving: false,
        stopped,
        held: true,
        stuck: false,
      });
      state.error = null;
      writer.allow();
      start(60);
      void writer.append(0, bytes(1));
      await settle();
      expect(now()).toEqual({
        saving: true,
        stopped: null,
        held: false,
        stuck: false,
      });
    },
  );

  it("goes on with the next segment when the server has closed one, and says that its end is lost", async () => {
    const { writer, start, now, files, state } = setup();
    start();
    void writer.append(0, bytes(2));
    await settle();
    state.error = new ApiError("gone", "network_error");
    void writer.append(0, bytes(2));
    writer.finish?.(0, 4);
    await vi.advanceTimersByTimeAsync(5000);
    state.error = refusal(409, "video_upload_gone");
    await vi.advanceTimersByTimeAsync(5000);
    expect(now()).toEqual({
      saving: false,
      stopped: { why: "behind", takeIndex: 2 },
      held: false,
      stuck: false,
    });
    state.error = null;
    start(0, 3);
    void writer.append(0, bytes(3));
    await settle();
    expect(files[1]).toHaveLength(3);
    expect(now()?.stopped).toBeNull();
  });

  it("still says so when a segment from before then is saved after it", async () => {
    const { writer, start, now, files, state } = setup();
    start();
    void writer.append(0, bytes(2));
    await settle();
    state.error = new ApiError("gone", "network_error");
    void writer.append(0, bytes(2));
    writer.finish?.(0, 4);
    start(4);
    void writer.append(0, bytes(3));
    await settle();
    state.error = refusal(409, "video_upload_gone");
    state.at = "append 2/0";
    await vi.advanceTimersByTimeAsync(5000);
    expect(files.map((file) => file.length)).toEqual([2, 3]);
    expect(now()?.stopped).toEqual({ why: "behind", takeIndex: 2 });
    writer.finish?.(0, 3);
    start(8);
    void writer.append(0, bytes(1));
    await settle();
    expect(now()?.stopped).toBeNull();
  });

  it("says nothing of a segment that the server closed with all of it", async () => {
    const { writer, start, now, state } = setup();
    start();
    void writer.append(0, bytes(2));
    await settle();
    state.error = refusal(409, "video_upload_gone");
    writer.finish?.(0, 2);
    await settle();
    expect(now()).toEqual({
      saving: false,
      stopped: null,
      held: false,
      stuck: false,
    });
  });

  it("names the take that loses its video, not the one the refused segment is of", async () => {
    const { writer, start, now, state } = setup();
    state.error = refusal(507, "disk_full");
    start(0, 1);
    writer.finish?.(0, 1);
    start(0, 2);
    await settle();
    expect(now()?.stopped).toEqual({ why: "disk_full", takeIndex: 2 });
  });

  it.each(["take_discarded", "record_consent_required"])(
    "drops the segment without a word on %s",
    async (code) => {
      const { writer, start, now, state } = setup();
      state.error = refusal(409, code);
      start();
      void writer.append(0, bytes(2));
      writer.finish?.(0, 2);
      await settle();
      expect(now()).toEqual({
        saving: false,
        stopped: null,
        held: false,
        stuck: false,
      });
    },
  );
});
