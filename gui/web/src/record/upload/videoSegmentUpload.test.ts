import { md5 } from "@noble/hashes/legacy.js";
import { sha256 } from "@noble/hashes/sha2.js";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../utils/apiError";
import {
  createVideoUploadPacer,
  VideoUploadCancelledError,
} from "../keeper/videoUploadPacer";
import {
  VideoAuthMissingError,
  type VideoCompleteBody,
  VideoHeldError,
  VideoPartRefusedError,
  type VideoPresignAnswer,
  type VideoPresignBody,
  type VideoTransport,
} from "./videoHttp";
import {
  classifyVideoUploadFault,
  createGuestVideoUploader,
  type HoldReason,
  type SegmentUpload,
  type UploadFault,
  type UploadSegmentState,
  type UploadSource,
  VIDEO_STEP_RETRY,
  VideoUploadFaultError,
} from "./videoSegmentUpload";

const PART = 16 * 1024 * 1024;
const HOLD_MS = 5 * 60_000;

afterEach(() => {
  vi.unstubAllGlobals();
});

const refused = (code: string | null, status: number, retryAfter?: number) =>
  new ApiError("server text", code, status, null, null, retryAfter ?? null);

const retry: UploadFault = { kind: "retry" };
const hold = (
  scope: "segment" | "room",
  reason: HoldReason = "other",
): UploadFault => ({ kind: "hold", scope, reason });
const stop = (code: string): UploadFault => ({ kind: "stop", code });

describe("classifyVideoUploadFault", () => {
  it.each<[string, unknown, number, UploadFault]>([
    ["network", new ApiError("x", "network_error"), 0, retry],
    ["timeout", new DOMException("x", "TimeoutError"), 0, retry],
    ["408", refused(null, 408), 0, retry],
    ["425", refused(null, 425), 0, retry],
    ["429", refused("rate_limited", 429), 0, retry],
    ["503", refused("video_store_error", 503), 0, retry],
    ["html 502", refused(null, 502), 0, retry],
    ["bad json", new SyntaxError("x"), 0, retry],
    ["unknown throw", new Error("x"), 0, retry],
    ["parts missing", refused("video_parts_missing", 409), 1, retry],
    ["upload gone", refused("video_upload_gone", 409), 2, retry],
    ["object rejected", refused("video_object_rejected", 409), 1, retry],
    ["put refused", new VideoPartRefusedError(403), 2, retry],
    [
      "third parts missing",
      refused("video_parts_missing", 409),
      3,
      hold("segment"),
    ],
    ["third put refusal", new VideoPartRefusedError(400), 3, hold("segment")],
    ["404", refused("record_room_not_found", 404), 0, hold("room")],
    ["video disabled", refused("video_disabled", 403), 0, hold("room")],
    ["unknown 403", refused("something", 403), 0, hold("room")],
    ["consent", refused("record_consent_required", 403), 0, hold("segment")],
    [
      "take discarded",
      refused("take_discarded", 409),
      0,
      stop("take_discarded"),
    ],
    [
      "conflict",
      refused("video_segment_conflict", 409),
      0,
      stop("video_segment_conflict"),
    ],
    [
      "attempts",
      refused("video_attempts_exceeded", 409),
      0,
      stop("video_attempts_exceeded"),
    ],
    [
      "too large",
      refused("video_segment_too_large", 413),
      0,
      stop("video_segment_too_large"),
    ],
    ["quota", refused("video_quota_exceeded", 413), 0, hold("segment")],
    [
      "full for good",
      refused("video_session_full", 413),
      0,
      { kind: "stop", code: "video_session_full" },
    ],
    ["no lease", new VideoAuthMissingError(), 0, hold("segment")],
    [
      "no direct path",
      new VideoHeldError("no_direct"),
      0,
      hold("room", "no_direct"),
    ],
    ["no room key", new VideoHeldError("no_key"), 0, hold("room", "no_key")],
    [
      "no answer from the host's page",
      new VideoHeldError("no_bucket"),
      0,
      hold("room", "no_bucket"),
    ],
    ["host disk full", refused("disk_full", 507), 0, retry],
    ["400", refused("record_upload_refused", 400), 0, hold("segment")],
    ["401", refused(null, 401), 0, hold("segment")],
    ["422", refused(null, 422), 0, hold("segment")],
    ["413 without code", refused(null, 413), 0, hold("segment")],
    ["418", refused(null, 418), 0, hold("segment")],
    ["unknown 409", refused("video_new_thing", 409), 0, hold("segment")],
  ])("%s", (_name, error, refusals, fault) => {
    expect(classifyVideoUploadFault(error, refusals)).toEqual(fault);
  });

  it("returns a fault error's own fault", () => {
    const fault = hold("room", "no_bucket");
    expect(
      classifyVideoUploadFault(new VideoUploadFaultError(fault, 1), 9),
    ).toEqual(fault);
  });

  it("retries a retry or a hold without limit, never a stop or a plain throw", () => {
    const wait = new VideoUploadFaultError(hold("room"), 1234);
    expect(VIDEO_STEP_RETRY.maxAttempts).toBe(Number.POSITIVE_INFINITY);
    expect(VIDEO_STEP_RETRY.isRetryable?.(wait, 1)).toBe(true);
    expect(VIDEO_STEP_RETRY.delayMs?.(wait, 1)).toBe(1234);
    expect(
      VIDEO_STEP_RETRY.isRetryable?.(
        new VideoUploadFaultError(stop("take_discarded"), null),
        1,
      ),
    ).toBe(false);
    expect(VIDEO_STEP_RETRY.isRetryable?.(new Error("bug"), 1)).toBe(false);
  });
});

