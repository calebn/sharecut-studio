import { describe, expect, it, vi } from "vitest";
import type {
  DataChannelLike,
  PeerConnectionLike,
  StatsRecordLike,
} from "./directChannelGuard";
import { AUDIO_STORAGE_RESERVE_BYTES } from "./videoCapabilities";
import { validateSyncLedger } from "./videoKeeperJournal";
import {
  createVideoKeeperRuntime,
  type KeeperNotice,
  type SealedSegmentDescriptor,
  TURN_DECISION_ID,
  type VideoKeeperProbe,
  type VideoKeeperRuntimeDeps,
  type VideoWriterSink,
} from "./videoKeeperRuntime";
import { createMemoryWriterSink } from "./videoKeeperWriterHelpers";
import {
  createCrashableVideoStorage,
  createVideoOpfsWriter,
} from "./videoOpfsWriter";
import { createVideoUploadPacer, type PacerClock } from "./videoUploadPacer";

type Deferred = {
  promise: Promise<void>;
  resolve: () => void;
  reject: (reason: unknown) => void;
};

function deferred(): Deferred {
  let resolve!: () => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<void>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function settle(turns = 10): Promise<void> {
  for (let i = 0; i < turns; i += 1) await Promise.resolve();
}

const GIB = 1024 * 1024 * 1024;

const K2_PROBE: VideoKeeperProbe = {
  cameraGranted: true,
  workerHasMediaStreamTrackProcessor: true,
  hasVideoEncoder: true,
  hasWebCodecsMp4Muxer: true,
  mediaRecorderMp4MimeType: null,
  opfsWritable: true,
  storageEstimate: { quotaBytes: 100 * GIB, usageBytes: 0 },
};

const K3_PROBE: VideoKeeperProbe = {
  ...K2_PROBE,
  workerHasMediaStreamTrackProcessor: false,
  hasVideoEncoder: false,
  isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
};

const K4_PROBE: VideoKeeperProbe = { ...K2_PROBE, cameraGranted: false };

const RUNG_4K = {
  deviceFormFactor: "desktop",
  cameraMaxWidth: 3840,
  cameraMaxHeight: 2160,
  cameraMaxFps: 30,
  measured4kProbe: { fps: 30, maxQueueDepth: 2, durationSec: 12 },
  pacedUplinkBps: 100_000_000,
} as const;

const RUNG_1080 = {
  deviceFormFactor: "desktop",
  cameraMaxWidth: 1920,
  cameraMaxHeight: 1080,
  cameraMaxFps: 30,
} as const;

function concat(parts: readonly Uint8Array[]): Uint8Array {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const part of parts) {
    out.set(part, at);
    at += part.length;
  }
  return out;
}

function createFakeWriter() {
  const appended = new Map<number, Uint8Array[]>();
  const disk = new Map<number, Uint8Array>();
  const state = {
    gate: null as Deferred | null,
    failOpen: false,
    opens: [] as [number, string][],
    reads: [] as [number, number, number][],
    flushes: 0,
  };
  const writer: VideoWriterSink = {
    open: async (segmentIndex, codec) => {
      if (state.failOpen) throw new Error("open failed");
      state.opens.push([segmentIndex, codec]);
    },
    append: (segmentIndex, data) => {
      appended.set(segmentIndex, [...(appended.get(segmentIndex) ?? []), data]);
    },
    flush: async (segmentIndex) => {
      state.flushes += 1;
      const gate = state.gate;
      if (gate) {
        state.gate = null;
        await gate.promise;
      }
      disk.set(segmentIndex, concat(appended.get(segmentIndex) ?? []));
    },
    read: async (segmentIndex, startBytes, endBytes) => {
      state.reads.push([segmentIndex, startBytes, endBytes]);
      const bytes = disk.get(segmentIndex) ?? new Uint8Array(0);
      if (endBytes > bytes.length) throw new Error("read past flushed bytes");
      return bytes.slice(startBytes, endBytes);
    },
  };
  return { writer, state, disk, appended };
}

function createFakeClock(startMs = 1_000) {
  let now = startMs;
  const clock: PacerClock = {
    nowMs: () => now,
    setTimer: () => 1,
    clearTimer: () => undefined,
  };
  return {
    clock,
    nowMs: () => now,
    advance: (ms: number) => {
      now += ms;
    },
  };
}

function digestFor(segmentIndex: number): string {
  return (segmentIndex + 1).toString(16).padStart(64, "0");
}

function statsFor(local: string, remote: string): Map<string, StatsRecordLike> {
  return new Map<string, StatsRecordLike>([
    [
      "T01",
      {
        id: "T01",
        type: "transport",
        selectedCandidatePairId: "CP01",
        dtlsState: "connected",
        iceState: "connected",
      },
    ],
    [
      "CP01",
      {
        id: "CP01",
        type: "candidate-pair",
        state: "succeeded",
        nominated: true,
        localCandidateId: "L01",
        remoteCandidateId: "R01",
      },
    ],
    ["L01", { id: "L01", type: "local-candidate", candidateType: local }],
    ["R01", { id: "R01", type: "remote-candidate", candidateType: remote }],
  ]);
}

