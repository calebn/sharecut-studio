import { describe, expect, it } from "vitest";
import {
  createLiveCallBudgetController,
  createVideoUploadPacer,
  deriveLiveCallMetrics,
  LIVE_CALL_AUDIO_BITRATE_BPS,
  NonRetryableUploadError,
  OFFLINE_UPLOAD_NOTICE,
  type PacerClock,
  planMultipartUploadParts,
  VIDEO_UPLOAD_PART_BYTES,
  VideoUploadCancelledError,
} from "./videoUploadPacer";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function flushMicrotasks(turns = 6): Promise<void> {
  for (let i = 0; i < turns; i += 1) {
    await Promise.resolve();
  }
}

function createFakeClock(startMs = 0) {
  let now = startMs;
  let nextHandle = 1;
  const timers = new Map<number, { atMs: number; fn: () => void }>();

  const clock: PacerClock = {
    nowMs: () => now,
    setTimer: (fn, delayMs) => {
      const id = nextHandle++;
      timers.set(id, { atMs: now + delayMs, fn });
      return id;
    },
    clearTimer: (handle) => {
      timers.delete(handle as number);
    },
  };

  return {
    clock,
    delaysScheduled: () => Array.from(timers.values()).map((t) => t.atMs - now),
    advanceBy: async (ms: number) => {
      now += ms;
      const due = Array.from(timers.entries())
        .filter(([, entry]) => entry.atMs <= now)
        .sort((a, b) => a[1].atMs - b[1].atMs);
      for (const [id, entry] of due) {
        timers.delete(id);
        entry.fn();
      }
      await flushMicrotasks();
    },
    pendingCount: () => timers.size,
  };
}

describe("planMultipartUploadParts", () => {
  it("plans fixed 16 MiB 1-based multipart slices for large video segments", () => {
    expect(VIDEO_UPLOAD_PART_BYTES).toBe(16 * 1024 * 1024);
    expect(planMultipartUploadParts(0)).toEqual([]);

    const total = 2 * VIDEO_UPLOAD_PART_BYTES + 1024;
    expect(planMultipartUploadParts(total)).toEqual([
      { partNumber: 1, offsetBytes: 0, byteLength: VIDEO_UPLOAD_PART_BYTES },
      {
        partNumber: 2,
        offsetBytes: VIDEO_UPLOAD_PART_BYTES,
        byteLength: VIDEO_UPLOAD_PART_BYTES,
      },
      {
        partNumber: 3,
        offsetBytes: 2 * VIDEO_UPLOAD_PART_BYTES,
        byteLength: 1024,
      },
    ]);
  });

  it("rejects invalid negative sizes or non-positive part sizes", () => {
    expect(() => planMultipartUploadParts(-1)).toThrow(RangeError);
    expect(() => planMultipartUploadParts(100, 0)).toThrow(RangeError);
  });
});

