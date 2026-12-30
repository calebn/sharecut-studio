import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { commandLocks } from "../test/commandLocks";
import { createFakeSyncOpfs } from "../test/fakeSyncOpfs";
import { sendCounts, testUploader } from "../test/videoSend";
import {
  type UseVideoKeeperCaptureOptions,
  useVideoKeeperCapture,
  type VideoPreflightBrowserAdapter,
  type VideoSegmentUploadHandler,
} from "./index";
import type { SealedSegmentDescriptor } from "./keeper/videoKeeperRuntime";
import {
  createMemoryWriterSink,
  createSegmentSource,
  createSegmentUploadJob,
  type SegmentOutcomeRecord,
  type SegmentUploadJob,
  scheduleSegmentUploadStep,
} from "./keeper/videoKeeperWriterHelpers";
import { parseVideoSegmentRecord } from "./keeper/videoSegmentRecord";
import {
  createVideoUploadPacer,
  type PacerClock,
  type UploadTaskHandle,
  type VideoUploadPacer,
} from "./keeper/videoUploadPacer";
import {
  guestVideoTransport,
  type VideoCompleteBody,
  VideoPartRefusedError,
  type VideoPresignBody,
  type VideoTransport,
} from "./upload/videoHttp";
import {
  createGuestVideoUploader,
  VideoUploadFaultError,
} from "./upload/videoSegmentUpload";

afterEach(() => {
  vi.unstubAllGlobals();
});

const MIB = 1024 * 1024;

function recordingClock() {
  let next = 1;
  const delays: number[] = [];
  const timers = new Map<number, () => void>();
  const clock: PacerClock = {
    nowMs: () => 0,
    setTimer: (fn, ms) => {
      delays.push(ms);
      timers.set(next, fn);
      return next++;
    },
    clearTimer: (handle) => {
      timers.delete(handle as number);
    },
  };
  const fire = () => {
    for (const [id, fn] of [...timers]) {
      timers.delete(id);
      fn();
    }
  };
  return { clock, delays, fire };
}

const descriptor = (segmentIndex: number): SealedSegmentDescriptor =>
  ({
    takeIndex: 0,
    segmentIndex,
    rung: "1080p30",
    segmentStartedSec: 0,
    segmentEndedSec: 2,
    durationSec: 2,
    durableLenBytes: 4,
    sha256: "a".repeat(64),
  }) as SealedSegmentDescriptor;

function runner(
  pacer: VideoUploadPacer,
  handler: VideoSegmentUploadHandler,
  record: SegmentOutcomeRecord | null = null,
) {
  const writer = createMemoryWriterSink();
  const activeTasks = new Set<UploadTaskHandle<void>>();
  const succeeded: string[] = [];
  const failed: unknown[] = [];
  const jobs: SegmentUploadJob[] = [];
  const add = async (segmentIndex: number) => {
    await writer.open(segmentIndex, "avc1");
    void writer.append(segmentIndex, new Uint8Array([1, 2, 3, 4]));
    await writer.flush(segmentIndex);
    const controller = new AbortController();
    const inFlightReads = new Set<Promise<unknown>>();
    const job = createSegmentUploadJob({
      source: createSegmentSource({
        segment: descriptor(segmentIndex),
        writer,
        inFlightReads,
        signal: controller.signal,
      }),
      inFlightReads,
      signal: controller.signal,
      handler,
      record,
    });
    jobs.push(job);
    scheduleSegmentUploadStep({
      job,
      pacer,
      isActive: () => true,
      activeTasks,
      onSuccess: (key) => succeeded.push(key),
      onFailure: (_job, err) => failed.push(err),
    });
    return job;
  };
  return { add, succeeded, failed, jobs };
}

const steps = (
  order: string[],
  plan: (name: string, n: number) => "more" | "done",
): VideoSegmentUploadHandler => {
  return ({ segment }) => {
    let n = 0;
    return {
      storedBytes: () => 0,
      step: async () => {
        const name = `${String(segment.segment + 1)}${"abc"[n]}`;
        order.push(name);
        const outcome = plan(name, n);
        n += 1;
        return outcome;
      },
    };
  };
};