function createFakePeer(local: string, remote: string) {
  const getStats = vi.fn(async () => statsFor(local, remote));
  const peer: PeerConnectionLike = { getStats, connectionState: "connected" };
  const sent: Uint8Array[] = [];
  const channel: DataChannelLike = {
    readyState: "open",
    bufferedAmount: 0,
    bufferedAmountLowThreshold: 0,
    send: (data) => {
      sent.push(new Uint8Array(data));
    },
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  };
  return { peer, channel, sent, getStats };
}

type Harness = ReturnType<typeof createHarness>;

function createHarness(
  options: {
    probe?: VideoKeeperProbe;
    rungInput?: VideoKeeperRuntimeDeps["rungInput"];
    overrides?: Partial<VideoKeeperRuntimeDeps>;
    wakeLockFails?: boolean;
  } = {},
) {
  const fake = createFakeWriter();
  const time = createFakeClock();
  const wake = { requested: 0, released: 0, throwOnRelease: false };
  const persist = vi.fn(async () => true);
  const notices: KeeperNotice[] = [];
  const sealed: SealedSegmentDescriptor[] = [];
  const pacer = createVideoUploadPacer({ clock: time.clock });
  const digest = vi.fn(async (segmentIndex: number) => digestFor(segmentIndex));
  const deps: VideoKeeperRuntimeDeps = {
    cameraId: "cam-1",
    takeIndex: 0,
    bucketConfigured: true,
    rungInput: options.rungInput ?? RUNG_4K,
    probeCapabilities: async () => options.probe ?? K2_PROBE,
    nowMs: time.nowMs,
    writer: fake.writer,
    digestSha256: digest,
    requestWakeLock: async () => {
      wake.requested += 1;
      if (options.wakeLockFails) throw new Error("denied");
      return {
        release: () => {
          wake.released += 1;
          if (wake.throwOnRelease) throw new Error("release failed");
        },
      };
    },
    requestStoragePersist: persist,
    pacer,
    onNotice: (notice) => notices.push(notice),
    onSegmentSealed: (segment) => sealed.push(segment),
    ...options.overrides,
  };
  const runtime = createVideoKeeperRuntime(deps);
  let counter = 0;
  let ptsSec = 0;
  const push = (fragment: { bytes?: number; durationSec?: number } = {}) => {
    const durationSec = fragment.durationSec ?? 2;
    counter += 1;
    ptsSec += durationSec;
    const data = new Uint8Array(fragment.bytes ?? 100).fill(counter % 250);
    return runtime.pushFragment({ data, durationSec, ptsSec });
  };
  return {
    runtime,
    fake,
    time,
    wake,
    persist,
    notices,
    sealed,
    pacer,
    digest,
    push,
    deps,
  };
}

async function pushMany(h: Harness, count: number): Promise<void> {
  for (let i = 0; i < count; i += 1) await h.push();
}

describe("segment header", () => {
  const header = new Uint8Array([9, 9, 9, 9]);

  it("starts every sealed segment with the recording header", async () => {
    const h = createHarness({ probe: K3_PROBE, rungInput: RUNG_1080 });
    await h.runtime.start();
    let ptsSec = 0;
    const push = (durationSec: number) => {
      ptsSec += durationSec;
      return h.runtime.pushFragment({
        data: new Uint8Array(8).fill(1),
        initData: header,
        durationSec,
        ptsSec,
      });
    };
    await push(150);
    await push(150);
    await push(2);
    await h.runtime.reportSignals({
      freeBytes: null,
      computePressure: "critical",
    });
    await push(2);
    await h.runtime.stop();

    expect(h.sealed.map((s) => s.durableLenBytes)).toEqual([20, 12, 12]);
    for (const segment of h.sealed) {
      expect(h.fake.disk.get(segment.segmentIndex)?.slice(0, 4)).toEqual(
        header,
      );
    }
  });
});

describe("segments already on disk", () => {
  it("keeps the recorded segment when a reloaded page starts the take again", async () => {
    const storage = createCrashableVideoStorage();
    const record = async (byte: number) => {
      const writer = createVideoOpfsWriter(storage);
      const h = createHarness({
        probe: K3_PROBE,
        rungInput: RUNG_1080,
        overrides: { writer },
      });
      await h.runtime.start();
      await h.runtime.pushFragment({
        data: new Uint8Array(4).fill(byte),
        durationSec: 2,
        ptsSec: 2,
      });
      await h.runtime.stop();
      await writer.closeAll();
      return h.sealed.map((s) => s.segmentIndex);
    };

    await expect(record(1)).resolves.toEqual([0]);
    await expect(record(2)).resolves.toEqual([1]);
    expect(storage.inspectRawFile(0)).toEqual(new Uint8Array(4).fill(1));
    expect(storage.inspectRawFile(1)).toEqual(new Uint8Array(4).fill(2));
  });
});