type Server = {
  answer: (body: VideoPresignBody) => Partial<VideoPresignAnswer>;
  completeState: () => string;
  put: (n: number) => void;
  checksum: "sha256" | "md5";
};

function fakeTransport(overrides: Partial<Server> = {}) {
  const stored = new Set<number>();
  const presigns: VideoPresignBody[] = [];
  const completes: VideoCompleteBody[] = [];
  const puts: number[] = [];
  const timeouts: number[] = [];
  const server: Server = {
    answer: () => ({}),
    completeState: () => "uploaded",
    put: () => undefined,
    checksum: "sha256",
    ...overrides,
  };
  const transport: VideoTransport = {
    presign: async (body) => {
      presigns.push(body);
      const count = Math.ceil(body.declared_bytes / PART);
      return {
        mode: "direct",
        state: "open",
        checksum: server.checksum,
        part_bytes: PART,
        part_count: count,
        uploaded: [...stored],
        parts: body.parts
          .filter((part) => !stored.has(part.n))
          .map((part) => ({
            n: part.n,
            url: `https://bucket.example/p${String(part.n)}?secret=1`,
            content_length: Math.min(
              PART,
              body.declared_bytes - (part.n - 1) * PART,
            ),
            headers: {},
          })),
        ...server.answer(body),
      } as VideoPresignAnswer;
    },
    putPart: async (part, _bytes, timeoutMs) => {
      puts.push(part.n);
      timeouts.push(timeoutMs);
      server.put(part.n);
      stored.add(part.n);
    },
    complete: async (body) => {
      completes.push(body);
      return { state: server.completeState() };
    },
    status: async () => ({ segments: [] }),
  };
  return { transport, server, stored, presigns, completes, puts, timeouts };
}

function sourceOf(
  bytes: number,
  extra: { take?: number; segment?: number; read?: UploadSource["read"] } = {},
) {
  const data = new Uint8Array(bytes).fill(3);
  const reads: [number, number][] = [];
  const source: UploadSource = {
    segment: {
      v: 1,
      take: extra.take ?? 0,
      segment: extra.segment ?? 0,
      rung: "1080p30",
      startSec: 40,
      bytes,
      durationSec: 2,
      sha256: "a".repeat(64),
    },
    read:
      extra.read ??
      (async (start, end) => {
        reads.push([start, end]);
        return data.subarray(start, end);
      }),
    durable: true,
  };
  return { source, reads };
}

const signal = () => new AbortController().signal;

async function fault(upload: SegmentUpload) {
  const error = await upload.step(signal()).then(
    (value) => {
      throw new Error(`step resolved ${value}`);
    },
    (err: unknown) => err,
  );
  expect(error).toBeInstanceOf(VideoUploadFaultError);
  return error as VideoUploadFaultError;
}

async function run(upload: SegmentUpload) {
  const steps: string[] = [];
  for (let i = 0; i < 40; i += 1) {
    const outcome = await upload.step(signal());
    steps.push(outcome);
    if (outcome === "done") break;
  }
  return steps;
}

const base64 = (bytes: Uint8Array) => btoa(String.fromCharCode(...bytes));