describe("videoUploadPacer", () => {
  it("enforces strict heartbeat > audio > video priority and FIFO within each lane", async () => {
    const pacer = createVideoUploadPacer({
      initialPaused: true,
      maxHeartbeatConcurrency: 1,
      maxAudioConcurrency: 1,
      maxVideoConcurrency: 1,
    });
    const order: string[] = [];

    const v1 = pacer.enqueue({
      lane: "video",
      id: "video-1",
      byteLength: VIDEO_UPLOAD_PART_BYTES,
      run: async () => {
        order.push("video-1");
        return "v1";
      },
    });
    const v2 = pacer.enqueue({
      lane: "video",
      id: "video-2",
      byteLength: VIDEO_UPLOAD_PART_BYTES,
      run: async () => {
        order.push("video-2");
        return "v2";
      },
    });
    const a1 = pacer.enqueue({
      lane: "audio",
      id: "audio-1",
      run: async () => {
        order.push("audio-1");
        return "a1";
      },
    });
    const a2 = pacer.enqueue({
      lane: "audio",
      id: "audio-2",
      run: async () => {
        order.push("audio-2");
        return "a2";
      },
    });
    const hb1 = pacer.enqueue({
      lane: "heartbeat",
      id: "hb-1",
      run: async () => {
        order.push("hb-1");
        return "hb1";
      },
    });

    expect(pacer.snapshot().videoPausedReason).toBe("paused");
    expect(pacer.snapshot().queuedVideoBytes).toBe(2 * VIDEO_UPLOAD_PART_BYTES);

    pacer.setPaused(false);
    await expect(
      Promise.all([
        v1.promise,
        v2.promise,
        a1.promise,
        a2.promise,
        hb1.promise,
      ]),
    ).resolves.toEqual(["v1", "v2", "a1", "a2", "hb1"]);
    await pacer.drain();

    expect(order).toEqual(["hb-1", "audio-1", "audio-2", "video-1", "video-2"]);
    expect(pacer.snapshot().audioProtected).toBe(true);
    expect(pacer.snapshot().completed).toEqual({
      heartbeat: 1,
      audio: 2,
      video: 2,
    });
  });

  it("pauses queued video uploads while audio is active and resumes automatically once audio drains", async () => {
    const pacer = createVideoUploadPacer({
      maxVideoConcurrency: 2,
      maxAudioConcurrency: 1,
    });
    const started: string[] = [];
    const audioGate = deferred<void>();
    const video1Gate = deferred<void>();

    const audioTask = pacer.enqueue({
      lane: "audio",
      id: "audio-segment-1",
      run: async () => {
        started.push("audio-segment-1");
        await audioGate.promise;
      },
    });
    const videoTask = pacer.enqueue({
      lane: "video",
      id: "video-part-1",
      byteLength: VIDEO_UPLOAD_PART_BYTES,
      run: async () => {
        started.push("video-part-1");
        await video1Gate.promise;
      },
    });

    await flushMicrotasks();
    // Video MUST NOT start while audio is still active.
    expect(started).toEqual(["audio-segment-1"]);
    expect(pacer.snapshot().videoPausedReason).toBe("high_priority_active");
    expect(pacer.snapshot().active.video).toBe(0);

    // Enqueue a heartbeat while audio runs; heartbeat runs immediately alongside audio.
    const hbGate = deferred<void>();
    const hbTask = pacer.enqueue({
      lane: "heartbeat",
      id: "hb-live",
      run: async () => {
        started.push("hb-live");
        await hbGate.promise;
      },
    });
    await flushMicrotasks();
    expect(started).toEqual(["audio-segment-1", "hb-live"]);
    expect(pacer.snapshot().active.video).toBe(0);

    // Audio finishes, heartbeat still active -> video STILL waits.
    audioGate.resolve();
    await audioTask.promise;
    await flushMicrotasks();
    expect(started).toEqual(["audio-segment-1", "hb-live"]);

    // Heartbeat drains -> video resumes automatically.
    hbGate.resolve();
    await hbTask.promise;
    await flushMicrotasks();
    expect(started).toEqual(["audio-segment-1", "hb-live", "video-part-1"]);

    video1Gate.resolve();
    await videoTask.promise;
    await pacer.drain();
  });

  it("bounds video concurrency and holds queued video parts behind active audio", async () => {
    const pacer = createVideoUploadPacer({ maxVideoConcurrency: 2 });
    const v1Gate = deferred<void>();
    const v2Gate = deferred<void>();
    const started: string[] = [];

    const v1 = pacer.enqueue({
      lane: "video",
      id: "v1",
      byteLength: VIDEO_UPLOAD_PART_BYTES,
      run: async () => {
        started.push("v1");
        await v1Gate.promise;
      },
    });
    const v2 = pacer.enqueue({
      lane: "video",
      id: "v2",
      byteLength: VIDEO_UPLOAD_PART_BYTES,
      run: async () => {
        started.push("v2");
        await v2Gate.promise;
      },
    });
    const v3 = pacer.enqueue({
      lane: "video",
      id: "v3",
      byteLength: VIDEO_UPLOAD_PART_BYTES,
      run: async () => {
        started.push("v3");
      },
    });

    await flushMicrotasks();
    expect(started).toEqual(["v1", "v2"]);
    expect(pacer.snapshot().active.video).toBe(2);
    expect(pacer.snapshot().queued.video).toBe(1);
    expect(pacer.snapshot().videoPausedReason).toBe("concurrency_full");

    // An audio upload arrives while v1 & v2 are in flight: audio starts immediately,
    // and finishing v1 MUST NOT start v3 until audio finishes.
    const audioGate = deferred<void>();
    const audio = pacer.enqueue({
      lane: "audio",
      id: "a1",
      run: async () => {
        started.push("a1");
        await audioGate.promise;
      },
    });
    await flushMicrotasks();
    expect(started).toEqual(["v1", "v2", "a1"]);

    v1Gate.resolve();
    await v1.promise;
    await flushMicrotasks();
    expect(started).toEqual(["v1", "v2", "a1"]);
    expect(pacer.snapshot().active.video).toBe(1);
    expect(pacer.snapshot().queued.video).toBe(1);

    audioGate.resolve();
    await audio.promise;
    await flushMicrotasks();
    expect(started).toEqual(["v1", "v2", "a1", "v3"]);

    v2Gate.resolve();
    await Promise.all([v2.promise, v3.promise]);
    await pacer.drain();
  });

  it("preempts active video parts when preemptActiveVideo is enabled without spending retries", async () => {
    const pacer = createVideoUploadPacer({
      maxVideoConcurrency: 1,
      preemptActiveVideo: true,
      defaultRetry: { maxAttempts: 1 },
    });
    const attempts: number[] = [];
    const events: string[] = [];
    const firstVideoStarted = deferred<void>();
    let invocations = 0;

    const video1 = pacer.enqueue({
      lane: "video",
      id: "v1-preemptible",
      run: async (signal, attempt) => {
        invocations += 1;
        attempts.push(attempt);
        events.push(`v1:start:${invocations}`);
        if (invocations === 1) {
          firstVideoStarted.resolve();
          await new Promise<void>((_, reject) => {
            if (signal.aborted) {
              reject(signal.reason);
              return;
            }
            signal.addEventListener("abort", () => reject(signal.reason), {
              once: true,
            });
          });
        }
        events.push("v1:done");
        return "v1-ok";
      },
    });
    const video2 = pacer.enqueue({
      lane: "video",
      id: "v2-later",
      run: async () => {
        events.push("v2:done");
        return "v2-ok";
      },
    });

    await firstVideoStarted.promise;
    const audio = pacer.enqueue({
      lane: "audio",
      id: "a-urgent",
      run: async () => {
        events.push("audio:done");
        return "a-ok";
      },
    });

    await expect(
      Promise.all([audio.promise, video1.promise, video2.promise]),
    ).resolves.toEqual(["a-ok", "v1-ok", "v2-ok"]);
    expect(attempts).toEqual([1, 1]);
    // v1 was re-queued in FIFO ahead of v2 after preemption.
    expect(events).toEqual([
      "v1:start:1",
      "audio:done",
      "v1:start:2",
      "v1:done",
      "v2:done",
    ]);
  });

  it("pauses offline with explicit guest notice and resumes in priority order", async () => {
    const pacer = createVideoUploadPacer({ initialOnline: false });
    const order: string[] = [];

    const v = pacer.enqueue({
      lane: "video",
      id: "v-offline",
      byteLength: 4096,
      run: async () => {
        order.push("video");
      },
    });
    const a = pacer.enqueue({
      lane: "audio",
      id: "a-offline",
      run: async () => {
        order.push("audio");
      },
    });

    await flushMicrotasks();
    expect(order).toEqual([]);
    expect(pacer.snapshot().videoPausedReason).toBe("offline");
    expect(pacer.snapshot().offlineNotice).toBe(OFFLINE_UPLOAD_NOTICE);

    pacer.setOnline(true);
    await Promise.all([v.promise, a.promise]);
    expect(order).toEqual(["audio", "video"]);
    expect(pacer.snapshot().offlineNotice).toBeNull();
  });

  it("retries transient failures with exponential backoff and keeps video blocked while audio retries", async () => {
    const fakeClock = createFakeClock(1000);
    const pacer = createVideoUploadPacer({
      clock: fakeClock.clock,
      defaultRetry: {
        maxAttempts: 3,
        baseBackoffMs: 100,
        maxBackoffMs: 500,
        backoffFactor: 2,
      },
    });

    let audioTries = 0;
    const events: string[] = [];

    const audio = pacer.enqueue({
      lane: "audio",
      id: "audio-flaky",
      run: async () => {
        audioTries += 1;
        events.push(`audio:${audioTries}`);
        if (audioTries < 3) {
          throw new Error("transient 503");
        }
        return "audio-ok";
      },
    });

    const video = pacer.enqueue({
      lane: "video",
      id: "video-after-audio",
      run: async () => {
        events.push("video");
        return "video-ok";
      },
    });

    await flushMicrotasks();
    expect(events).toEqual(["audio:1"]);
    expect(fakeClock.delaysScheduled()).toEqual([100]);
    expect(pacer.snapshot().waitingRetry.audio).toBe(1);
    expect(pacer.snapshot().videoPausedReason).toBe("high_priority_active");

    await fakeClock.advanceBy(100);
    expect(events).toEqual(["audio:1", "audio:2"]);
    expect(fakeClock.delaysScheduled()).toEqual([200]);

    await fakeClock.advanceBy(200);
    await expect(Promise.all([audio.promise, video.promise])).resolves.toEqual([
      "audio-ok",
      "video-ok",
    ]);
    expect(events).toEqual(["audio:1", "audio:2", "audio:3", "video"]);

    const nonRetryable = pacer.enqueue({
      lane: "video",
      run: async () => {
        throw new NonRetryableUploadError("403 forbidden");
      },
    });
    await expect(nonRetryable.promise).rejects.toThrow("403 forbidden");
    expect(fakeClock.pendingCount()).toBe(0);
  });

  it("supports cancel, external AbortSignal, cancelByTag, and cancelAll", async () => {
    const fakeClock = createFakeClock();
    const pacer = createVideoUploadPacer({
      clock: fakeClock.clock,
      maxVideoConcurrency: 1,
      maxAudioConcurrency: 1,
    });

    const gate = deferred<void>();
    const activeVideo = pacer.enqueue({
      lane: "video",
      id: "active-v",
      tag: "seg-0",
      run: async (signal) => {
        await new Promise<void>((_, reject) => {
          signal.addEventListener("abort", () => reject(signal.reason), {
            once: true,
          });
          gate.promise.catch(reject);
        });
      },
    });

    const queuedTagged = pacer.enqueue({
      lane: "video",
      id: "queued-v",
      tag: "seg-0",
      run: async () => "never",
    });

    const audioBlockerGate = deferred<void>();
    const audioBlocker = pacer.enqueue({
      lane: "audio",
      id: "audio-blocker",
      run: async () => {
        await audioBlockerGate.promise;
      },
    });

    const ac = new AbortController();
    const signalTask = pacer.enqueue({
      lane: "audio",
      id: "aborted-via-signal",
      signal: ac.signal,
      run: async () => "never",
    });

    const signalCheck = expect(signalTask.promise).rejects.toBeInstanceOf(
      VideoUploadCancelledError,
    );
    const queuedCheck = expect(queuedTagged.promise).rejects.toBeInstanceOf(
      VideoUploadCancelledError,
    );
    const activeCheck = expect(activeVideo.promise).rejects.toBeInstanceOf(
      VideoUploadCancelledError,
    );

    await flushMicrotasks();
    ac.abort("user closed room");
    expect(pacer.cancelByTag("seg-0", "rung dropped")).toBe(2);

    await signalCheck;
    await queuedCheck;
    await activeCheck;

    audioBlockerGate.resolve();
    await audioBlocker.promise;

    // Also verify cancelAll drains remaining queued & waiting-retry tasks cleanly.
    pacer.setPaused(true);
    const left1 = pacer.enqueue({
      lane: "heartbeat",
      id: "hb-left",
      run: async () => "hb",
    });
    const left1Check = expect(left1.promise).rejects.toBeInstanceOf(
      VideoUploadCancelledError,
    );
    expect(pacer.cancelAll("room teardown")).toBe(1);
    await left1Check;
    await pacer.drain();

    expect(pacer.snapshot().cancelled).toEqual({
      heartbeat: 1,
      audio: 1,
      video: 2,
    });
  });
});