describe("K2 lifecycle", () => {
  it("records fMP4 fragments, seals on stop and releases the wake lock", async () => {
    const h = createHarness();
    const started = await h.runtime.start();
    expect(started).toMatchObject({
      phase: "recording",
      tier: "K2",
      rung: "4k30",
      reducedRecoveryBadge: false,
      videoStopped: false,
      wakeLockHeld: true,
      storagePersisted: true,
      durableLenBytes: 0,
      pendingBytes: 0,
      segmentIndex: 0,
      pausedReason: null,
    });
    expect(h.wake.requested).toBe(1);
    expect(h.persist).toHaveBeenCalledTimes(1);
    expect(h.fake.state.opens).toEqual([[0, "avc1.640033"]]);

    await pushMany(h, 3);
    expect(h.runtime.status()).toMatchObject({
      durableLenBytes: 300,
      pendingBytes: 0,
    });

    const stopped = await h.runtime.stop();
    expect(stopped).toMatchObject({
      phase: "stopped",
      wakeLockHeld: false,
    });
    expect(h.sealed).toHaveLength(1);
    expect(h.sealed[0]).toMatchObject({
      segmentIndex: 0,
      tier: "K2",
      rung: "4k30",
      codec: "avc1.640033",
      durableLenBytes: 300,
      durationSec: 6,
      sha256: digestFor(0),
      rotationReason: "stop",
    });
    expect(h.digest).toHaveBeenCalledWith(0, 300);
    expect(h.wake.released).toBe(1);

    await h.runtime.stop();
    expect(h.wake.released).toBe(1);
    expect(h.sealed).toHaveLength(1);
  });

  it("refuses to start twice or to run native K1", async () => {
    const h = createHarness();
    await h.runtime.start();
    await expect(h.runtime.start()).rejects.toThrow("already started");
    const native = createHarness({
      probe: { ...K2_PROBE, isNativeApp: true },
    });
    await expect(native.runtime.start()).rejects.toThrow(RangeError);
    expect(native.wake.requested).toBe(0);
  });

  it("emits a sync ledger sample about every five seconds", async () => {
    const h = createHarness();
    await h.runtime.start();
    await pushMany(h, 8);
    const ledger = h.runtime.ledger();
    expect(ledger.map((s) => s.mediaPtsSec)).toEqual([2, 8, 14]);
    expect(ledger.every((s) => s.segmentIndex === 0)).toBe(true);
    expect(validateSyncLedger(ledger, 6).valid).toBe(true);
  });
});

describe("K3 lifecycle", () => {
  it("records with MediaRecorder MP4 and shows the reduced recovery badge", async () => {
    const h = createHarness({ probe: K3_PROBE, rungInput: RUNG_1080 });
    const started = await h.runtime.start();
    expect(started).toMatchObject({
      tier: "K3",
      rung: "1080p30",
      reducedRecoveryBadge: true,
      wakeLockHeld: true,
    });
    expect(h.notices.map((n) => n.code)).toEqual(["reduced_recovery"]);
    await pushMany(h, 2);
    await h.runtime.stop();
    expect(h.sealed[0]).toMatchObject({
      tier: "K3",
      rung: "1080p30",
      durableLenBytes: 200,
    });
    expect(h.wake.released).toBe(1);
  });

  it("steps down 1080p30 to 720p30 and keeps the badge", async () => {
    const h = createHarness({ probe: K3_PROBE, rungInput: RUNG_1080 });
    await h.runtime.start();
    await pushMany(h, 1);
    const status = await h.runtime.reportSignals({
      freeBytes: 50 * GIB,
      computePressure: "critical",
    });
    expect(status).toMatchObject({
      rung: "720p30",
      reducedRecoveryBadge: true,
    });
  });
});

describe("K4 audio-only fallback", () => {
  it("records no video segments and takes no wake lock", async () => {
    const h = createHarness({ probe: K4_PROBE });
    const started = await h.runtime.start();
    expect(started).toMatchObject({
      tier: "K4",
      rung: "audio-only",
      videoStopped: true,
      wakeLockHeld: false,
    });
    expect(h.wake.requested).toBe(0);
    expect(h.persist).not.toHaveBeenCalled();
    expect(h.fake.state.opens).toEqual([]);
    expect(h.notices[0]?.code).toBe("audio_only_fallback");
    await expect(h.push()).resolves.toEqual({ accepted: false });
    await h.runtime.stop();
    expect(h.sealed).toEqual([]);
  });
});