describe("straight to the host's page", () => {
  const peerParts = (body: VideoPresignBody): Partial<VideoPresignAnswer> => ({
    mode: "peer",
    parts: body.parts.map(({ n }) => ({
      n,
      content_length: Math.min(PART, body.declared_bytes - (n - 1) * PART),
      ticket: `ticket-${String(n)}`,
    })),
  });

  function peerServer(send: () => Promise<void> = async () => undefined) {
    const server = fakeTransport({ answer: peerParts });
    const sent: { ticket: string; bytes: number; timeoutMs: number }[] = [];
    const transport: VideoTransport = {
      ...server.transport,
      sendPart: async (ticket, bytes, timeoutMs) => {
        sent.push({ ticket, bytes: bytes.byteLength, timeoutMs });
        await send();
      },
    };
    return { ...server, transport, sent };
  }

  it("sends each part with its ticket, then completes like any upload", async () => {
    const server = peerServer();
    const upload = createGuestVideoUploader(server.transport).handler(
      sourceOf(PART + 5).source,
    );
    expect(await run(upload)).toEqual(["more", "more", "done"]);
    expect(server.sent.map(({ ticket, bytes }) => [ticket, bytes])).toEqual([
      ["ticket-1", PART],
      ["ticket-2", 5],
    ]);
    expect(server.puts).toEqual([]);
    expect(server.completes).toHaveLength(1);
  });

  it("holds the whole room without a direct path, until a retry", async () => {
    let reachable = false;
    const server = peerServer(async () => {
      if (!reachable) throw new VideoHeldError("no_direct");
    });
    const uploader = createGuestVideoUploader(server.transport, () => 0);
    const upload = uploader.handler(sourceOf(8).source);
    const held = await fault(upload);
    expect(held.fault).toEqual(hold("room", "no_direct"));
    expect(held.waitMs).toBe(HOLD_MS);
    const asked = server.presigns.length;
    const other = uploader.handler(sourceOf(8, { segment: 1 }).source);
    expect((await fault(other)).fault).toEqual(hold("room", "no_direct"));
    expect(server.presigns).toHaveLength(asked);

    reachable = true;
    uploader.retryNow();
    expect(await run(upload)).toEqual(["more", "done"]);
  });

  it("gives a slow connection twice the time on the next try", async () => {
    let slow = true;
    const server = peerServer(async () => {
      if (slow) throw new DOMException("slow", "TimeoutError");
    });
    const upload = createGuestVideoUploader(server.transport).handler(
      sourceOf(8).source,
    );
    expect((await fault(upload)).fault).toEqual(retry);
    slow = false;
    await run(upload);
    const [first, second] = server.sent;
    expect(second?.timeoutMs).toBe(2 * (first?.timeoutMs ?? 0));
  });

  it("holds as without a bucket on a page that can't connect to the host", async () => {
    const server = fakeTransport({ answer: peerParts });
    const upload = createGuestVideoUploader(server.transport).handler(
      sourceOf(8).source,
    );
    expect((await fault(upload)).fault).toEqual(hold("room", "no_bucket"));
  });
});