describe("video segment upload runner", () => {
  it("finishes a segment's steps before the next segment starts", async () => {
    const pacer = createVideoUploadPacer({ initialPaused: true });
    const order: string[] = [];
    const h = runner(
      pacer,
      steps(order, (_name, n) => (n < 2 ? "more" : "done")),
    );
    await h.add(0);
    await h.add(1);
    pacer.setPaused(false);
    await waitFor(() => expect(h.succeeded).toEqual(["0:0", "0:1"]));
    expect(order).toEqual(["1a", "1b", "1c", "2a", "2b", "2c"]);
  });

  it("lets the next segment run while one is held", async () => {
    const time = recordingClock();
    const pacer = createVideoUploadPacer({ clock: time.clock });
    const h = runner(pacer, ({ segment }) => ({
      storedBytes: () => 0,
      step: async () => {
        if (segment.segment === 0) {
          throw new VideoUploadFaultError(
            { kind: "hold", scope: "segment", reason: "other" },
            300_000,
          );
        }
        return "done";
      },
    }));
    await h.add(0);
    await h.add(1);
    await waitFor(() => expect(h.succeeded).toEqual(["0:1"]));
    expect(time.delays).toEqual([300_000]);
    expect(h.failed).toEqual([]);
  });

  it("aborts a PUT when audio arrives and spends no attempt", async () => {
    const time = recordingClock();
    const pacer = createVideoUploadPacer({
      clock: time.clock,
      preemptActiveVideo: true,
    });
    let puts = 0;
    const aborted: boolean[] = [];
    let audio: () => void = () => undefined;
    const transport = bucket({
      putPart: async (_part, _bytes, _timeout, signal) => {
        puts += 1;
        if (puts > 1) throw new VideoPartRefusedError(403);
        await new Promise<void>((_resolve, reject) => {
          signal.addEventListener("abort", () => {
            aborted.push(true);
            reject(signal.reason);
          });
          audio();
        });
      },
    });
    audio = () =>
      void pacer.enqueue({ lane: "audio", run: async () => undefined });
    const h = runner(pacer, createGuestVideoUploader(transport).handler);
    await h.add(0);
    await waitFor(() => expect(time.delays).toEqual([1000]));
    expect(aborted).toEqual([true]);
    expect(puts).toBe(2);
  });

  it("backs off 1, 2 and 4 seconds on repeated first-part failures", async () => {
    const time = recordingClock();
    const pacer = createVideoUploadPacer({ clock: time.clock });
    const transport = bucket({
      putPart: async () => {
        throw new Error("Video part upload failed");
      },
    });
    const h = runner(pacer, createGuestVideoUploader(transport).handler);
    await h.add(0);
    for (const seen of [1, 2, 3]) {
      await waitFor(() => expect(time.delays).toHaveLength(seen));
      time.fire();
    }
    expect(time.delays.slice(0, 3)).toEqual([1000, 2000, 4000]);
  });

  it("counts a segment only after its sent record is written, without blocking the next", async () => {
    const pacer = createVideoUploadPacer();
    let written: () => void = () => undefined;
    const events: string[] = [];
    const h = runner(
      pacer,
      steps(events, () => "done"),
      {
        sent: () => {
          events.push("sent");
          return new Promise<void>((resolve) => {
            written = resolve;
          });
        },
        stopped: async () => undefined,
        unplaced: async () => undefined,
        sealed: async () => undefined,
        reopen: async () => null,
        reclaim: async () => "later",
      },
    );
    await h.add(0);
    await h.add(1);
    await waitFor(() => expect(events).toEqual(["1a", "sent", "2a", "sent"]));
    expect(h.succeeded).toEqual([]);
    written();
    await waitFor(() => expect(h.succeeded).toEqual(["0:1"]));
  });

  it("finishes without a record", async () => {
    const pacer = createVideoUploadPacer();
    const h = runner(
      pacer,
      steps([], () => "done"),
    );
    await h.add(0);
    await waitFor(() => expect(h.succeeded).toEqual(["0:0"]));
  });
});

function bucket(overrides: Partial<VideoTransport> = {}): VideoTransport {
  return {
    presign: async (body) => ({
      mode: "direct",
      state: "open",
      checksum: "md5",
      part_bytes: 16 * MIB,
      part_count: 1,
      uploaded: [],
      parts: body.parts.map((part) => ({
        n: part.n,
        url: "https://bucket.example/p",
        content_length: body.declared_bytes,
        headers: {},
      })),
    }),
    putPart: async () => undefined,
    complete: async () => ({ state: "uploaded" }),
    status: async () => ({ segments: [] }),
    ...overrides,
  };
}

const GIB = 1024 * MIB;
const DIR = "Sharecut Recordings/s1/0/p1";

const adapter: VideoPreflightBrowserAdapter = {
  isNativeApp: () => false,
  probeWorkerMediaStreamTrackProcessor: async () => false,
  hasVideoEncoder: () => true,
  supportsWebCodecsH264: async () => true,
  isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
  probeOpfsWritable: async () => true,
  estimateStorage: async () => ({ quota: 30 * GIB, usage: GIB }),
  persistStorage: async () => true,
};