describe("durable length", () => {
  it("commits durable_len only after the writer flush resolves", async () => {
    const h = createHarness();
    await h.runtime.start();
    const gate = deferred();
    h.fake.state.gate = gate;
    const push = h.push();
    await settle();
    expect(h.fake.state.flushes).toBe(1);
    expect(h.runtime.status()).toMatchObject({
      durableLenBytes: 0,
      pendingBytes: 100,
    });
    gate.resolve();
    await push;
    expect(h.runtime.status()).toMatchObject({
      durableLenBytes: 100,
      pendingBytes: 0,
    });
  });

  it("leaves durable_len unchanged when the flush rejects, then retries", async () => {
    const h = createHarness();
    await h.runtime.start();
    const gate = deferred();
    h.fake.state.gate = gate;
    const push = h.push();
    gate.reject(new Error("disk full"));
    await expect(push).rejects.toThrow("disk full");
    expect(h.runtime.status()).toMatchObject({
      durableLenBytes: 0,
      pendingBytes: 100,
    });
    await h.runtime.flush();
    expect(h.runtime.status()).toMatchObject({
      durableLenBytes: 100,
      pendingBytes: 0,
    });
  });

  it("queues a second fragment behind a pending flush", async () => {
    const h = createHarness();
    await h.runtime.start();
    const gate = deferred();
    h.fake.state.gate = gate;
    const first = h.push();
    const second = h.push();
    await settle();
    expect(h.fake.appended.get(0)).toHaveLength(1);
    gate.resolve();
    await Promise.all([first, second]);
    expect(h.runtime.status().durableLenBytes).toBe(200);
  });

  it("clamps upload reads to the durable range and never exposes pending bytes", async () => {
    const h = createHarness();
    await h.runtime.start();
    await h.push({ durationSec: 1 });
    await h.push({ durationSec: 1 });
    await h.push({ durationSec: 1 });
    expect(h.runtime.status()).toMatchObject({
      durableLenBytes: 200,
      pendingBytes: 100,
    });

    const clamped = await h.runtime.readDurableChunk(150, 1000);
    expect(clamped.plan).toMatchObject({
      startBytes: 150,
      endBytes: 200,
      byteLength: 50,
      excludedPendingBytes: 100,
      hasMoreDurable: false,
    });
    expect(clamped.bytes).toHaveLength(50);

    const part = await h.runtime.readDurableChunk(0, 80);
    expect(part.bytes).toHaveLength(80);
    expect(part.plan.hasMoreDurable).toBe(true);

    const beyond = await h.runtime.readDurableChunk(500, 64);
    expect(beyond.bytes).toHaveLength(0);
    for (const [, start, end] of h.fake.state.reads) {
      expect(start).toBeGreaterThanOrEqual(0);
      expect(end).toBeLessThanOrEqual(200);
    }
  });
});