describe("guest video segment upload", () => {
  const make = (
    server: ReturnType<typeof fakeTransport>,
    bytes = 8,
    nowMs?: () => number,
  ) =>
    createGuestVideoUploader(server.transport, nowMs).handler(
      sourceOf(bytes).source,
    );

  it("keeps the stored bytes across a fault until a presign corrects them", async () => {
    let calls = 0;
    const server = fakeTransport({
      put: () => {
        calls += 1;
        if (calls === 2) throw new Error("Video part upload failed");
      },
    });
    const upload = make(server, 2 * PART + 5);
    expect(upload.storedBytes()).toBe(0);
    await upload.step(signal());
    expect(upload.storedBytes()).toBe(PART);
    await fault(upload);
    expect(upload.storedBytes()).toBe(PART);
    server.stored.delete(1);
    server.stored.add(3);
    await upload.step(signal());
    expect(upload.storedBytes()).toBe(PART + 5);
    expect(await run(upload)).toEqual(["more", "done"]);
    expect(upload.storedBytes()).toBe(2 * PART + 5);
  });

  it("counts every byte as stored when the host already has the segment", async () => {
    const server = fakeTransport({
      answer: () => ({ state: "uploaded", parts: [] }),
    });
    const upload = make(server, 8);
    expect(await upload.step(signal())).toBe("done");
    expect(upload.storedBytes()).toBe(8);
  });

  it("sends one missing part per step and completes on the step after", async () => {
    const server = fakeTransport();
    server.stored.add(2);
    const { source, reads } = sourceOf(2 * PART + 5);
    const upload = createGuestVideoUploader(server.transport).handler(source);

    expect(await upload.step(signal())).toBe("more");
    expect(server.puts).toEqual([1]);
    expect(await run(upload)).toEqual(["more", "done"]);

    expect(server.puts).toEqual([1, 3]);
    expect(reads).toEqual([
      [0, PART],
      [2 * PART, 2 * PART + 5],
    ]);
    expect(server.presigns[0]).toEqual({
      take_index: 0,
      segment_index: 0,
      sha256: "a".repeat(64),
      declared_bytes: 2 * PART + 5,
      start_session_sec: 40,
      duration_sec: 2,
      rung_id: "1080p30",
      parts: [],
    });
    expect(server.presigns.map((p) => p.parts.map((part) => part.n))).toEqual([
      [],
      [1],
      [3],
    ]);
    expect(server.completes).toEqual([
      { take_index: 0, segment_index: 0, sha256: "a".repeat(64) },
    ]);
  });

  it.each([
    ["sha256", "WebCrypto", sha256],
    ["sha256", "noble", sha256],
    ["md5", "WebCrypto", md5],
  ] as const)("digests a part as %s with %s", async (checksum, with_, hash) => {
    if (with_ === "noble") vi.stubGlobal("crypto", {});
    const server = fakeTransport({ checksum });
    await run(make(server));
    expect(server.presigns[1]?.parts).toEqual([
      { n: 1, digest_b64: base64(hash(new Uint8Array(8).fill(3))) },
    ]);
  });

  it("presigns again after a refused URL", async () => {
    let calls = 0;
    const server = fakeTransport({
      put: () => {
        calls += 1;
        if (calls === 1) throw new VideoPartRefusedError(403);
      },
    });
    const upload = make(server);
    const error = await fault(upload);
    expect(error.fault).toEqual(retry);
    expect(error.waitMs).toBeNull();
    expect(await run(upload)).toEqual(["more", "done"]);
    expect(server.presigns.map((p) => p.parts.length)).toEqual([0, 1, 0, 1]);
  });

  it("resends only the part missing at complete and holds on the third round", async () => {
    const server = fakeTransport();
    let missing = 0;
    server.server.completeState = () => {
      missing += 1;
      server.stored.delete(2);
      throw refused("video_parts_missing", 409);
    };
    const upload = make(server, PART + 4);
    const faults: UploadFault[] = [];
    while (missing < 3) {
      await upload.step(signal()).then(
        () => undefined,
        (err: VideoUploadFaultError) => faults.push(err.fault),
      );
    }
    expect(server.puts).toEqual([1, 2, 2, 2]);
    expect(faults).toEqual([retry, retry, hold("segment")]);
  });

  it("counts a later refusal from zero after a hold", async () => {
    const server = fakeTransport({
      put: () => {
        throw new VideoPartRefusedError(400);
      },
    });
    const upload = make(server);
    const faults: UploadFault[] = [];
    for (let i = 0; i < 4; i += 1) faults.push((await fault(upload)).fault);
    expect(faults).toEqual([retry, retry, hold("segment"), retry]);
  });

  it("does not reset the refusal count on a good PUT", async () => {
    let calls = 0;
    const server = fakeTransport({
      put: () => {
        calls += 1;
        if (calls !== 3) throw new VideoPartRefusedError(403);
      },
    });
    const upload = make(server, PART + 4);
    await fault(upload);
    await fault(upload);
    expect(await upload.step(signal())).toBe("more");
    expect((await fault(upload)).fault).toEqual(hold("segment"));
  });

  it("is done once after a lost complete answer", async () => {
    const server = fakeTransport();
    let lost = true;
    server.server.completeState = () => {
      if (lost) {
        lost = false;
        server.server.answer = () => ({ state: "uploaded", parts: [] });
        throw new ApiError("x", "network_error");
      }
      return "uploaded";
    };
    const upload = make(server);
    expect(await upload.step(signal())).toBe("more");
    expect((await fault(upload)).fault).toEqual(retry);
    expect(await upload.step(signal())).toBe("done");
    expect(server.completes).toHaveLength(1);
    expect(server.puts).toEqual([1]);
  });

  it.each<[string, string, UploadFault | "done", UploadFault | "done"]>([
    ["uploaded", "uploaded", "done", "done"],
    ["staged", "staged", "done", "done"],
    ["landed", "landed", "done", "done"],
    ["land_failed", "land_failed", "done", "done"],
    ["failed", "failed", retry, retry],
    ["expired", "expired", retry, retry],
    ["refused", "refused", stop("refused"), stop("refused")],
    ["discarded", "discarded", stop("discarded"), stop("discarded")],
    ["an unknown state", "vanished", hold("segment"), hold("segment")],
  ])(
    "reads %s from presign and complete",
    async (_, state, presign, complete) => {
      const outcome = async (upload: SegmentUpload) =>
        upload.step(signal()).then(
          (value) => value,
          (err: VideoUploadFaultError) => err.fault,
        );
      const fromPresign = fakeTransport({
        answer: () => ({ state, parts: [] }),
      });
      expect(await outcome(make(fromPresign))).toEqual(presign);
      expect(fromPresign.completes).toEqual([]);

      const fromComplete = fakeTransport({ completeState: () => state });
      fromComplete.stored.add(1);
      expect(await outcome(make(fromComplete))).toEqual(complete);
      expect(fromComplete.completes).toHaveLength(1);
    },
  );

  it("completes a completing segment and retries when it is still not over", async () => {
    const done = fakeTransport({
      answer: () => ({ state: "completing", parts: [] }),
    });
    expect(await make(done).step(signal())).toBe("done");
    expect(done.completes).toHaveLength(1);

    for (const state of ["completing", "open"]) {
      const again = fakeTransport({ completeState: () => state });
      again.stored.add(1);
      expect((await fault(make(again))).fault).toEqual(retry);
    }
  });

  it("holds a segment with no state, an unknown state or a shape it did not ask for", async () => {
    for (const answer of [
      { state: undefined },
      { part_bytes: PART / 2 },
      { part_count: 9 },
      { checksum: null },
    ]) {
      const server = fakeTransport({ answer: () => answer });
      expect((await fault(make(server))).fault).toEqual(hold("segment"));
      expect(server.puts).toEqual([]);
    }
  });

  it("retries a part with no URL and holds one with the wrong length", async () => {
    const none = fakeTransport({
      answer: (body) => (body.parts.length ? { parts: [] } : {}),
    });
    expect((await fault(make(none))).fault).toEqual(retry);

    const wrong = fakeTransport({
      answer: (body) =>
        body.parts.length
          ? {
              parts: [
                { n: 1, url: "https://b/x", content_length: 7, headers: {} },
              ],
            }
          : {},
    });
    expect((await fault(make(wrong))).fault).toEqual(hold("segment"));
    expect(wrong.puts).toEqual([]);
  });

  it("relearns the checksum mode after any failure", async () => {
    const server = fakeTransport({ checksum: "sha256" });
    let first = true;
    server.server.put = () => {
      if (first) {
        first = false;
        server.server.checksum = "md5";
        throw refused("record_upload_refused", 400);
      }
    };
    const upload = make(server);
    await fault(upload);
    await run(upload);
    expect(server.presigns.at(-1)?.parts[0]?.digest_b64).toHaveLength(24);
  });

  it("sends nothing on a short or failed read", async () => {
    for (const read of [
      async () => new Uint8Array(3),
      async () => {
        throw new Error("disk gone");
      },
    ]) {
      const server = fakeTransport();
      const upload = createGuestVideoUploader(server.transport).handler(
        sourceOf(8, { read }).source,
      );
      expect((await fault(upload)).fault).toEqual(hold("segment"));
      expect(server.puts).toEqual([]);
      expect(server.presigns).toHaveLength(1);
    }
  });

  it("doubles the PUT timeout on each PUT timeout up to 12 minutes", async () => {
    const server = fakeTransport({
      put: () => {
        throw new DOMException("x", "TimeoutError");
      },
    });
    const upload = make(server);
    for (let i = 0; i < 4; i += 1) {
      expect((await fault(upload)).fault).toEqual(retry);
    }
    expect(server.timeouts).toEqual([180_000, 360_000, 720_000, 720_000]);
  });

  it("changes no counter and no gate on an abort or a cancel", async () => {
    const controller = new AbortController();
    const reason = new Error("preempted");
    let mode: "abort" | "cancel" | "refuse" = "abort";
    const server = fakeTransport({
      put: () => {
        if (mode === "abort") {
          controller.abort(reason);
          throw reason;
        }
        if (mode === "cancel") {
          throw new VideoUploadCancelledError("t", "video");
        }
        throw new VideoPartRefusedError(403);
      },
    });
    const upload = make(server);
    await expect(upload.step(controller.signal)).rejects.toBe(reason);
    mode = "cancel";
    await expect(upload.step(signal())).rejects.toBeInstanceOf(
      VideoUploadCancelledError,
    );
    mode = "refuse";
    expect((await fault(upload)).fault).toEqual(retry);
    expect((await fault(upload)).fault).toEqual(retry);
    expect((await fault(upload)).fault).toEqual(hold("segment"));
  });

  it("caps a Retry-After at five minutes and keeps secrets out of the message", async () => {
    const server = fakeTransport();
    server.server.put = () => {
      throw refused("rate_limited", 429, 900);
    };
    const error = await fault(make(server));
    expect(error.waitMs).toBe(HOLD_MS);
    expect(error.message).not.toMatch(/bucket|secret|server text/);
    expect(error.cause).toBeUndefined();
  });
});