describe("videoUploadPacer retry scheduling", () => {
  const boom = async () => {
    throw new Error("boom");
  };

  it("uses a delayMs number as is and falls back to the backoff on null", async () => {
    const fake = createFakeClock();
    const pacer = createVideoUploadPacer({ clock: fake.clock });
    const answers: (number | null)[] = [300_000, null];
    const task = pacer.enqueue({
      lane: "video",
      retry: {
        maxAttempts: 3,
        baseBackoffMs: 1000,
        maxBackoffMs: 2000,
        delayMs: () => answers.shift() ?? null,
      },
      run: boom,
    });
    const failed = expect(task.promise).rejects.toThrow("boom");
    await flushMicrotasks();
    expect(fake.delaysScheduled()).toEqual([300_000]);
    await fake.advanceBy(300_000);
    expect(fake.delaysScheduled()).toEqual([2000]);
    await fake.advanceBy(2000);
    await failed;
  });

  it("gives a task with a kept seq its old place without moving the counter", async () => {
    const pacer = createVideoUploadPacer({ initialPaused: true });
    const order: string[] = [];
    const enqueue = (id: string, seq?: number) =>
      pacer.enqueue({
        lane: "video",
        id,
        seq,
        run: async () => {
          order.push(id);
        },
      });
    const first = enqueue("first");
    const later = enqueue("later");
    const kept = enqueue("kept", first.seq);
    const next = enqueue("next");
    expect(kept.seq).toBe(first.seq);
    expect(next.seq).toBe(later.seq + 1);
    pacer.setPaused(false);
    await pacer.drain();
    expect(order).toEqual(["first", "kept", "later", "next"]);
  });

  it("wakes matching retries in seq order, drops their timers and waits while offline", async () => {
    const fake = createFakeClock();
    const pacer = createVideoUploadPacer({ clock: fake.clock });
    const runs: string[] = [];
    const enqueue = (id: string, tag: string) => {
      let failed = false;
      return pacer.enqueue({
        lane: "video",
        id,
        tag,
        retry: { maxAttempts: 2, delayMs: () => 1000 },
        run: async () => {
          runs.push(id);
          if (!failed) {
            failed = true;
            throw new Error("boom");
          }
        },
      });
    };
    pacer.setPaused(true);
    const a = enqueue("a", "video-segment");
    const b = enqueue("b", "video-segment");
    const other = enqueue("other", "else");
    pacer.setPaused(false);
    await flushMicrotasks(30);
    expect(runs).toEqual(["a", "b", "other"]);
    expect(fake.pendingCount()).toBe(3);

    pacer.setOnline(false);
    expect(pacer.wakeRetries("video-segment")).toBe(2);
    expect(fake.pendingCount()).toBe(1);
    expect(pacer.snapshot().queued.video).toBe(2);
    await flushMicrotasks();
    expect(runs).toHaveLength(3);

    pacer.setOnline(true);
    await Promise.all([a.promise, b.promise]);
    expect(runs).toEqual(["a", "b", "other", "a", "b"]);
    await fake.advanceBy(1000);
    await other.promise;
    expect(runs).toEqual(["a", "b", "other", "a", "b", "other"]);
  });

  it("retries without limit when maxAttempts is Infinity", async () => {
    const fake = createFakeClock();
    const pacer = createVideoUploadPacer({ clock: fake.clock });
    let attempts = 0;
    const task = pacer.enqueue({
      lane: "video",
      retry: { maxAttempts: Number.POSITIVE_INFINITY, delayMs: () => 1 },
      run: async () => {
        attempts += 1;
        if (attempts < 20) throw new Error("boom");
      },
    });
    for (let i = 0; i < 25; i += 1) await fake.advanceBy(1);
    await task.promise;
    expect(attempts).toBe(20);
  });
});