describe("segment rotation and pressure ladder", () => {
  it("rotates every 300 seconds with a monotonic ledger", async () => {
    const h = createHarness();
    await h.runtime.start();
    await pushMany(h, 150);
    expect(h.sealed).toHaveLength(1);
    expect(h.sealed[0]).toMatchObject({
      segmentIndex: 0,
      rotationReason: "duration_cap",
      durationSec: 300,
      durableLenBytes: 15_000,
    });
    expect(h.runtime.status()).toMatchObject({
      segmentIndex: 1,
      durableLenBytes: 0,
    });
    expect(h.fake.state.opens.map(([index]) => index)).toEqual([0, 1]);

    await pushMany(h, 10);
    const ledger = h.runtime.ledger();
    expect(ledger.some((s) => s.segmentIndex === 1)).toBe(true);
    expect(validateSyncLedger(ledger, 6).valid).toBe(true);
    const spaced = ledger.every(
      (s, i) =>
        i === 0 || s.mediaPtsSec - (ledger[i - 1]?.mediaPtsSec ?? 0) >= 5,
    );
    expect(spaced).toBe(true);
  });

  it("rotates at a shorter length when one is given", async () => {
    const h = createHarness({ overrides: { rotateSec: 6 } });
    await h.runtime.start();
    await pushMany(h, 2);
    expect(h.sealed).toHaveLength(0);
    await h.push();
    expect(h.sealed).toEqual([
      expect.objectContaining({
        rotationReason: "duration_cap",
        durationSec: 6,
      }),
    ]);
  });

  it("steps down monotonically, flushing pending bytes into each sealed segment", async () => {
    const h = createHarness();
    await h.runtime.start();
    await h.push({ durationSec: 1 });
    expect(h.runtime.status().pendingBytes).toBe(100);

    const first = await h.runtime.reportSignals({
      freeBytes: 50 * GIB,
      computePressure: "critical",
    });
    expect(first.rung).toBe("1080p60");
    expect(h.sealed[0]).toMatchObject({
      rung: "4k30",
      rotationReason: "rung_change",
      durableLenBytes: 100,
    });
    expect(first.durableLenBytes).toBe(0);

    await h.push();
    const second = await h.runtime.reportSignals({
      freeBytes: 50 * GIB,
      computePressure: "critical",
    });
    expect(second.rung).toBe("1080p30");
    expect(h.sealed[1]).toMatchObject({ rung: "1080p60" });
    expect(h.fake.state.opens.map(([, codec]) => codec)).toEqual([
      "avc1.640033",
      "avc1.64002a",
      "avc1.640028",
    ]);

    const calm = await h.runtime.reportSignals({
      freeBytes: 50 * GIB,
      computePressure: "nominal",
      encodeQueueDepth: 0,
      droppedFrameRatio: 0,
      batteryLevel: 1,
      batteryCharging: true,
    });
    expect(calm.rung).toBe("1080p30");
    expect(h.sealed).toHaveLength(2);
    expect(first.notices.some((n) => n.code === "rung_step_down")).toBe(true);
  });

  it("stops video at the audio reserve while audio keeps running", async () => {
    const h = createHarness();
    await h.runtime.start();
    await h.push();
    await h.runtime.reportSignals({
      freeBytes: 50 * GIB,
      computePressure: "critical",
    });
    await h.push();

    const stopped = await h.runtime.reportSignals({
      freeBytes: AUDIO_STORAGE_RESERVE_BYTES,
    });
    expect(stopped).toMatchObject({
      rung: "audio-only",
      videoStopped: true,
      phase: "recording",
    });
    expect(stopped.notices.at(-1)?.code).toBe("video_stopped");
    expect(stopped.notices.at(-1)?.message).toContain("700 MB");
    expect(h.sealed.map((s) => s.rotationReason)).toEqual([
      "rung_change",
      "rung_change",
    ]);

    const opensBefore = h.fake.state.opens.length;
    await expect(h.push()).resolves.toEqual({ accepted: false });
    const later = await h.runtime.reportSignals({ freeBytes: 50 * GIB });
    expect(later.rung).toBe("audio-only");
    expect(h.fake.state.opens).toHaveLength(opensBefore);

    await h.runtime.stop();
    expect(h.sealed).toHaveLength(2);
    expect(h.wake.released).toBe(1);
  });

  it("stops video even when sealing the last segment fails", async () => {
    const h = createHarness();
    await h.runtime.start();
    await h.push();
    h.digest.mockRejectedValueOnce(new Error("digest failed"));
    await expect(
      h.runtime.reportSignals({ freeBytes: AUDIO_STORAGE_RESERVE_BYTES }),
    ).rejects.toThrow("digest failed");
    expect(h.runtime.status()).toMatchObject({
      videoStopped: true,
      rung: "audio-only",
    });
    await expect(h.push()).resolves.toEqual({ accepted: false });
  });
});

describe("wake lock and storage persist", () => {
  it("drops the keep-awake notice once the take has stopped", async () => {
    const h = createHarness({ wakeLockFails: true });
    const recording = await h.runtime.start();
    expect(recording.notices.map((n) => n.code)).toContain(
      "wake_lock_unavailable",
    );
    const stopped = await h.runtime.stop();
    expect(stopped.notices.map((n) => n.code)).not.toContain(
      "wake_lock_unavailable",
    );
  });

  it("releases the wake lock when stop fails and again when it is retried", async () => {
    const h = createHarness();
    await h.runtime.start();
    await pushMany(h, 2);
    h.digest.mockRejectedValueOnce(new Error("digest failed"));
    await expect(h.runtime.stop()).rejects.toThrow("digest failed");
    expect(h.wake.released).toBe(1);
    expect(h.runtime.status()).toMatchObject({
      phase: "recording",
      wakeLockHeld: false,
    });
    const stopped = await h.runtime.stop();
    expect(stopped.phase).toBe("stopped");
    expect(h.sealed).toHaveLength(1);
    expect(h.wake.released).toBe(1);
  });

  it("releases the wake lock when the first segment cannot be opened", async () => {
    const h = createHarness();
    h.fake.state.failOpen = true;
    await expect(h.runtime.start()).rejects.toThrow("open failed");
    expect(h.wake.requested).toBe(1);
    expect(h.wake.released).toBe(1);
    expect(h.runtime.status()).toMatchObject({
      phase: "idle",
      wakeLockHeld: false,
    });
  });

  it("does not let a failing release hide the stop result", async () => {
    const h = createHarness();
    await h.runtime.start();
    h.wake.throwOnRelease = true;
    await expect(h.runtime.stop()).resolves.toMatchObject({
      phase: "stopped",
      wakeLockHeld: false,
    });
  });

  it("keeps recording and tells the guest when no wake lock is available", async () => {
    const h = createHarness({ wakeLockFails: true });
    const started = await h.runtime.start();
    expect(started).toMatchObject({ phase: "recording", wakeLockHeld: false });
    expect(h.notices.map((n) => n.code)).toEqual(["wake_lock_unavailable"]);
    await h.runtime.stop();
    expect(h.wake.released).toBe(0);
  });

  it("records that storage was not made persistent when the request fails", async () => {
    const h = createHarness();
    h.persist.mockRejectedValueOnce(new Error("blocked"));
    const started = await h.runtime.start();
    expect(started.storagePersisted).toBe(false);
  });
});

