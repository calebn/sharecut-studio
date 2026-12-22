import { describe, expect, it } from "vitest";
import { fmp4Fragment, fmp4Init } from "../../test/fmp4Boxes";
import { startBrowserVideoCapture } from "./browserVideoCapture";
import { concatBytes } from "./fmp4";
import {
  K2_MAX_CRASH_LOSS_SEC,
  K3_MAX_CRASH_LOSS_SEC,
} from "./videoKeeperJournal";
import {
  createVideoKeeperRuntime,
  type VideoKeeperProbe,
} from "./videoKeeperRuntime";
import {
  createCrashableVideoStorage,
  createVideoOpfsWriter,
} from "./videoOpfsWriter";
import {
  createVideoUploadPacer,
  type PacerClock,
  VIDEO_UPLOAD_PART_BYTES,
} from "./videoUploadPacer";

const GIB = 1024 * 1024 * 1024;

function mulberry32(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function deterministicBytes(seed: number, length: number): Uint8Array {
  const out = new Uint8Array(length);
  for (let i = 0; i < length; i += 1) {
    out[i] = (seed * 31 + i * 17) & 0xff;
  }
  return out;
}

function makeFakePacerClock(): PacerClock {
  let now = 1_000;
  let nextId = 1;
  return {
    nowMs: () => {
      now += 50;
      return now;
    },
    setTimer: (fn) => {
      const id = nextId++;
      queueMicrotask(fn);
      return id;
    },
    clearTimer: () => undefined,
  };
}

function makeProbe(tier: "K2" | "K3"): VideoKeeperProbe {
  return {
    cameraGranted: true,
    workerHasMediaStreamTrackProcessor: tier === "K2",
    hasVideoEncoder: tier === "K2",
    hasWebCodecsMp4Muxer: tier === "K2",
    supportsWebCodecsH264: tier === "K2",
    mediaRecorderMp4MimeType: tier === "K3" ? "video/mp4" : null,
    opfsWritable: true,
    storageEstimate: { quotaBytes: 200 * GIB, usageBytes: 0 },
  };
}

async function runRandomizedCrashTrial(
  tier: "K2" | "K3",
  trialIndex: number,
  killClockSec: number,
) {
  const storage = createCrashableVideoStorage();
  const writer = createVideoOpfsWriter(storage);
  const clockMs = { value: 10_000 };
  const pacer = createVideoUploadPacer({ clock: makeFakePacerClock() });
  const segmentGroundTruth = new Map<number, Uint8Array[]>();

  const runtime = createVideoKeeperRuntime({
    cameraId: `cam-${tier}`,
    takeIndex: trialIndex,
    bucketConfigured: true,
    rungInput: {
      deviceFormFactor: "desktop",
      cameraMaxWidth: 1920,
      cameraMaxHeight: 1080,
      cameraMaxFps: 30,
    },
    probeCapabilities: async () => makeProbe(tier),
    nowMs: () => {
      clockMs.value += 250;
      return clockMs.value;
    },
    writer,
    digestSha256: async (segIdx) => String(segIdx).padStart(64, "a"),
    requestWakeLock: async () => ({ release: async () => undefined }),
    requestStoragePersist: async () => true,
    pacer,
  });

  await runtime.start();

  // Drive real capture adapter -> runtime.pushFragment -> OPFS writer.
  const stepSec = tier === "K2" ? 0.5 : 2.0;
  let pendingFragDone: (() => void) | null = null;
  const waitNextFragmentCommitted = () =>
    new Promise<void>((resolve) => {
      pendingFragDone = resolve;
    });

  if (tier === "K2") {
    let readIdx = 0;
    const targetFrames = Math.floor(killClockSec / stepSec);
    const pendingReads: {
      resolve: (v: {
        done: boolean;
        value?: { timestamp: number; close(): void };
      }) => void;
    }[] = [];

    const session = startBrowserVideoCapture({
      tier: "K2",
      stream: { getVideoTracks: () => [{ id: "k2-track" }] },
      initialRung: "1080p30",
      onFragment: async (frag) => {
        const segIdx = runtime.snapshot().segmentIndex;
        const list = segmentGroundTruth.get(segIdx) ?? [];
        list.push(frag.data);
        segmentGroundTruth.set(segIdx, list);
        await runtime.pushFragment(frag);
        pendingFragDone?.();
        pendingFragDone = null;
      },
      factories: {
        createTrackProcessor: () => ({
          readable: {
            getReader: () => ({
              read: () =>
                new Promise((resolve) => {
                  pendingReads.push({ resolve });
                }),
              cancel: async () => {
                while (pendingReads.length > 0) {
                  pendingReads.shift()?.resolve({ done: true });
                }
              },
            }),
          },
        }),
        createVideoEncoder: (init) => ({
          state: "configured",
          configure: () => undefined,
          encode: (frame, opts) => {
            const payload = deterministicBytes(trialIndex * 97 + readIdx++, 24);
            init.output({
              byteLength: payload.byteLength,
              type: opts?.keyFrame ? "key" : "delta",
              timestamp: frame.timestamp ?? 0,
              duration: stepSec * 1_000_000,
              copyTo: (dest) => dest.set(payload),
            });
          },
          flush: async () => undefined,
          close: () => undefined,
        }),
      },
    });

    for (let i = 1; i <= targetFrames; i += 1) {
      const ptsSec = i * stepSec;
      const done = waitNextFragmentCommitted();
      const slot = pendingReads.shift();
      slot?.resolve({
        done: false,
        value: {
          timestamp: Math.round((ptsSec - stepSec) * 1_000_000),
          close: () => undefined,
        },
      });
      await done;
    }
    // Leave partial un-flushed tail bytes simulating an abrupt kill.
    const openSeg = runtime.snapshot().segmentIndex;
    storage.simulateCrashWrite(openSeg, new Uint8Array([0xde, 0xad, 0xbe]));
    // Simulate process death by dropping runtime/writer without graceful stop().
    expect(session.tier).toBe("K2");
  } else {
    let recorder!: {
      ondataavailable:
        | ((ev: {
            data: { size: number; arrayBuffer(): Promise<ArrayBuffer> };
            timecode: number;
          }) => void)
        | null;
    };
    const targetFrags = Math.floor(killClockSec / stepSec);
    const session = startBrowserVideoCapture({
      tier: "K3",
      stream: { getVideoTracks: () => [{ id: "k3-track" }] },
      initialRung: "1080p30",
      onFragment: async (frag) => {
        const segIdx = runtime.snapshot().segmentIndex;
        const list = segmentGroundTruth.get(segIdx) ?? [];
        if (list.length === 0 && frag.initData) list.push(frag.initData);
        list.push(frag.data);
        segmentGroundTruth.set(segIdx, list);
        await runtime.pushFragment(frag);
        pendingFragDone?.();
        pendingFragDone = null;
      },
      factories: {
        isMediaRecorderTypeSupported: (m) => m === "video/mp4",
        createMediaRecorder: () => {
          const rec = {
            state: "inactive",
            mimeType: "video/mp4",
            ondataavailable: null as
              | ((ev: {
                  data?: {
                    size: number;
                    arrayBuffer(): Promise<ArrayBuffer>;
                  } | null;
                  timecode?: number;
                }) => void)
              | null,
            onerror: null,
            onstop: null,
            start: () => {
              rec.state = "recording";
            },
            stop: () => {
              rec.state = "inactive";
            },
          };
          recorder = rec as unknown as typeof recorder;
          return rec;
        },
      },
    });

    for (let i = 1; i <= targetFrags; i += 1) {
      const done = waitNextFragmentCommitted();
      const media = fmp4Fragment({
        startSec: (i - 1) * stepSec,
        durationSec: stepSec,
        fill: (trialIndex * 53 + i) & 255,
      });
      const payload = i === 1 ? concatBytes(fmp4Init(), media) : media;
      recorder.ondataavailable?.({
        data: {
          size: payload.byteLength,
          arrayBuffer: async () => payload.slice().buffer,
        },
        timecode: i * stepSec * 1000,
      });
      await done;
    }
    // Simulate mid-write uncommitted K3 fragment bytes right when tab is killed.
    const openSeg = runtime.snapshot().segmentIndex;
    storage.simulateCrashWrite(
      openSeg,
      new Uint8Array([0xba, 0xad, 0xf0, 0x0d]),
    );
    expect(session.tier).toBe("K3");
  }

  // Snapshot persisted journal right at crash moment and recover via a brand-new writer.
  const snap = runtime.snapshot();
  const recoveredWriter = createVideoOpfsWriter(storage);
  const recovery = runtime.recoverAfterCrash({
    snapshot: snap,
    observedFileBytes: await recoveredWriter.observedSizeBytes(
      snap.segmentIndex,
    ),
    captureClockSec: killClockSec,
  });
  const truncReport = await recoveredWriter.recoverDurableSegment(
    snap.segmentIndex,
    recovery.truncateToBytes,
  );

  // Verify sealed segments are 100% intact.
  for (const sealed of snap.sealedSegments) {
    const raw = storage.inspectRawFile(sealed.segmentIndex);
    const truthParts = segmentGroundTruth.get(sealed.segmentIndex) ?? [];
    const expected = new Uint8Array(
      truthParts.reduce((s, p) => s + p.byteLength, 0),
    );
    let off = 0;
    for (const part of truthParts) {
      expected.set(part, off);
      off += part.byteLength;
    }
    expect(raw).toEqual(expected.subarray(0, sealed.durableLenBytes));
  }

  // Verify open crashed segment was cleanly truncated to exact durable prefix.
  const recoveredRaw = storage.inspectRawFile(snap.segmentIndex);
  const openParts = segmentGroundTruth.get(snap.segmentIndex) ?? [];
  const openTruth = new Uint8Array(
    openParts.reduce((s, p) => s + p.byteLength, 0),
  );
  let at = 0;
  for (const part of openParts) {
    openTruth.set(part, at);
    at += part.byteLength;
  }
  expect(truncReport.truncatedToBytes).toBe(recovery.truncateToBytes);
  expect(recoveredWriter.durableSizeBytes(snap.segmentIndex)).toBe(
    recovery.truncateToBytes,
  );
  await expect(
    recoveredWriter.read(snap.segmentIndex, 0, truncReport.truncatedToBytes),
  ).resolves.toEqual(openTruth.subarray(0, recovery.truncateToBytes));
  expect(recoveredRaw.byteLength).toBe(recovery.truncateToBytes);
  expect(recoveredRaw).toEqual(openTruth.subarray(0, recovery.truncateToBytes));
  expect(recovery.corruptBytesRemaining).toBe(0);
  expect(recovery.withinTierLossBudget).toBe(true);

  const budget = tier === "K2" ? K2_MAX_CRASH_LOSS_SEC : K3_MAX_CRASH_LOSS_SEC;
  expect(recovery.estimatedLostSec).toBeLessThanOrEqual(budget);

  await writer.closeAll();
  await recoveredWriter.closeAll();
}

describe("#6040 crash-recovery & S13 4K audio-priority acceptance suite", () => {
  it("survives 50 deterministic random tab kills for K2 with <= 2.5s loss and 0 corrupt files", async () => {
    const rand = mulberry32(0x5a17_0002);
    for (let i = 0; i < 50; i += 1) {
      // Sample kill timestamps across [4s, 640s] spanning 300s segment boundaries.
      const killSec = 4 + rand() * 636;
      await runRandomizedCrashTrial("K2", i, killSec);
    }
  });

  it("survives 50 deterministic random tab kills for K3 with <= 4.0s loss and 0 corrupt files", async () => {
    const rand = mulberry32(0x5a17_0003);
    for (let i = 0; i < 50; i += 1) {
      const killSec = 4 + rand() * 636;
      await runRandomizedCrashTrial("K3", i, killSec);
    }
  });

  it("S13 4K upload saturating pacer never starves audio keeper uploads or heartbeats", async () => {
    const pacer = createVideoUploadPacer({
      maxHeartbeatConcurrency: 1,
      maxAudioConcurrency: 1,
      maxVideoConcurrency: 2,
      preemptActiveVideo: true,
      clock: makeFakePacerClock(),
    });

    const videoGate = new Map<number, () => void>();
    const started: string[] = [];
    const completed: string[] = [];

    // Saturate pacer with 8 x 16 MiB 4K video multipart chunks.
    const videoHandles = Array.from({ length: 8 }, (_, idx) =>
      pacer.enqueue({
        lane: "video",
        id: `4k-part-${String(idx)}`,
        byteLength: VIDEO_UPLOAD_PART_BYTES,
        run: (signal) =>
          new Promise<string>((resolve, reject) => {
            started.push(`video-${String(idx)}`);
            if (signal.aborted) {
              reject(signal.reason);
              return;
            }
            const onAbort = () => {
              reject(signal.reason);
            };
            signal.addEventListener("abort", onAbort, { once: true });
            videoGate.set(idx, () => {
              signal.removeEventListener("abort", onAbort);
              completed.push(`video-${String(idx)}`);
              resolve(`video-${String(idx)}`);
            });
          }),
      }),
    );

    // Let initial 2 4K video tasks enter active state.
    await Promise.resolve();
    await Promise.resolve();
    expect(pacer.snapshot().active.video).toBe(2);

    // Pause briefly while queueing an audio + heartbeat burst so dispatch order
    // is strictly verified under simultaneous saturation (heartbeat > audio > video).
    pacer.setPaused(true);

    // Enqueue audio chunks + heartbeat while 4K queue is saturated.
    const audio1 = pacer.enqueue({
      lane: "audio",
      id: "audio-chunk-1",
      byteLength: 512_000,
      run: async () => {
        started.push("audio-1");
        completed.push("audio-1");
        return "audio-1";
      },
    });
    const audio2 = pacer.enqueue({
      lane: "audio",
      id: "audio-chunk-2",
      byteLength: 512_000,
      run: async () => {
        started.push("audio-2");
        completed.push("audio-2");
        return "audio-2";
      },
    });
    const hb = pacer.enqueue({
      lane: "heartbeat",
      id: "hb-1",
      run: async () => {
        started.push("hb-1");
        completed.push("hb-1");
        return "hb-1";
      },
    });

    pacer.setPaused(false);
    expect(pacer.snapshot().videoPausedReason).toBe("high_priority_active");

    await expect(hb.promise).resolves.toBe("hb-1");
    await expect(audio1.promise).resolves.toBe("audio-1");
    await expect(audio2.promise).resolves.toBe("audio-2");

    // Heartbeat and both audio chunks finish BEFORE any remaining queued 4K chunk completes.
    const hbIdx = completed.indexOf("hb-1");
    const a1Idx = completed.indexOf("audio-1");
    const a2Idx = completed.indexOf("audio-2");
    expect(hbIdx).toBe(0);
    expect(a1Idx).toBe(1);
    expect(a2Idx).toBe(2);

    // Now unblock all remaining 4K chunks until drain completes cleanly.
    while (pacer.snapshot().queued.video + pacer.snapshot().active.video > 0) {
      for (const [idx, finish] of Array.from(videoGate.entries())) {
        videoGate.delete(idx);
        finish();
      }
      await Promise.resolve();
      await Promise.resolve();
    }
    await pacer.drain();

    const results = await Promise.all(videoHandles.map((h) => h.promise));
    expect(results).toHaveLength(8);
    expect(completed.slice(0, 3)).toEqual(["hb-1", "audio-1", "audio-2"]);
    expect(pacer.snapshot().completed).toEqual({
      heartbeat: 1,
      audio: 2,
      video: 8,
    });
    expect(started.includes("hb-1")).toBe(true);
  });
});