describe("guest video upload gate", () => {
  function fakeClock() {
    let now = 0;
    let next = 1;
    const timers = new Map<number, { at: number; fn: () => void }>();
    const settle = async () => {
      for (let i = 0; i < 2000; i += 1) await Promise.resolve();
    };
    return {
      clock: {
        nowMs: () => now,
        setTimer: (fn: () => void, ms: number) => {
          timers.set(next, { at: now + ms, fn });
          return next++;
        },
        clearTimer: (handle: unknown) => {
          timers.delete(handle as number);
        },
      },
      nowMs: () => now,
      settle,
      advanceBy: async (ms: number) => {
        now += ms;
        for (const [id, timer] of [...timers]) {
          if (timer.at <= now) {
            timers.delete(id);
            timer.fn();
          }
        }
        await settle();
      },
    };
  }

  function harness(server: ReturnType<typeof fakeTransport>) {
    vi.stubGlobal("crypto", {});
    const time = fakeClock();
    const pacer = createVideoUploadPacer({ clock: time.clock });
    const uploader = createGuestVideoUploader(
      server.transport,
      time.nowMs,
      () => 0,
    );
    const done: string[] = [];
    const add = (take: number, segment: number) => {
      const upload = uploader.handler(sourceOf(8, { take, segment }).source);
      let seq: number | undefined;
      const next = () => {
        const task = pacer.enqueue({
          lane: "video",
          tag: "video-segment",
          seq,
          retry: VIDEO_STEP_RETRY,
          run: async (s) => {
            if ((await upload.step(s)) === "more") next();
            else done.push(`${String(take)}:${String(segment)}`);
          },
        });
        seq ??= task.seq;
      };
      next();
    };
    return { time, pacer, uploader, add, done };
  }

  it("asks once for fifty segments while the bucket is off and recovers", async () => {
    let off = true;
    const server = fakeTransport({
      answer: () => (off ? { mode: "unavailable" } : { state: "uploaded" }),
    });
    const h = harness(server);
    for (let i = 0; i < 50; i += 1) h.add(0, i);
    await h.time.settle();
    expect(server.presigns).toHaveLength(1);

    await h.time.advanceBy(HOLD_MS - 1);
    expect(server.presigns).toHaveLength(1);
    await h.time.advanceBy(1);
    expect(server.presigns).toHaveLength(2);

    h.uploader.retryNow();
    h.pacer.wakeRetries("video-segment");
    await h.time.settle();
    expect(server.presigns).toHaveLength(3);

    off = false;
    await h.time.advanceBy(HOLD_MS);
    expect(h.done).toHaveLength(50);
    expect(server.presigns).toHaveLength(53);
  });

  it("holds only the segment the host refuses for consent", async () => {
    const server = fakeTransport({
      answer: (body) => {
        if (body.take_index === 0 && body.segment_index === 1) {
          throw refused("record_consent_required", 403);
        }
        return { state: "uploaded" };
      },
    });
    const h = harness(server);
    h.add(0, 1);
    h.add(0, 0);
    h.add(1, 0);
    await h.time.settle();
    expect(h.done).toEqual(["0:0", "1:0"]);
    expect(server.presigns).toHaveLength(3);
  });

  it("lets a half-sent segment finish when a later one is over quota", async () => {
    const server = fakeTransport({
      answer: (body) => {
        if (body.segment_index === 1) {
          throw refused("video_quota_exceeded", 413);
        }
        return {};
      },
    });
    const h = harness(server);
    h.add(0, 1);
    h.add(0, 0);
    await h.time.settle();
    expect(h.done).toEqual(["0:0"]);
  });

  it("sends one request per wait for the whole backlog while rate limited", async () => {
    let limited = true;
    const server = fakeTransport({
      answer: () => {
        if (limited) throw refused("rate_limited", 429, 1);
        return { state: "uploaded" };
      },
    });
    const h = harness(server);
    for (let i = 0; i < 12; i += 1) h.add(0, i);
    await h.time.settle();
    expect(server.presigns).toHaveLength(1);
    for (const [wait, asked] of [
      [1000, 2],
      [2000, 3],
      [4000, 4],
    ] as const) {
      await h.time.advanceBy(wait - 1);
      expect(server.presigns).toHaveLength(asked - 1);
      await h.time.advanceBy(1);
      expect(server.presigns).toHaveLength(asked);
    }
    limited = false;
    await h.time.advanceBy(8000);
    expect(h.done).toHaveLength(12);
  });

  it("closes the room for a Retry-After on a 503", async () => {
    const server = fakeTransport({
      answer: () => {
        throw refused("video_store_error", 503, 15);
      },
    });
    const h = harness(server);
    h.add(0, 0);
    h.add(1, 0);
    await h.time.settle();
    expect(server.presigns).toHaveLength(1);
    await h.time.advanceBy(14_999);
    expect(server.presigns).toHaveLength(1);
    await h.time.advanceBy(1);
    expect(server.presigns).toHaveLength(2);
  });

  it("adds jitter, starts the wait over after an answer and keeps what it knew", async () => {
    let now = 0;
    let limited = false;
    const server = fakeTransport({
      answer: (body) => {
        if (limited && body.parts.length) throw refused("rate_limited", 429);
        return {};
      },
    });
    vi.stubGlobal("crypto", {});
    const upload = createGuestVideoUploader(
      server.transport,
      () => now,
      () => 0.5,
    ).handler(sourceOf(8).source);
    limited = true;
    for (const wait of [1500, 3000]) {
      expect((await fault(upload)).waitMs).toBe(wait);
      now += wait;
    }
    expect(server.presigns.map((p) => p.parts.length)).toEqual([0, 1, 1]);
    limited = false;
    expect(await upload.step(signal())).toBe("more");
    server.server.completeState = () => {
      throw refused("rate_limited", 429);
    };
    expect((await fault(upload)).waitMs).toBe(1500);
  });

  it("ignores a hold from a request sent before retryNow", async () => {
    let refuse: (error: unknown) => void = () => undefined;
    const server = fakeTransport({ answer: () => ({ state: "uploaded" }) });
    const { presign } = server.transport;
    let first = true;
    const transport: VideoTransport = {
      ...server.transport,
      presign: (body, s) => {
        if (!first) return presign(body, s);
        first = false;
        return new Promise((_, reject) => {
          refuse = reject;
        });
      },
    };
    const uploader = createGuestVideoUploader(transport, () => 0);
    const upload = uploader.handler(sourceOf(8).source);
    const old = fault(upload);
    uploader.retryNow();
    refuse(refused("invalid_lease", 403));
    expect((await old).waitMs).toBeNull();
    expect(await upload.step(signal())).toBe("done");
  });

  it("closes no gate for a missing lease", async () => {
    let lease = false;
    const server = fakeTransport({
      answer: () => {
        if (!lease) {
          lease = true;
          throw new VideoAuthMissingError();
        }
        return { state: "uploaded" };
      },
    });
    const h = harness(server);
    h.add(0, 0);
    h.add(0, 1);
    await h.time.settle();
    expect(h.done).toEqual(["0:1"]);
  });
});