function mount(extra: Partial<UseVideoKeeperCaptureOptions> = {}) {
  vi.stubGlobal("navigator", { locks: commandLocks() });
  const fs = createFakeSyncOpfs({ writable: true });
  const hook = renderHook(() =>
    useVideoKeeperCapture({
      enabled: true,
      sessionId: "s1",
      participantId: "p1",
      cameraGranted: true,
      adapter,
      opfsRoot: fs.root,
      keepSegmentRecords: true,
      ...extra,
    }),
  );
  const record = () => {
    const bytes = fs.bytes(`${DIR}/video-0.json`);
    return bytes
      ? parseVideoSegmentRecord(new TextDecoder().decode(bytes), 0)
      : null;
  };
  const recordOne = () =>
    act(async () => {
      await hook.result.current.startRecording();
      await hook.result.current.pushFragment({
        data: new Uint8Array([1, 2, 3]),
        durationSec: 2,
        ptsSec: 2,
      });
      await hook.result.current.stopRecording();
    });
  return { hook, fs, record, recordOne };
}

describe("useVideoKeeperCapture segment upload", () => {
  it("has the sent record on disk when the segment is counted", async () => {
    const onDisk: (string | undefined)[] = [];
    const view = mount({
      uploader: testUploader(() => ({
        step: async () => "done",
        storedBytes: () => 0,
      })),
    });
    await view.recordOne();
    await waitFor(() => {
      if (sendCounts(view.hook.result.current.send).uploaded === 1) {
        onDisk.push(view.record()?.state);
      }
      expect(onDisk).not.toEqual([]);
    });
    expect(onDisk[0]).toBe("sent");
  });

  it("records a stop once and Retry does not send it again", async () => {
    let calls = 0;
    const view = mount({
      uploader: testUploader(() => ({
        storedBytes: () => 0,
        step: async () => {
          calls += 1;
          throw new VideoUploadFaultError(
            { kind: "stop", code: "take_discarded" },
            null,
          );
        },
      })),
    });
    await view.recordOne();
    await waitFor(() =>
      expect(sendCounts(view.hook.result.current.send).failed).toBe(1),
    );
    expect(view.record()).toMatchObject({
      state: "stopped",
      code: "take_discarded",
    });
    await act(async () => {
      view.hook.result.current.retryFailedUploads();
    });
    expect(sendCounts(view.hook.result.current.send).failed).toBe(1);
    expect(view.hook.result.current.pacerSnapshot?.queued.video).toBe(0);
    expect(calls).toBe(1);
  });

  it("wakes a held segment on Retry and reports no error for the hold", async () => {
    let calls = 0;
    const time = recordingClock();
    const view = mount({
      pacerOptions: { clock: time.clock },
      uploader: testUploader(() => ({
        storedBytes: () => 0,
        step: async () => {
          calls += 1;
          if (calls > 1) return "done";
          throw new VideoUploadFaultError(
            { kind: "hold", scope: "segment", reason: "other" },
            300_000,
          );
        },
      })),
    });
    await view.recordOne();
    await waitFor(() => expect(time.delays).toContain(300_000));
    expect(view.hook.result.current.send?.entries).toMatchObject([
      { state: "held", reason: "other" },
    ]);
    await act(async () => {
      view.hook.result.current.retryFailedUploads();
    });
    await waitFor(() =>
      expect(sendCounts(view.hook.result.current.send).uploaded).toBe(1),
    );
  });

  it("leaves the record sealed when the guest leaves mid-upload", async () => {
    let signal: AbortSignal | undefined;
    const view = mount({
      uploader: testUploader(() => ({
        storedBytes: () => 0,
        step: (s) => {
          signal = s;
          return new Promise((_resolve, reject) => {
            s.addEventListener("abort", () => reject(s.reason));
          });
        },
      })),
    });
    await view.recordOne();
    await waitFor(() => expect(signal).toBeDefined());
    await waitFor(() => expect(view.record()?.state).toBe("sealed"));
    view.hook.unmount();
    expect(signal?.aborted).toBe(true);
    expect(view.record()?.state).toBe("sealed");
  });

  it("uses a new lease in the middle of a segment", async () => {
    let lease = "first";
    const seen: (string | null)[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      const sent = new Headers(init?.headers).get("X-Record-Lease");
      seen.push(sent);
      if ((url as string).startsWith("https://bucket")) {
        lease = "second";
        return new Response(null, { status: 200 });
      }
      if ((url as string).endsWith("complete")) {
        return Response.json({ state: "uploaded" }, { status: 202 });
      }
      const body = JSON.parse(init?.body as string);
      return Response.json(await bucket().presign(body, init!.signal!));
    });
    const transport = guestVideoTransport("t", () => ({
      participantId: "p1",
      lease,
    }));
    const view = mount({
      uploader: testUploader(createGuestVideoUploader(transport).handler),
    });
    await view.recordOne();
    await waitFor(() =>
      expect(sendCounts(view.hook.result.current.send).uploaded).toBe(1),
    );
    expect(seen).toEqual(["first", "first", null, "second"]);
    vi.restoreAllMocks();
  });

  it("uploads durable 16 MiB parts while open, keeps video-0.json open, and seals with storedBytes ahead at Stop", async () => {
    vi.stubGlobal("crypto", {});
    const PART = 16 * MIB;
    const stored = new Set<number>();
    const presigns: VideoPresignBody[] = [];
    const puts: { n: number; bytes: number }[] = [];
    const completes: VideoCompleteBody[] = [];
    const transport: VideoTransport = {
      presign: async (body) => {
        presigns.push(body);
        const count = Math.ceil(body.declared_bytes / PART);
        return {
          mode: "direct",
          state: "open",
          checksum: "md5",
          part_bytes: PART,
          part_count: count,
          uploaded: [...stored],
          parts: body.parts
            .filter((part) => !stored.has(part.n))
            .map((part) => ({
              n: part.n,
              url: `https://bucket.example/p${String(part.n)}`,
              content_length: Math.min(
                PART,
                body.declared_bytes - (part.n - 1) * PART,
              ),
              headers: {},
            })),
        };
      },
      putPart: async (part, bytes) => {
        puts.push({ n: part.n, bytes: bytes.byteLength });
        stored.add(part.n);
      },
      complete: async (body) => {
        completes.push(body);
        return { state: "uploaded" };
      },
      status: async () => ({ segments: [] }),
    };

    const view = mount({
      uploader: testUploader(createGuestVideoUploader(transport).handler),
      digestSha256: async () => "d".repeat(64),
    });
    const partChunk = new Uint8Array(PART).fill(5);
    const tailChunk = new Uint8Array(256).fill(6);

    await act(async () => {
      await view.hook.result.current.startRecording();
      await view.hook.result.current.pushFragment({
        data: partChunk,
        durationSec: 2,
        ptsSec: 2,
      });
    });

    // Mid-take: part 1 uploads while video-0.json stays "open" and complete is never called.
    await waitFor(() => expect(puts).toEqual([{ n: 1, bytes: PART }]));
    expect(completes).toEqual([]);
    expect(presigns[0]?.sha256).toBeUndefined();
    expect(view.record()?.state).toBe("open");
    expect(view.hook.result.current.send?.entries[0]).toMatchObject({
      state: "open",
      durableBytes: PART,
      storedBytes: PART,
    });

    // Push tail (< next 16 MiB) and Stop: only the 256-byte tail is uploaded and completed.
    await act(async () => {
      await view.hook.result.current.pushFragment({
        data: tailChunk,
        durationSec: 2,
        ptsSec: 4,
      });
      await view.hook.result.current.stopRecording();
    });

    await waitFor(() =>
      expect(sendCounts(view.hook.result.current.send).uploaded).toBe(1),
    );
    expect(puts).toEqual([
      { n: 1, bytes: PART },
      { n: 2, bytes: 256 },
    ]);
    expect(completes).toEqual([
      { take_index: 0, segment_index: 0, sha256: "d".repeat(64) },
    ]);
    expect(view.record()?.state).toBe("sent");
  });
});