describe("audio-first upload scheduling", () => {
  it("holds video uploads while an audio upload is active", async () => {
    const h = createHarness();
    await h.runtime.start();
    await pushMany(h, 2);
    await h.runtime.stop();

    const audio = deferred();
    const audioTask = h.pacer.enqueue({
      lane: "audio",
      run: () => audio.promise,
    });
    const videoRun = vi.fn(async () => "uploaded");
    const videoTask = h.runtime.enqueueSealedSegmentUpload(0, videoRun);
    await settle();
    expect(videoRun).not.toHaveBeenCalled();
    expect(h.runtime.status().pausedReason).toBe("high_priority_active");

    audio.resolve();
    await audioTask.promise;
    await expect(videoTask.promise).resolves.toBe("uploaded");
    expect(videoRun).toHaveBeenCalledTimes(1);
    expect(h.runtime.status().pausedReason).toBeNull();
  });

  it("only enqueues segments that were sealed", async () => {
    const h = createHarness();
    await h.runtime.start();
    expect(() =>
      h.runtime.enqueueSealedSegmentUpload(0, async () => undefined),
    ).toThrow(RangeError);
  });
});

describe("no-bucket direct path", () => {
  async function sealedHarness(
    bucketConfigured: boolean,
    local: string,
    remote: string,
  ) {
    const link = createFakePeer(local, remote);
    const h = createHarness({
      overrides: {
        bucketConfigured,
        peer: link.peer,
        channel: link.channel,
      },
    });
    await h.runtime.start();
    await pushMany(h, 3);
    await h.runtime.stop();
    return { h, link };
  }

  it("never tells the guest memory-held video is safe on the device", async () => {
    const link = createFakePeer("relay", "host");
    const h = createHarness({
      overrides: {
        bucketConfigured: false,
        peer: link.peer,
        channel: link.channel,
        writer: createMemoryWriterSink(),
      },
    });
    await h.runtime.start();
    await pushMany(h, 3);
    await h.runtime.stop();
    await h.runtime.sendSealedSegmentDirect(0);

    const guest = h.notices.find(
      (n) => n.code === "direct_path_refused" && n.audience === "guest",
    );
    expect(guest?.message).toBeDefined();
    expect(guest?.message).not.toContain("safe on this device");
  });

  it("refuses a relayed pair: zero bytes sent, bytes held, guest and host told", async () => {
    for (const [local, remote] of [
      ["relay", "host"],
      ["srflx", "relay"],
      ["relay", "relay"],
    ] as const) {
      const { h, link } = await sealedHarness(false, local, remote);
      const outcome = await h.runtime.sendSealedSegmentDirect(0);
      expect(outcome).toEqual({
        sent: false,
        bytesSent: 0,
        reason: "guard_refused",
      });
      expect(link.sent).toHaveLength(0);
      expect(link.getStats).toHaveBeenCalledTimes(1);
      expect(h.fake.state.reads).toHaveLength(0);
      const refused = h.notices.filter((n) => n.code === "direct_path_refused");
      expect(refused.map((n) => n.audience)).toEqual(["guest", "host"]);
      expect(refused.every((n) => n.decision === TURN_DECISION_ID)).toBe(true);
      expect(h.runtime.status().durableLenBytes).toBe(0);
      expect(h.sealed[0]?.durableLenBytes).toBe(300);
    }
  });

  it("sends over host, srflx and prflx pairs through the guard", async () => {
    for (const local of ["host", "srflx", "prflx"]) {
      for (const remote of ["host", "srflx", "prflx"]) {
        const { h, link } = await sealedHarness(false, local, remote);
        const outcome = await h.runtime.sendSealedSegmentDirect(0);
        expect(outcome).toEqual({ sent: true, bytesSent: 300, reason: "sent" });
        expect(concat(link.sent)).toEqual(h.fake.disk.get(0));
        expect(h.notices.some((n) => n.code === "direct_path_refused")).toBe(
          false,
        );
      }
    }
  });

  it("stays off when a bucket is configured or no peer is connected", async () => {
    const withBucket = await sealedHarness(true, "host", "host");
    await expect(
      withBucket.h.runtime.sendSealedSegmentDirect(0),
    ).resolves.toMatchObject({ sent: false, reason: "bucket_configured" });
    expect(withBucket.link.getStats).not.toHaveBeenCalled();

    const h = createHarness({ overrides: { bucketConfigured: false } });
    await h.runtime.start();
    await pushMany(h, 1);
    await h.runtime.stop();
    await expect(h.runtime.sendSealedSegmentDirect(0)).resolves.toMatchObject({
      sent: false,
      reason: "no_peer",
    });
  });

  it("reports a closed data channel and keeps the bytes", async () => {
    const { h, link } = await sealedHarness(false, "host", "host");
    link.channel.readyState = "closed";
    const outcome = await h.runtime.sendSealedSegmentDirect(0);
    expect(outcome).toMatchObject({
      sent: false,
      bytesSent: 0,
      reason: "channel_not_open",
    });
    expect(link.sent).toHaveLength(0);
  });
});

