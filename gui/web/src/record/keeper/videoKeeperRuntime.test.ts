import { describe, expect, it, vi } from "vitest";
import { validateSyncLedger } from "./videoKeeperJournal";
import {
  createVideoKeeperRuntime,
  type KeeperNotice,
  type OpenedSegment,
  type SealedSegmentDescriptor,
  type VideoKeeperProbe,
  type VideoKeeperRuntimeDeps,
  type VideoWriterSink,
} from "./videoKeeperRuntime";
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

const NOT_SAVED =
  "This device couldn't save your video. Your audio is recorded separately. To try again, turn the camera off and on.";

function digestFor(segmentIndex: number): string {
  return (segmentIndex + 1).toString(16).padStart(64, "0");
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
    await h.runtime.lowerTo("720p30", "busy");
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
    await h.runtime.lowerTo("720p30", "busy");
    expect(h.runtime.status()).toMatchObject({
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

  it("stops video when a flush rejects, and seals what a second flush saves", async () => {
    const h = createHarness();
    await h.runtime.start();
    const gate = deferred();
    h.fake.state.gate = gate;
    const push = h.push();
    gate.reject(new Error("disk full"));
    await expect(push).rejects.toMatchObject({
      message: NOT_SAVED,
      cause: new Error("disk full"),
    });
    expect(h.runtime.status()).toMatchObject({
      phase: "recording",
      videoStopped: true,
      rung: "audio-only",
      totalDurableBytes: 100,
    });
    expect(h.sealed).toMatchObject([{ segmentIndex: 0, durableLenBytes: 100 }]);
    await expect(h.push()).resolves.toEqual({ accepted: false });
    await h.runtime.stop();
    expect(h.sealed).toHaveLength(1);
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

describe("a fragment that cannot be written", () => {
  it("stops video at once, and leaves nothing to seal when it was the first", async () => {
    const onStopped = vi.fn();
    const h = createHarness({ overrides: { onStopped } });
    await h.runtime.start();
    vi.spyOn(h.fake.writer, "append").mockRejectedValue(new Error("no disk"));
    await expect(h.push()).rejects.toThrow(NOT_SAVED);
    expect(h.runtime.status()).toMatchObject({
      videoStopped: true,
      totalDurableBytes: 0,
    });
    expect(h.sealed).toEqual([]);
    expect(onStopped).toHaveBeenLastCalledWith(false);
  });

  it("seals the fragments before it without waiting for Stop", async () => {
    const h = createHarness();
    await h.runtime.start();
    await pushMany(h, 2);
    vi.spyOn(h.fake.writer, "append").mockRejectedValue(new Error("no disk"));
    await expect(h.push()).rejects.toThrow(NOT_SAVED);
    expect(h.sealed).toMatchObject([{ durableLenBytes: 200, durationSec: 4 }]);
  });

  it("says when the bytes before it stay unsealed, then seals them at Stop", async () => {
    const onStopped = vi.fn();
    const h = createHarness({ overrides: { onStopped } });
    await h.runtime.start();
    await h.push();
    vi.spyOn(h.fake.writer, "append").mockRejectedValue(new Error("no disk"));
    h.digest.mockRejectedValueOnce(new Error("no read"));
    await expect(h.push()).rejects.toThrow(NOT_SAVED);
    expect(onStopped).toHaveBeenLastCalledWith(true);
    await h.runtime.stop();
    expect(h.sealed).toHaveLength(1);
    expect(onStopped).toHaveBeenLastCalledWith(false);
  });

  it("says so in the guest's words when Stop cannot let go of the file", async () => {
    const h = createHarness();
    Object.assign(h.fake.writer, {
      close: async () => {
        throw new DOMException("The object can not be found", "NotFoundError");
      },
    });
    await h.runtime.start();
    await h.push();
    await expect(h.runtime.stop()).rejects.toThrow(NOT_SAVED);
  });

  it("says so when no number is free, after 512 tries", async () => {
    const claims = {
      claim: vi.fn(async () => {
        if (claims.claim.mock.calls.length > 5_000) throw new Error("endless");
        return false;
      }),
      release: () => undefined,
      take: () => null,
      releaseAll: () => undefined,
    };
    const h = createHarness({
      overrides: {
        writer: createVideoOpfsWriter(createCrashableVideoStorage(), claims),
      },
    });
    await expect(h.runtime.start()).rejects.toThrow(NOT_SAVED);
    expect(claims.claim).toHaveBeenCalledTimes(512);
  });

  it("says so after ten seconds when each number takes long to refuse", async () => {
    const clock = vi.spyOn(performance, "now").mockReturnValue(0);
    const claims = {
      claim: vi.fn(async () => {
        clock.mockReturnValue(performance.now() + 4_000);
        return false;
      }),
      release: () => undefined,
      take: () => null,
      releaseAll: () => undefined,
    };
    const h = createHarness({
      overrides: {
        writer: createVideoOpfsWriter(createCrashableVideoStorage(), claims),
      },
    });
    await expect(h.runtime.start()).rejects.toThrow(NOT_SAVED);
    expect(claims.claim).toHaveBeenCalledTimes(3);
    clock.mockRestore();
  });

  it("stops video when the next segment's file cannot be opened", async () => {
    const h = createHarness();
    await h.runtime.start();
    h.fake.state.failOpen = true;
    await expect(h.push({ durationSec: 300 })).rejects.toThrow(NOT_SAVED);
    expect(h.runtime.status().videoStopped).toBe(true);
    expect(h.sealed).toMatchObject([{ segmentIndex: 0, durationSec: 300 }]);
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

    expect(h.runtime.nextRung(null)).toBe("1080p60");
    await h.runtime.lowerTo("1080p60", "busy");
    const first = h.runtime.status();
    expect(first).toMatchObject({
      rung: "1080p60",
      load: { rung: "1080p60", reason: "busy" },
      durableLenBytes: 0,
    });
    expect(h.sealed[0]).toMatchObject({
      rung: "4k30",
      rotationReason: "rung_change",
      durableLenBytes: 100,
    });

    await h.push();
    await h.runtime.lowerTo("1080p30", "busy");
    expect(h.runtime.status().rung).toBe("1080p30");
    expect(h.sealed[1]).toMatchObject({ rung: "1080p60" });
    expect(h.fake.state.opens.map(([, codec]) => codec)).toEqual([
      "avc1.640033",
      "avc1.64002a",
      "avc1.640028",
    ]);
  });

  it("goes on in the open file when nothing is in it yet", async () => {
    const opened: OpenedSegment[] = [];
    const h = createHarness({
      probe: K3_PROBE,
      rungInput: RUNG_1080,
      overrides: { rotateSec: 2, onSegmentOpened: (s) => opened.push(s) },
    });
    await h.runtime.start();
    await h.push();
    await h.runtime.lowerTo("720p30", "busy");
    await h.push();
    expect(h.fake.state.opens.map(([index]) => index)).toEqual([0, 1, 2]);
    expect(h.sealed.map((s) => [s.segmentIndex, s.rung])).toEqual([
      [0, "1080p30"],
      [1, "720p30"],
    ]);
    expect(opened.map((s) => [s.segmentIndex, s.rung])).toEqual([
      [0, "1080p30"],
      [1, "1080p30"],
      [1, "720p30"],
      [2, "720p30"],
    ]);
  });

  it("starts where the take's video had already gone down to", async () => {
    const load = { rung: "360p30", reason: "battery" } as const;
    const h = createHarness({
      probe: K3_PROBE,
      rungInput: RUNG_1080,
      overrides: { load },
    });
    expect(await h.runtime.start()).toMatchObject({ rung: "360p30", load });
    expect(h.runtime.nextRung(null)).toBe("audio-only");
  });

  it("stops video while audio keeps running", async () => {
    const h = createHarness();
    await h.runtime.start();
    await h.push();
    await h.runtime.stopVideo("battery");
    expect(h.runtime.status()).toMatchObject({
      rung: "audio-only",
      load: { rung: "audio-only", reason: "battery" },
      videoStopped: true,
      phase: "recording",
    });
    expect(h.sealed.map((s) => s.rotationReason)).toEqual(["stop"]);

    const opensBefore = h.fake.state.opens.length;
    await expect(h.push()).resolves.toEqual({ accepted: false });
    await h.runtime.lowerTo("360p30", "busy");
    expect(h.runtime.status().rung).toBe("audio-only");
    expect(h.fake.state.opens).toHaveLength(opensBefore);

    await h.runtime.stop();
    expect(h.sealed).toHaveLength(1);
    expect(h.wake.released).toBe(1);
  });

  it.each([
    ["stopping", (h: Harness) => h.runtime.stopVideo("busy")],
    ["a smaller picture", (h: Harness) => h.runtime.lowerTo("720p30", "busy")],
  ])(
    "stops video even when the last segment can't be saved: %s",
    async (_name, step) => {
      const h = createHarness();
      await h.runtime.start();
      await h.push();
      h.digest.mockRejectedValue(new Error("digest failed"));
      await expect(step(h)).rejects.toThrow(NOT_SAVED);
      expect(h.runtime.status()).toMatchObject({
        videoStopped: true,
        rung: "audio-only",
      });
      await expect(h.push()).resolves.toEqual({ accepted: false });
    },
  );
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
    await expect(h.runtime.stop()).rejects.toThrow(NOT_SAVED);
    expect(h.wake.released).toBe(1);
    expect(h.runtime.status()).toMatchObject({
      phase: "stopped",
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
    await expect(h.runtime.start()).rejects.toThrow(NOT_SAVED);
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
    // A step can come after Stop: there is nothing left to lower then.
    await h.runtime.lowerTo("720p30", "busy");
    await h.runtime.stopVideo("busy");
    expect(h.runtime.status()).toMatchObject({ load: null });
    expect(() => h.runtime.snapshot()).toThrow(RangeError);
  });
});

describe("onSegmentOpened", () => {
  const harness = (
    takeClockSec = 50,
    more: Partial<VideoWriterSink> = {},
    deps: Pick<VideoKeeperRuntimeDeps, "askedForSec" | "onSegmentDurable"> = {},
  ) => {
    const { writer, state } = createFakeWriter();
    const digestSha256 = vi.fn(async () => "a".repeat(64));
    const opened: unknown[] = [];
    const sealed: SealedSegmentDescriptor[] = [];
    const clock = createFakeClock();
    const runtime = createVideoKeeperRuntime({
      cameraId: "cam",
      takeIndex: 0,
      rungInput: RUNG_1080,
      probeCapabilities: async () => K3_PROBE,
      nowMs: clock.nowMs,
      takeClockSec: () => takeClockSec,
      ...deps,
      writer: { ...writer, ...more },
      digestSha256,
      requestWakeLock: async () => ({ release: () => undefined }),
      requestStoragePersist: async () => true,
      pacer: createVideoUploadPacer({ clock: clock.clock }),
      onSegmentOpened: (segment) =>
        opened.push({ ...segment, opens: state.opens.length }),
      onSegmentSealed: (segment) => sealed.push(segment),
    });
    return { runtime, opened, sealed, state, digestSha256 };
  };

  it("reports each segment after its file opens, with its start and its recorder's on the take clock", async () => {
    const { runtime, opened } = harness();
    await runtime.start();
    await runtime.pushFragment({
      data: new Uint8Array(4),
      durationSec: 300,
      ptsSec: 300,
    });
    expect(opened).toEqual([
      {
        segmentIndex: 0,
        startSec: 50,
        clockSec: 50,
        atSec: 0,
        rung: "1080p30",
        opens: 1,
      },
      {
        segmentIndex: 1,
        startSec: 350,
        clockSec: 50,
        atSec: 300,
        rung: "1080p30",
        opens: 2,
      },
    ]);
  });

  it("lets a writer that keeps the video finish each segment, and reads none back", async () => {
    const calls: unknown[] = [];
    const { runtime, digestSha256 } = harness(50, {
      opened: (take, segment) => calls.push([take, segment]),
      finish: (...ended) => calls.push(ended),
    });
    await runtime.start();
    await runtime.pushFragment({
      data: new Uint8Array(4),
      durationSec: 300,
      ptsSec: 300,
    });
    await runtime.stop();
    expect(calls).toEqual([
      [
        0,
        {
          segmentIndex: 0,
          startSec: 50,
          clockSec: 50,
          atSec: 0,
          rung: "1080p30",
        },
      ],
      [0, 4],
      // The next one, which was still empty.
      [1, 0],
    ]);
    expect(digestSha256).not.toHaveBeenCalled();
  });

  it("lets the writer finish a segment that didn't open", async () => {
    const finish = vi.fn();
    const { runtime } = harness(50, {
      finish,
      open: async () => {
        throw new Error("no file");
      },
    });
    await expect(runtime.start()).rejects.toThrow(/couldn't save your video/);
    expect(finish.mock.calls).toEqual([[0, 0]]);
  });

  it("starts the video where its first picture came, not where the recorder was asked to start", async () => {
    const told: OpenedSegment[] = [];
    const { runtime, opened, sealed } = harness(50, {
      opened: (_take, segment) => told.push(segment),
    });
    await runtime.start();
    expect(told).toEqual([]);
    for (const ptsSec of [150, 300, 450]) {
      await runtime.pushFragment({
        data: new Uint8Array(4),
        durationSec: 150,
        ptsSec,
        ...(ptsSec === 150 ? { startDelaySec: 0.18 } : {}),
      });
    }
    await runtime.stop();
    expect(told.map(({ startSec }) => startSec)).toEqual([50.18, 350.18]);
    // Its record on the device is written again, for a page that crashes.
    expect(opened).toMatchObject([
      { segmentIndex: 0, startSec: 50 },
      { segmentIndex: 0, startSec: 50.18 },
      { segmentIndex: 1, startSec: 350.18 },
    ]);
    expect(sealed.map((s) => s.segmentStartedSec)).toEqual([50.18, 350.18]);
  });

  it.each([
    ["in a fragment", 3, 2, 53],
    ["between two", 4, 2, 54],
    ["before the first", 0, 0, null],
    ["after the last", 9, 4, 58],
  ])(
    "drops at Stop the fragments that began after a pause %s",
    async (_, askedSec, fragments, endSec) => {
      const cuts: unknown[] = [];
      const asked: unknown[] = [];
      const { runtime, sealed } = harness(
        50,
        { truncate: async (...cut) => void cuts.push(cut) },
        {
          askedForSec: (...recording) => {
            asked.push(recording);
            return Math.min(askedSec, recording[1]);
          },
        },
      );
      await runtime.start();
      for (const ptsSec of [2, 4, 6, 8]) {
        await runtime.pushFragment({
          data: new Uint8Array(10),
          durationSec: 2,
          ptsSec,
        });
      }
      await runtime.stop();
      expect(asked).toEqual([[50, 8]]);
      expect(cuts).toEqual(fragments === 4 ? [] : [[0, fragments * 10]]);
      expect(
        sealed.map((s) => [
          s.durableLenBytes,
          s.durationSec,
          s.segmentEndedSec,
        ]),
      ).toEqual(
        endSec === null ? [] : [[fragments * 10, fragments * 2, endSec]],
      );
      expect(runtime.status().totalDurableBytes).toBe(fragments * 10);
    },
  );

  it.each([
    ["a camera's usual delay", 0.5, 50, 53.5],
    ["a camera that was away at first", 20.5, 69.5, 73],
  ])(
    "leaves %s out of a cutoff only as far as it is sure of it",
    async (_, startDelaySec, clockSec, endSec) => {
      const asked: unknown[] = [];
      const askedForSec = (...recording: [number, number]) => {
        asked.push(recording);
        return 3.5;
      };
      const { runtime, sealed } = harness(50, {}, { askedForSec });
      await runtime.start();
      for (const ptsSec of [2, 4, 6, 8]) {
        await runtime.pushFragment({
          data: new Uint8Array(10),
          durationSec: 2,
          ptsSec,
          ...(ptsSec === 2 ? { startDelaySec } : {}),
        });
      }
      await runtime.stop();
      expect(asked).toEqual([[clockSec, 8]]);
      expect(sealed.map((s) => s.durableLenBytes)).toEqual([20]);
      // The pause itself, where the next recording may begin.
      expect(sealed.map((s) => s.segmentEndedSec)).toEqual([endSec]);
    },
  );

  it.each([
    ["a step that left no hole", 0, 50, 57.5],
    ["a step while the camera was away", 5, 55, 62.5],
  ])(
    "keeps the camera's first delay out of a cutoff after %s",
    async (_, gapSec, clockSec, endSec) => {
      const asked: unknown[] = [];
      const askedForSec = (...recording: [number, number]) => {
        asked.push(recording);
        return 7.5;
      };
      const { runtime, sealed } = harness(50, {}, { askedForSec });
      await runtime.start();
      const push = (ptsSec: number, startDelaySec?: number) =>
        runtime.pushFragment({
          data: new Uint8Array(10),
          durationSec: 2,
          ptsSec,
          startDelaySec,
        });
      await push(2, 0.5);
      await push(4);
      await runtime.lowerTo("720p30", "busy");
      await push(6, gapSec);
      await push(8);
      await runtime.stop();
      expect(asked).toEqual([[clockSec, 8]]);
      expect(sealed.map((s) => s.segmentStartedSec)).toEqual([
        50.5,
        54.5 + gapSec,
      ]);
      expect(sealed.at(-1)?.segmentEndedSec).toBe(endSec);
    },
  );

  it("reports nothing when the first file fails to open", async () => {
    const { runtime, opened, state } = harness();
    state.failOpen = true;
    await expect(runtime.start()).rejects.toThrow(NOT_SAVED);
    expect(opened).toEqual([]);
  });

  it("warns that a K3 crash could lose about the last 10 seconds", async () => {
    const { runtime } = harness();
    const status = await runtime.start();
    expect(status.notices.map((notice) => notice.message)).toContain(
      "Reduced recovery: a crash could lose about the last 10 seconds.",
    );
  });

  it("emits onSegmentDurable after each committed flush and when cutLateEnd shrinks bytes", async () => {
    const durableEvents: unknown[] = [];
    const { runtime } = harness(
      20,
      {},
      {
        askedForSec: () => 2,
        onSegmentDurable: (progress) => durableEvents.push(progress),
      },
    );
    await runtime.start();
    await runtime.pushFragment({
      data: new Uint8Array(100),
      durationSec: 2,
      ptsSec: 2,
      startDelaySec: 0.5,
    });
    await runtime.pushFragment({
      data: new Uint8Array(120),
      durationSec: 2,
      ptsSec: 4,
    });
    expect(durableEvents).toEqual([
      {
        takeIndex: 0,
        segmentIndex: 0,
        rung: "1080p30",
        segmentStartedSec: 20.5,
        durableLenBytes: 100,
        durableDurationSec: 2,
      },
      {
        takeIndex: 0,
        segmentIndex: 0,
        rung: "1080p30",
        segmentStartedSec: 20.5,
        durableLenBytes: 220,
        durableDurationSec: 4,
      },
    ]);
    await runtime.stop();
    expect(durableEvents.at(-1)).toEqual({
      takeIndex: 0,
      segmentIndex: 0,
      rung: "1080p30",
      segmentStartedSec: 20.5,
      durableLenBytes: 100,
      durableDurationSec: 2,
    });
  });
});