describe("video upload not wired", () => {
  it("queues no video task, sends nothing and marks nothing sent without a handler", async () => {
    const fetch = vi.spyOn(globalThis, "fetch");
    const view = mount();
    await view.recordOne();
    await waitFor(() => expect(view.record()?.state).toBe("sealed"));
    const snapshot = view.hook.result.current.pacerSnapshot!;
    expect([
      snapshot.queued.video,
      snapshot.active.video,
      snapshot.completed.video,
      snapshot.failed.video,
    ]).toEqual([0, 0, 0, 0]);
    expect(fetch).not.toHaveBeenCalled();
    view.hook.unmount();
    expect(view.record()?.state).toBe("sealed");
    vi.restoreAllMocks();
  });

  const read = (path: string) => readFileSync(join(__dirname, path), "utf8");

  it.each([
    "upload/videoHttp.ts",
    "upload/videoSegmentUpload.ts",
    "keeper/videoSendQueue.ts",
    "keeper/videoSegmentResume.ts",
    "useVideoSendQueue.ts",
    "videoSendStatus.ts",
    "useGuestVideoUploader.ts",
  ])("%s neither calls fetch itself nor deletes video", (path) => {
    expect(read(path)).not.toMatch(
      /\bfetch\(|removeEntry|\.remove\(|truncate\(/,
    );
  });
});