describe("crash recovery", () => {
  it("discards unflushed trailing bytes and stays inside the K2 loss budget", async () => {
    const h = createHarness();
    await h.runtime.start();
    await pushMany(h, 3);
    await h.push({ durationSec: 1 });
    const snapshot = h.runtime.snapshot();

    const recovered = h.runtime.recoverAfterCrash({
      snapshot,
      observedFileBytes: 400,
      captureClockSec: 7.5,
    });
    expect(recovered).toMatchObject({
      tier: "K2",
      truncateToBytes: 300,
      readyToUploadBytes: 300,
      discardedTrailingBytes: 100,
      corruptBytesRemaining: 0,
      recoveredPtsSec: 6,
      estimatedLostSec: 1.5,
      maxLossBudgetSec: 2.5,
      withinTierLossBudget: true,
    });
  });

  it("cuts a torn write back to the last whole fragment", async () => {
    const h = createHarness();
    await h.runtime.start();
    await pushMany(h, 3);
    const recovered = h.runtime.recoverAfterCrash({
      snapshot: h.runtime.snapshot(),
      observedFileBytes: 250,
      captureClockSec: 6.5,
    });
    expect(recovered).toMatchObject({
      truncateToBytes: 200,
      discardedTrailingBytes: 50,
      corruptBytesRemaining: 0,
      recoveredPtsSec: 4,
    });
  });

  it("allows K3 a four second budget that K2 would exceed", async () => {
    const h = createHarness({ probe: K3_PROBE, rungInput: RUNG_1080 });
    await h.runtime.start();
    await pushMany(h, 3);
    const input = {
      snapshot: h.runtime.snapshot(),
      observedFileBytes: 300,
      captureClockSec: 9,
    };
    const k3 = h.runtime.recoverAfterCrash(input);
    expect(k3).toMatchObject({
      tier: "K3",
      estimatedLostSec: 3,
      maxLossBudgetSec: 4,
      withinTierLossBudget: true,
    });
    const asK2 = h.runtime.recoverAfterCrash({
      ...input,
      snapshot: { ...input.snapshot, tier: "K2" },
    });
    expect(asK2.withinTierLossBudget).toBe(false);
  });

  it("rejects malformed recovery input", () => {
    const h = createHarness();
    expect(() =>
      h.runtime.recoverAfterCrash({
        snapshot: null as never,
        observedFileBytes: 0,
        captureClockSec: 0,
      }),
    ).toThrow(RangeError);
  });
});