describe("live-call bandwidth pacing (D-video-open-segment-durable-upload)", () => {
  it("computes (measuredUplink - liveCallSend) * 0.8 and clamps at 0", () => {
    const ctrl = createLiveCallBudgetController();
    ctrl.observe(
      { measuredUplinkBps: 10_000_000, liveCallSendBitrateBps: 2_000_000 },
      0,
    );
    expect(ctrl.effectiveBudgetBps(0)).toBe(6_400_000);

    ctrl.observe(
      { measuredUplinkBps: 1_500_000, liveCallSendBitrateBps: 2_000_000 },
      1_000,
    );
    expect(ctrl.effectiveBudgetBps(1_000)).toBe(0);

    ctrl.observe(null, 2_000);
    expect(ctrl.effectiveBudgetBps(2_000)).toBeNull();
  });

  it("halves budget when RTT rises > 100 ms over baseline, and not at <= 100 ms", () => {
    const ctrl = createLiveCallBudgetController();
    const base = {
      measuredUplinkBps: 10_000_000,
      liveCallSendBitrateBps: 2_000_000,
    };
    ctrl.observe({ ...base, rttMs: 40, jitterMs: 5 }, 0);
    expect(ctrl.snapshot(0)).toMatchObject({
      baselineRttMs: 40,
      multiplier: 1,
      effectiveBudgetBps: 6_400_000,
    });

    // Exactly +100 ms over baseline does not halve.
    ctrl.observe({ ...base, rttMs: 140, jitterMs: 5 }, 1_000);
    expect(ctrl.snapshot(1_000).multiplier).toBe(1);

    // +101 ms over baseline halves to 0.5.
    ctrl.observe({ ...base, rttMs: 141, jitterMs: 5 }, 2_000);
    expect(ctrl.snapshot(2_000).multiplier).toBe(0.5);
    expect(ctrl.effectiveBudgetBps(2_000)).toBe(3_200_000);
  });

  it("halves budget only when jitter stays > 30 ms for 2 s, ignoring brief spikes", () => {
    const ctrl = createLiveCallBudgetController();
    const base = {
      measuredUplinkBps: 10_000_000,
      liveCallSendBitrateBps: 2_000_000,
      rttMs: 30,
    };
    ctrl.observe({ ...base, jitterMs: 10 }, 0);

    // Brief spike (< 2 s) must not halve.
    ctrl.observe({ ...base, jitterMs: 45 }, 1_000);
    ctrl.observe({ ...base, jitterMs: 45 }, 2_900);
    expect(ctrl.snapshot(2_900).multiplier).toBe(1);
    ctrl.observe({ ...base, jitterMs: 12 }, 2_950);
    expect(ctrl.snapshot(2_950).multiplier).toBe(1);

    // Sustained jitter > 30 ms for 2_000 ms halves.
    ctrl.observe({ ...base, jitterMs: 31 }, 4_000);
    ctrl.observe({ ...base, jitterMs: 35 }, 5_999);
    expect(ctrl.snapshot(5_999).multiplier).toBe(1);
    ctrl.observe({ ...base, jitterMs: 35 }, 6_000);
    expect(ctrl.snapshot(6_000).multiplier).toBe(0.5);

    // Another 2_000 ms of sustained jitter halves again.
    ctrl.observe({ ...base, jitterMs: 40 }, 8_000);
    expect(ctrl.snapshot(8_000).multiplier).toBe(0.25);
  });

  it("grows budget back by 10% every 5 s while healthy, capped at 1.0", () => {
    const ctrl = createLiveCallBudgetController();
    const base = {
      measuredUplinkBps: 10_000_000,
      liveCallSendBitrateBps: 2_000_000,
    };
    ctrl.observe({ ...base, rttMs: 30, jitterMs: 5 }, 0);
    ctrl.observe({ ...base, rttMs: 200, jitterMs: 5 }, 1_000);
    expect(ctrl.snapshot(1_000).multiplier).toBe(0.5);

    // Healthy again at t = 2_000.
    ctrl.observe({ ...base, rttMs: 35, jitterMs: 5 }, 2_000);
    expect(ctrl.snapshot(6_999).multiplier).toBe(0.5);
    expect(ctrl.snapshot(7_000).multiplier).toBeCloseTo(0.55, 6);
    expect(ctrl.snapshot(12_000).multiplier).toBeCloseTo(0.605, 6);
    // After enough 5 s intervals, caps cleanly at 1.0.
    expect(ctrl.snapshot(62_000).multiplier).toBe(1);
  });

  it("paces video dispatch intervals and pauses at zero budget without delaying audio or heartbeats", async () => {
    const fake = createFakeClock(0);
    const pacer = createVideoUploadPacer({ clock: fake.clock });
    const started: string[] = [];

    // 10 Mbps uplink - 2 Mbps live call = 8 Mbps * 0.8 = 6.4 Mbps (800_000 B/s).
    pacer.setLiveCallMetrics({
      measuredUplinkBps: 10_000_000,
      liveCallSendBitrateBps: 2_000_000,
      rttMs: 30,
      jitterMs: 5,
    });

    // Two 800_000-byte video parts: second part must wait 1_000 ms for bit budget to refill.
    const v1 = pacer.enqueue({
      lane: "video",
      id: "v1",
      byteLength: 800_000,
      run: async () => {
        started.push("v1");
      },
    });
    const v2 = pacer.enqueue({
      lane: "video",
      id: "v2",
      byteLength: 800_000,
      run: async () => {
        started.push("v2");
      },
    });

    await v1.promise;
    await flushMicrotasks();
    expect(started).toEqual(["v1"]);
    expect(pacer.snapshot().videoPausedReason).toBe("bandwidth_budget");

    // Audio and heartbeat still dispatch immediately while video waits on budget.
    const hb = pacer.enqueue({
      lane: "heartbeat",
      id: "hb",
      run: async () => {
        started.push("hb");
      },
    });
    const audio = pacer.enqueue({
      lane: "audio",
      id: "a1",
      run: async () => {
        started.push("a1");
      },
    });
    await Promise.all([hb.promise, audio.promise]);
    expect(started).toEqual(["v1", "hb", "a1"]);

    await fake.advanceBy(999);
    expect(started).toEqual(["v1", "hb", "a1"]);
    await fake.advanceBy(1);
    await v2.promise;
    expect(started).toEqual(["v1", "hb", "a1", "v2"]);

    // Drop budget to 0: video pauses immediately until budget recovers or live call stops.
    pacer.setLiveCallMetrics({
      measuredUplinkBps: 1_000_000,
      liveCallSendBitrateBps: 2_000_000,
      rttMs: 30,
      jitterMs: 5,
    });
    const v3 = pacer.enqueue({
      lane: "video",
      id: "v3",
      byteLength: 800_000,
      run: async () => {
        started.push("v3");
      },
    });
    await flushMicrotasks();
    expect(started).toEqual(["v1", "hb", "a1", "v2"]);
    expect(pacer.snapshot().videoPausedReason).toBe("bandwidth_budget");
    expect(pacer.snapshot().videoBudgetBps).toBe(0);

    // Clearing live call metrics resumes immediately.
    pacer.setLiveCallMetrics(null);
    await v3.promise;
    expect(started).toEqual(["v1", "hb", "a1", "v2", "v3"]);
  });

  it("derives live-call metrics from ICE diagnostics and mesh vs SFU fanout", () => {
    const diagnostics = {
      viaRelay: false,
      restartCount: 0,
      peers: {
        p1: {
          peerId: "p1",
          localType: "host" as const,
          remoteType: "srflx" as const,
          viaRelay: false,
          rttMs: 25,
          jitterMs: 8,
          packetsLost: 0,
          availableOutgoingBitrateBps: 8_000_000,
          observedAtMs: 1_000,
        },
        p2: {
          peerId: "p2",
          localType: "host" as const,
          remoteType: "srflx" as const,
          viaRelay: false,
          rttMs: 65,
          jitterMs: 18,
          packetsLost: 1,
          availableOutgoingBitrateBps: 5_000_000,
          observedAtMs: 2_000,
        },
      },
    };
    expect(
      deriveLiveCallMetrics({
        iceDiagnostics: diagnostics,
        liveMedia: "mesh",
        remotePeerCount: 2,
        sendingAudio: true,
        videoSendBitrateBps: 500_000,
      }),
    ).toEqual({
      measuredUplinkBps: 5_000_000,
      liveCallSendBitrateBps: (LIVE_CALL_AUDIO_BITRATE_BPS + 500_000) * 2,
      rttMs: 65,
      jitterMs: 18,
      observedAtMs: 2_000,
    });
    expect(
      deriveLiveCallMetrics({
        iceDiagnostics: diagnostics,
        liveMedia: "sfu",
        remotePeerCount: 2,
        sendingAudio: true,
        videoSendBitrateBps: 500_000,
      }),
    ).toMatchObject({
      liveCallSendBitrateBps: LIVE_CALL_AUDIO_BITRATE_BPS + 500_000,
    });
    expect(
      deriveLiveCallMetrics({
        iceDiagnostics: null,
        liveMedia: "mesh",
        remotePeerCount: 0,
        sendingAudio: true,
        videoSendBitrateBps: 0,
      }),
    ).toBeNull();
  });
});