describe("progressive open-segment video upload", () => {
  const FINAL_SHA = "b".repeat(64);

  function openSource(initialBufferBytes: number) {
    let buffer = new Uint8Array(initialBufferBytes).fill(7);
    let state: UploadSegmentState = {
      open: true,
      durableBytes: 0,
      durableDurationSec: 0,
      startSec: 12,
      rung: "1080p30",
    };
    const reads: [number, number][] = [];
    const source: UploadSource = {
      segment: {
        v: 1,
        take: 0,
        segment: 0,
        rung: "1080p30",
        startSec: 12,
        bytes: 0,
        durationSec: 0,
        sha256: "",
      },
      read: async (start, end) => {
        reads.push([start, end]);
        return buffer.subarray(start, Math.min(end, buffer.byteLength));
      },
      durable: true,
      progress: () => state,
    };
    return {
      source,
      reads,
      setDurable: (durableBytes: number, durableDurationSec: number) => {
        state = {
          open: true,
          durableBytes,
          durableDurationSec,
          startSec: 12,
          rung: "1080p30",
        };
      },
      shrinkBuffer: (bytes: number) => {
        buffer = buffer.slice(0, bytes);
      },
      seal: (bytes: number, durationSec: number, sha256 = FINAL_SHA) => {
        state = {
          open: false,
          bytes,
          durationSec,
          sha256,
          startSec: 12,
          rung: "1080p30",
        };
      },
    };
  }

  it("uploads full 16 MiB parts while open, waits between boundaries, and seals with final sha256 + tail", async () => {
    vi.stubGlobal("crypto", {});
    const server = fakeTransport();
    const src = openSource(2 * PART + 128);
    const upload = createGuestVideoUploader(server.transport).handler(
      src.source,
    );

    // Below 16 MiB: waits without calling presign or complete.
    src.setDurable(PART - 1, 8);
    expect(await upload.step(signal())).toBe("wait");
    expect(server.presigns).toEqual([]);
    expect(server.completes).toEqual([]);
    expect(upload.storedBytes()).toBe(0);

    // Crosses 16 MiB: presigns without sha256, uploads part 1, then waits.
    src.setDurable(PART + 4096, 12);
    expect(await upload.step(signal())).toBe("more");
    expect(server.puts).toEqual([1]);
    expect(upload.storedBytes()).toBe(PART);
    expect(server.presigns[0]).toEqual({
      take_index: 0,
      segment_index: 0,
      declared_bytes: PART,
      start_session_sec: 12,
      duration_sec: 12,
      rung_id: "1080p30",
      parts: [],
    });
    expect(Object.hasOwn(server.presigns[0]!, "sha256")).toBe(false);
    expect(Object.hasOwn(server.presigns[1]!, "sha256")).toBe(false);
    expect(server.completes).toEqual([]);

    // Still below 32 MiB: waits cleanly without network calls or complete.
    expect(await upload.step(signal())).toBe("wait");
    expect(server.presigns).toHaveLength(2);
    expect(server.completes).toEqual([]);

    // Crosses 32 MiB: re-presigns with 32 MiB (still no sha256) and uploads part 2.
    src.setDurable(2 * PART + 128, 24);
    expect(await upload.step(signal())).toBe("more");
    expect(server.puts).toEqual([1, 2]);
    expect(upload.storedBytes()).toBe(2 * PART);
    expect(server.presigns[2]).toMatchObject({
      declared_bytes: 2 * PART,
      duration_sec: 24,
    });
    expect(Object.hasOwn(server.presigns[2]!, "sha256")).toBe(false);
    expect(await upload.step(signal())).toBe("wait");
    expect(server.completes).toEqual([]);

    // Seals at 2 * PART + 128: invalidates open cache, presigns with final sha256,
    // uploads only tail part 3, then completes.
    src.seal(2 * PART + 128, 25);
    expect(await upload.step(signal())).toBe("more");
    expect(server.puts).toEqual([1, 2, 3]);
    expect(server.presigns[3]).toEqual({
      take_index: 0,
      segment_index: 0,
      sha256: FINAL_SHA,
      declared_bytes: 2 * PART + 128,
      start_session_sec: 12,
      duration_sec: 25,
      rung_id: "1080p30",
      parts: [],
    });
    expect(upload.storedBytes()).toBe(2 * PART + 128);
    expect(await upload.step(signal())).toBe("done");
    expect(server.completes).toEqual([
      { take_index: 0, segment_index: 0, sha256: FINAL_SHA },
    ]);
  });

  it("still presigns with final sha256 before complete when sealed at an exact 16 MiB multiple", async () => {
    vi.stubGlobal("crypto", {});
    const server = fakeTransport();
    const src = openSource(PART);
    const upload = createGuestVideoUploader(server.transport).handler(
      src.source,
    );

    src.setDurable(PART, 10);
    expect(await upload.step(signal())).toBe("more");
    expect(await upload.step(signal())).toBe("wait");
    expect(server.puts).toEqual([1]);
    expect(server.completes).toEqual([]);

    src.seal(PART, 10);
    expect(await upload.step(signal())).toBe("done");
    expect(server.puts).toEqual([1]);
    expect(server.presigns.at(-1)).toMatchObject({
      sha256: FINAL_SHA,
      declared_bytes: PART,
      parts: [],
    });
    expect(server.completes).toEqual([
      { take_index: 0, segment_index: 0, sha256: FINAL_SHA },
    ]);
  });

  it("re-uploads a shortened tail when cutLateEnd shrinks the segment before sealing", async () => {
    vi.stubGlobal("crypto", {});
    const server = fakeTransport();
    const src = openSource(PART + 1024);
    const upload = createGuestVideoUploader(server.transport).handler(
      src.source,
    );

    // Part 1 uploaded while open.
    src.setDurable(PART + 1024, 14);
    expect(await upload.step(signal())).toBe("more");
    expect(server.puts).toEqual([1]);
    expect(upload.storedBytes()).toBe(PART);

    // cutLateEnd trims segment to 1024 bytes; backend's matching_uploaded_parts drops part 1.
    src.shrinkBuffer(1024);
    server.stored.delete(1);
    src.seal(1024, 4);

    expect(await upload.step(signal())).toBe("more");
    expect(server.puts).toEqual([1, 1]);
    expect(server.presigns.at(-1)?.sha256).toBe(FINAL_SHA);
    expect(server.presigns.at(-1)?.declared_bytes).toBe(1024);
    expect(upload.storedBytes()).toBe(1024);
    expect(await upload.step(signal())).toBe("done");
    expect(server.completes).toHaveLength(1);
  });

  it("discards a short open read caused by simultaneous cutLateEnd and seals cleanly", async () => {
    vi.stubGlobal("crypto", {});
    const server = fakeTransport();
    let sealedNow = false;
    let state: UploadSegmentState = {
      open: true,
      durableBytes: PART,
      durableDurationSec: 10,
      startSec: 0,
      rung: "1080p30",
    };
    const finalBytes = new Uint8Array(512).fill(9);
    const source: UploadSource = {
      segment: {
        v: 1,
        take: 0,
        segment: 0,
        rung: "1080p30",
        startSec: 0,
        bytes: 0,
        durationSec: 0,
        sha256: "",
      },
      progress: () => state,
      read: async (start, end) => {
        if (!sealedNow) {
          // Simulate cutLateEnd truncating + sealing concurrently during the open read.
          sealedNow = true;
          state = {
            open: false,
            bytes: finalBytes.byteLength,
            durationSec: 2,
            sha256: FINAL_SHA,
            startSec: 0,
            rung: "1080p30",
          };
          return finalBytes;
        }
        return finalBytes.subarray(start, end);
      },
      durable: true,
    };
    const upload = createGuestVideoUploader(server.transport).handler(source);
    expect(await upload.step(signal())).toBe("more");
    expect(server.puts).toEqual([1]);
    expect(server.presigns.at(-1)).toMatchObject({
      sha256: FINAL_SHA,
      declared_bytes: 512,
    });
    expect(await upload.step(signal())).toBe("done");
    expect(server.completes).toEqual([
      { take_index: 0, segment_index: 0, sha256: FINAL_SHA },
    ]);
  });
});