describe("RangeError guards", () => {
  const goodDeps = () => createHarness().deps;

  it("rejects malformed dependencies", () => {
    const base = goodDeps();
    const bad: unknown[] = [
      null,
      "deps",
      [],
      { ...base, cameraId: "" },
      { ...base, cameraId: 7 },
      { ...base, takeIndex: -1 },
      { ...base, takeIndex: Number.NaN },
      { ...base, takeIndex: 1.5 },
      { ...base, takeIndex: Number.POSITIVE_INFINITY },
      { ...base, bucketConfigured: "no" },
      { ...base, rungInput: null },
      { ...base, writer: undefined },
      { ...base, pacer: undefined },
      { ...base, nowMs: undefined },
      { ...base, digestSha256: "digest" },
      { ...base, requestWakeLock: undefined },
      { ...base, requestStoragePersist: undefined },
      { ...base, probeCapabilities: undefined },
    ];
    for (const deps of bad) {
      expect(() =>
        createVideoKeeperRuntime(deps as VideoKeeperRuntimeDeps),
      ).toThrow(RangeError);
    }
  });

  it("rejects malformed fragments", async () => {
    const h = createHarness();
    await h.runtime.start();
    const good = { data: new Uint8Array(10), ptsSec: 2, durationSec: 2 };
    const bad: unknown[] = [
      null,
      "fragment",
      [],
      { ...good, data: [1, 2, 3] },
      { ...good, data: new Uint8Array(0) },
      { ...good, bytes: 11 },
      { ...good, ptsSec: Number.NaN },
      { ...good, ptsSec: -1 },
      { ...good, ptsSec: Number.POSITIVE_INFINITY },
      { ...good, ptsSec: "2" },
      { ...good, durationSec: -2 },
      { ...good, durationSec: Number.NaN },
      { ...good, durationSec: 0 },
    ];
    for (const fragment of bad) {
      await expect(
        h.runtime.pushFragment(fragment as never),
      ).rejects.toBeInstanceOf(RangeError);
    }
    expect(h.runtime.status().pendingBytes).toBe(0);
    await h.runtime.pushFragment({ ...good, durationSec: 1 });
    await expect(
      h.runtime.pushFragment({ ...good, durationSec: 1 }),
    ).rejects.toBeInstanceOf(RangeError);
  });

  it("rejects malformed pressure signals", async () => {
    const h = createHarness();
    await h.runtime.start();
    const bad: unknown[] = [
      null,
      "critical",
      [],
      { freeBytes: Number.NaN },
      { freeBytes: -1 },
      { freeBytes: 1.5 },
      { freeBytes: Number.POSITIVE_INFINITY },
      { freeBytes: Number.MAX_SAFE_INTEGER + 2 },
      { freeBytes: "5" },
      { freeBytes: null, encodeQueueDepth: -1 },
      { freeBytes: null, encodeQueueDepth: 1.5 },
      { freeBytes: null, droppedFrameRatio: 2 },
      { freeBytes: null, droppedFrameRatio: Number.NaN },
      { freeBytes: null, batteryLevel: -0.1 },
      { freeBytes: null, batteryLevel: 1.1 },
      { freeBytes: null, batteryCharging: "yes" },
      { freeBytes: null, computePressure: "extreme" },
      { freeBytes: null, computePressure: "constructor" },
      { freeBytes: null, computePressure: "toString" },
      { freeBytes: null, computePressure: "__proto__" },
      { freeBytes: null, computePressure: 3 },
    ];
    for (const signals of bad) {
      await expect(
        h.runtime.reportSignals(signals as never),
      ).rejects.toBeInstanceOf(RangeError);
    }
    expect(h.runtime.status().rung).toBe("4k30");
  });

  it("rejects malformed upload reads", async () => {
    const h = createHarness();
    await h.runtime.start();
    await pushMany(h, 1);
    for (const [offset, max] of [
      [-1, 10],
      [Number.NaN, 10],
      [1.5, 10],
      [Number.POSITIVE_INFINITY, 10],
      [0, 0],
      [0, -4],
      [0, Number.NaN],
    ] as const) {
      await expect(
        h.runtime.readDurableChunk(offset, max),
      ).rejects.toBeInstanceOf(RangeError);
    }
    await expect(h.runtime.readDurableChunk(0, 10, 9)).rejects.toBeInstanceOf(
      RangeError,
    );
  });

  it("rejects a digest that is not 64 lowercase hex characters", async () => {
    for (const bad of ["ABC", "A".repeat(64), "", "z".repeat(64)]) {
      const h = createHarness({
        overrides: { digestSha256: async () => bad },
      });
      await h.runtime.start();
      await pushMany(h, 1);
      await expect(h.runtime.stop()).rejects.toBeInstanceOf(RangeError);
      expect(h.sealed).toHaveLength(0);
      expect(h.wake.released).toBe(1);
    }
  });

  it("uses plain errors for calls made in the wrong state and RangeError for a missing journal", async () => {
    const h = createHarness();
    await expect(h.push()).rejects.toThrow("Not recording");
    await expect(h.runtime.reportSignals({ freeBytes: null })).rejects.toThrow(
      "Not recording",
    );
    expect(() => h.runtime.snapshot()).toThrow(RangeError);
  });
});

describe("onSegmentOpened", () => {
  const harness = (takeClockSec = 50) => {
    const { writer, state } = createFakeWriter();
    const opened: unknown[] = [];
    const clock = createFakeClock();
    const runtime = createVideoKeeperRuntime({
      cameraId: "cam",
      takeIndex: 0,
      bucketConfigured: false,
      rungInput: RUNG_1080,
      probeCapabilities: async () => K3_PROBE,
      nowMs: clock.nowMs,
      takeClockSec: () => takeClockSec,
      writer,
      digestSha256: async () => "a".repeat(64),
      requestWakeLock: async () => ({ release: () => undefined }),
      requestStoragePersist: async () => true,
      pacer: createVideoUploadPacer({ clock: clock.clock }),
      onSegmentOpened: (segment) =>
        opened.push({ ...segment, opens: state.opens.length }),
    });
    return { runtime, opened, state };
  };

  it("reports each segment after its file opens, with its start on the take clock", async () => {
    const { runtime, opened } = harness();
    await runtime.start();
    await runtime.pushFragment({
      data: new Uint8Array(4),
      durationSec: 300,
      ptsSec: 300,
    });
    expect(opened).toEqual([
      { segmentIndex: 0, startSec: 50, rung: "1080p30", opens: 1 },
      { segmentIndex: 1, startSec: 350, rung: "1080p30", opens: 2 },
    ]);
  });

  it("reports nothing when the first file fails to open", async () => {
    const { runtime, opened, state } = harness();
    state.failOpen = true;
    await expect(runtime.start()).rejects.toThrow("open failed");
    expect(opened).toEqual([]);
  });

  it("warns that a K3 crash could lose about the last 10 seconds", async () => {
    const { runtime } = harness();
    const status = await runtime.start();
    expect(status.notices.map((notice) => notice.message)).toContain(
      "Reduced recovery: a crash could lose about the last 10 seconds.",
    );
  });
});
