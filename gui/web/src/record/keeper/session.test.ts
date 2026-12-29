import { afterEach, describe, expect, it, vi } from "vitest";
import { parseWavHeader, wavPcmToFloat32 } from "../../audio/wavHeader";
import { deferred } from "../../test/deferred";
import { inspectKeeperRecovery } from "../upload/recovery";
import { ClipRegionTracker } from "./clipRegions";
import { sha256Hex } from "./fingerprint";
import { KEEPER_SAMPLE_RATE, toKeeperPcm } from "./pcm";
import type { KeeperGate } from "./segments";
import {
  KEEPER_STALL_MESSAGE,
  type KeeperClipEvent,
  KeeperSession,
  KeeperStallError,
} from "./session";
import {
  type ByteStream,
  keeperMetaPath,
  keeperWavPath,
  MemorySink,
  parseKeeperMeta,
} from "./store";

const ids = { sessionId: "cool-room", participantId: "p_g" };

type Gate = KeeperGate & { sessionId: string; participantId: string };

function recordingGate(overrides: Partial<Gate> = {}): Gate {
  return {
    ...ids,
    role: "guest",
    consented: true,
    roomState: "recording",
    takeIndex: 0,
    recordingMs: 0,
    streamAvailable: true,
    muted: false,
    ...overrides,
  };
}

/** Wrap each stream the sink opens; `openIndex` is 1-based. */
function wrapSinkOpen(
  sink: MemorySink,
  wrap: (stream: ByteStream, openIndex: number) => Partial<ByteStream>,
): void {
  const originalOpen = sink.open.bind(sink);
  let opens = 0;
  sink.open = async (path): Promise<ByteStream> => {
    const stream = await originalOpen(path);
    opens += 1;
    return {
      write: (bytes, offset) => stream.write(bytes, offset),
      close: () => stream.close(),
      ...wrap(stream, opens),
    };
  };
}

function segmentPath(segmentIndex: number, takeIndex = 0): string {
  return keeperWavPath({ ...ids, takeIndex, segmentIndex });
}

function pcmBytes(pcm: Float32Array): Uint8Array {
  const int16 = toKeeperPcm(pcm, KEEPER_SAMPLE_RATE);
  return new Uint8Array(int16.buffer);
}

function stallDetail(session: KeeperSession): string | undefined {
  return (session.error?.cause as Error | undefined)?.message;
}

function tone(
  hz: number,
  seconds: number,
  rate = KEEPER_SAMPLE_RATE,
): Float32Array {
  const n = Math.floor(seconds * rate);
  const out = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    out[i] = Math.sin((2 * Math.PI * hz * i) / rate);
  }
  return out;
}

afterEach(() => {
  vi.useRealTimers();
});

describe("KeeperSession", () => {
  it("announces each segment once its first samples are on disk", async () => {
    const sink = new MemorySink();
    const opened: [number, number][] = [];
    const session = new KeeperSession(sink, undefined, {
      onSegmentOpen: (takeIndex, segments) =>
        opened.push([takeIndex, segments]),
    });
    await session.apply(recordingGate());
    await session.flush();
    expect(opened).toEqual([]);
    session.push(tone(440, 0.1), KEEPER_SAMPLE_RATE);
    session.push(tone(440, 0.1), KEEPER_SAMPLE_RATE);
    await session.flush();
    expect(opened).toEqual([[0, 1]]);
    await session.apply(recordingGate({ roomState: "paused" }));
    await session.apply(recordingGate());
    session.push(tone(440, 0.1), KEEPER_SAMPLE_RATE);
    await session.flush();
    await session.apply(recordingGate({ roomState: "stopped" }));
    expect(opened).toEqual([
      [0, 1],
      [0, 2],
    ]);
    expect(session.segmentsOpened(0)).toBe(2);
    expect(session.segmentsOpened(1)).toBe(0);
  });

  it("never reports or keeps files for a segment that closes without samples", async () => {
    const sink = new MemorySink();
    const opened: [number, number][] = [];
    const session = new KeeperSession(sink, undefined, {
      onSegmentOpen: (takeIndex, segments) =>
        opened.push([takeIndex, segments]),
    });
    await session.apply(recordingGate());
    await session.apply(recordingGate({ roomState: "stopped" }));
    expect(opened).toEqual([]);
    expect(session.segmentsOpened(0)).toBe(0);
    expect([...sink.files.keys()]).toEqual([]);
    expect(session.files).toEqual([]);
    expect(session.error).toBeNull();
  });

  it("keeps segment indices contiguous around an empty middle segment", async () => {
    const sink = new MemorySink();
    const opened: [number, number][] = [];
    const session = new KeeperSession(sink, undefined, {
      onSegmentOpen: (takeIndex, segments) =>
        opened.push([takeIndex, segments]),
    });
    await session.apply(recordingGate());
    session.push(tone(440, 0.1), KEEPER_SAMPLE_RATE);
    await session.flush();
    await session.apply(recordingGate({ roomState: "paused" }));
    await session.apply(recordingGate());
    await session.apply(recordingGate({ roomState: "paused" }));
    await session.apply(recordingGate());
    session.push(tone(440, 0.1), KEEPER_SAMPLE_RATE);
    await session.flush();
    await session.apply(recordingGate({ roomState: "stopped" }));
    expect(opened).toEqual([
      [0, 1],
      [0, 2],
    ]);
    expect(session.segmentsOpened(0)).toBe(2);
    expect(sink.files.has(segmentPath(0))).toBe(true);
    expect(sink.files.has(segmentPath(1))).toBe(true);
    expect(sink.files.has(segmentPath(2))).toBe(false);
    expect(sink.files.has(keeperMetaPath(segmentPath(2)))).toBe(false);
    const reloaded = new KeeperSession(sink);
    await reloaded.restoreCursor(ids.sessionId, 0, ids.participantId);
    expect(reloaded.segmentsOpened(0)).toBe(2);
  });

  it("gives the index back when a take change closes an empty segment", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    await session.apply(recordingGate());
    await session.apply(recordingGate({ takeIndex: 1 }));
    expect(session.segmentsOpened(0)).toBe(0);
    expect(session.segmentsOpened(1)).toBe(1);
    expect([...sink.files.keys()].some((k) => k.includes("/0/"))).toBe(false);
    expect(sink.files.has(segmentPath(0, 1))).toBe(true);
  });

  it("reloads clean after a tab dies with an empty pending segment", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    await session.apply(recordingGate());
    session.push(tone(440, 0.1), KEEPER_SAMPLE_RATE);
    await session.flush();
    await session.apply(recordingGate({ roomState: "paused" }));
    await session.apply(recordingGate());
    await session.flush();
    expect(sink.files.has(segmentPath(1))).toBe(true);
    const reloaded = new KeeperSession(sink);
    await reloaded.restoreCursor(ids.sessionId, 0, ids.participantId);
    expect(reloaded.segmentsOpened(0)).toBe(1);
    expect(sink.files.has(segmentPath(1))).toBe(false);
    expect(sink.files.has(keeperMetaPath(segmentPath(1)))).toBe(false);
  });

  it("keeps the index counted when the empty WAV cannot be removed, and drops it on reload", async () => {
    const sink = new MemorySink();
    const originalRemove = sink.remove.bind(sink);
    let failWav = true;
    sink.remove = async (path) => {
      if (failWav && path.endsWith(".wav")) {
        throw new Error("NoModificationAllowedError");
      }
      return originalRemove(path);
    };
    const session = new KeeperSession(sink);
    await session.apply(recordingGate());
    await session.apply(recordingGate({ roomState: "stopped" }));
    expect(session.segmentsOpened(0)).toBe(1);
    expect(sink.files.has(segmentPath(0))).toBe(true);
    expect(sink.files.has(keeperMetaPath(segmentPath(0)))).toBe(true);
    failWav = false;
    const reloaded = new KeeperSession(sink);
    await reloaded.restoreCursor(ids.sessionId, 0, ids.participantId);
    expect(reloaded.segmentsOpened(0)).toBe(0);
    expect([...sink.files.keys()]).toEqual([]);
  });

  it("drops a header-only WAV with no metadata on reload", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    await session.apply(recordingGate());
    session.push(tone(440, 0.1), KEEPER_SAMPLE_RATE);
    await session.flush();
    await session.apply(recordingGate({ roomState: "paused" }));
    await session.apply(recordingGate());
    await session.flush();
    sink.files.delete(keeperMetaPath(segmentPath(1)));
    expect(sink.files.has(segmentPath(1))).toBe(true);
    const reloaded = new KeeperSession(sink);
    await reloaded.restoreCursor(ids.sessionId, 0, ids.participantId);
    expect(reloaded.segmentsOpened(0)).toBe(1);
    expect(sink.files.has(segmentPath(1))).toBe(false);
  });

  it("keeps a meta-less WAV that holds audio on reload", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    await session.apply(recordingGate());
    session.push(tone(440, 0.1), KEEPER_SAMPLE_RATE);
    await session.flush();
    sink.files.delete(keeperMetaPath(segmentPath(0)));
    const reloaded = new KeeperSession(sink);
    await reloaded.restoreCursor(ids.sessionId, 0, ids.participantId);
    expect(reloaded.segmentsOpened(0)).toBe(1);
    expect(sink.files.has(segmentPath(0))).toBe(true);
  });

  it("keeps a pending segment that already holds audio on reload", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    await session.apply(recordingGate());
    session.push(tone(440, 0.1), KEEPER_SAMPLE_RATE);
    await session.flush();
    const reloaded = new KeeperSession(sink);
    await reloaded.restoreCursor(ids.sessionId, 0, ids.participantId);
    expect(reloaded.segmentsOpened(0)).toBe(1);
    expect(sink.files.has(segmentPath(0))).toBe(true);
  });

  it("does not roll the index back when finalizing an empty segment fails", async () => {
    const sink = new MemorySink();
    wrapSinkOpen(sink, (stream) => ({
      close: async () => {
        throw new Error("close failed");
      },
      abort: async () => stream.close(),
    }));
    const opened: number[] = [];
    const session = new KeeperSession(sink, () => undefined, {
      onSegmentOpen: (_take, segments) => opened.push(segments),
    });
    await session.apply(recordingGate());
    await session.apply(recordingGate({ roomState: "stopped" }));
    expect(session.error).not.toBeNull();
    expect(opened).toEqual([]);
    expect(session.segmentsOpened(0)).toBe(1);
    expect(sink.files.has(segmentPath(0))).toBe(true);
  });

  it("counts the segments a reloaded session finds on disk", async () => {
    const sink = new MemorySink();
    const first = new KeeperSession(sink);
    await first.apply(recordingGate());
    first.push(tone(440, 0.1), KEEPER_SAMPLE_RATE);
    await first.apply(recordingGate({ roomState: "stopped" }));
    const reloaded = new KeeperSession(sink);
    await reloaded.restoreCursor(ids.sessionId, 0, ids.participantId);
    expect(reloaded.segmentsOpened(0)).toBe(1);
  });

  it("leaves recoverable PCM on disk when the tab dies mid-segment", async () => {
    // MemorySink stream writes land immediately, like the sync-access writer.
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    await session.apply(recordingGate());
    session.push(new Float32Array(24_000).fill(0.1), KEEPER_SAMPLE_RATE);
    await session.flush();
    // No dispose: the tab was killed.
    const status = await inspectKeeperRecovery(sink, segmentPath(0));
    expect(status.kind).toBe("recoverable");
    if (status.kind === "recoverable") {
      expect(status.plan.pcmBytes).toBe(24_000 * 2);
    }
  });

  it("advances after an initial header failure before retrying", async () => {
    const sink = new MemorySink();
    wrapSinkOpen(sink, (stream, opens) => ({
      write: async (bytes, offset) => {
        if (opens === 1) {
          throw new Error("header failed");
        }
        await stream.write(bytes, offset);
      },
    }));
    const session = new KeeperSession(sink);
    await expect(session.apply(recordingGate())).rejects.toThrow(
      "header failed",
    );
    await session.retry();
    session.push(tone(440, 0.01), KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(session.files.map((file) => file.segmentIndex)).toEqual([1]);
  });

  it("latches metadata failures and recovers only on an active retry", async () => {
    const sink = new MemorySink();
    let metadataWrites = 0;
    const originalWrite = sink.write.bind(sink);
    sink.write = async (path, bytes) => {
      if (path.endsWith(".json") && metadataWrites++ === 1) {
        throw new Error("metadata failed");
      }
      await originalWrite(path, bytes);
    };
    const session = new KeeperSession(sink);
    const gate = recordingGate();
    await session.apply(gate);
    session.push(tone(440, 0.01), KEEPER_SAMPLE_RATE);
    await expect(session.dispose()).rejects.toThrow("metadata failed");
    const failedWav = sink.files.get(segmentPath(0));
    expect(session.error?.message).toBe("metadata failed");
    await session.apply({ ...gate, roomState: "paused" });
    await session.retry();
    expect(session.error?.message).toBe("metadata failed");
    await session.apply(gate);
    await session.retry();
    session.push(tone(440, 0.01), KEEPER_SAMPLE_RATE);
    await session.dispose();
    // The failed dispose released the open segment but kept its reservation,
    // so the retry does not reopen (and overwrite) segment 0.
    expect(session.files.map((file) => file.segmentIndex)).toEqual([1]);
    expect(sink.files.get(segmentPath(0))).toBe(failedWav);
  });

  it("keeps segment reservations after a clean dispose", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    await session.apply(recordingGate());
    session.push(tone(220, 0.01), KEEPER_SAMPLE_RATE);
    await session.dispose();
    await session.apply(recordingGate({ recordingMs: 20 }));
    session.push(tone(440, 0.01), KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(session.files.map((file) => file.segmentIndex)).toEqual([0, 1]);
  });

  it("latches a write failure, skips queued PCM, and retries in a new segment", async () => {
    const sink = new MemorySink();
    let writes = 0;
    wrapSinkOpen(sink, (stream) => ({
      write: async (bytes, offset) => {
        writes += 1;
        if (writes === 2) {
          throw new Error("quota exceeded");
        }
        await stream.write(bytes, offset);
      },
    }));
    const failures: Error[] = [];
    const session = new KeeperSession(sink, (error) => failures.push(error));
    await session.apply(recordingGate());
    session.push(tone(220, 0.02), KEEPER_SAMPLE_RATE);
    session.push(tone(220, 0.02), KEEPER_SAMPLE_RATE);
    await session.flush();
    expect(session.isWriting).toBe(false);
    expect(failures).toHaveLength(1);
    expect(session.files).toHaveLength(0);

    await session.retry();
    expect(session.isWriting).toBe(true);
    session.push(tone(880, 0.02), KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(session.files.map((file) => file.segmentIndex)).toEqual([1]);
    expect(failures).toHaveLength(1);
  });

  it("coalesces PCM queued behind a slow write into one write", async () => {
    const sink = new MemorySink();
    const slow = deferred();
    const pcmWrites: number[] = [];
    wrapSinkOpen(sink, (stream) => ({
      write: async (bytes, offset) => {
        if (offset !== 0) {
          pcmWrites.push(bytes.byteLength);
          if (pcmWrites.length === 1) {
            await slow.promise;
          }
        }
        await stream.write(bytes, offset);
      },
    }));
    const session = new KeeperSession(sink);
    await session.apply(recordingGate());
    const chunks = Array.from({ length: 50 }, (_, i) =>
      tone(200 + i * 10, 128 / KEEPER_SAMPLE_RATE),
    );
    for (const chunk of chunks) {
      session.push(chunk, KEEPER_SAMPLE_RATE);
    }
    slow.resolve();
    await session.dispose();
    expect(pcmWrites).toEqual([128 * 2, 49 * 128 * 2]);
    expect(session.files[0]?.samplesWritten).toBe(50 * 128);
    const expected = new Uint8Array(50 * 128 * 2);
    chunks.forEach((chunk, i) => {
      expected.set(pcmBytes(chunk), i * 128 * 2);
    });
    expect(sink.files.get(segmentPath(0))?.slice(44)).toEqual(expected);
  });

  it("bounds a stalled PCM backlog and releases retry after a timed-out write", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    const stalled = deferred();
    wrapSinkOpen(sink, (stream, opens) => ({
      write: async (bytes, offset) => {
        if (opens === 1 && offset !== 0) {
          await stalled.promise;
        }
        await stream.write(bytes, offset);
      },
    }));
    const failures: Error[] = [];
    const session = new KeeperSession(sink, (error) => failures.push(error), {
      maxQueuedSamples: 1_000,
      operationTimeoutMs: 10,
    });
    await session.apply(recordingGate());
    session.push(tone(220, 0.01), KEEPER_SAMPLE_RATE);
    expect(session.error).toBeNull();
    session.push(tone(220, 0.01), KEEPER_SAMPLE_RATE);
    await vi.advanceTimersByTimeAsync(10);
    expect(session.error).toBeInstanceOf(KeeperStallError);
    expect(session.error?.message).toBe(KEEPER_STALL_MESSAGE);
    expect(stallDetail(session)).toBe(
      "full-quality recording write timed out after 10ms",
    );
    expect(session.isWriting).toBe(false);
    expect(failures).toHaveLength(1);

    await session.retry();
    expect(session.isWriting).toBe(true);
    session.push(tone(880, 0.01), KEEPER_SAMPLE_RATE);
    session.push(tone(880, 0.01), KEEPER_SAMPLE_RATE);
    session.push(tone(880, 0.01), KEEPER_SAMPLE_RATE);
    expect(session.error?.message).toBe(KEEPER_STALL_MESSAGE);
    expect(stallDetail(session)).toContain("backlog exceeded");
    expect(session.isWriting).toBe(false);
    expect(failures).toHaveLength(2);
    await session.retry();
    expect(session.isWriting).toBe(true);
    const replacement = tone(660, 0.01);
    session.push(replacement, KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(session.files.map((file) => file.segmentIndex)).toEqual([2]);
    expect(session.files[0]?.samplesWritten).toBe(480);
    const replacementWav = sink.files.get(segmentPath(2));
    expect(replacementWav?.slice(44)).toEqual(pcmBytes(replacement));

    stalled.resolve();
    await vi.advanceTimersByTimeAsync(0);
    // The late write from segment 0 cannot advance or rewrite the replacement.
    expect(session.files.map((file) => file.segmentIndex)).toEqual([2]);
    expect(session.files[0]?.samplesWritten).toBe(480);
    expect(sink.files.get(segmentPath(2))).toBe(replacementWav);
  });

  it("times out a never-settling close without advertising the segment", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    const neverClose = deferred();
    const abort = vi.fn();
    wrapSinkOpen(sink, (stream, opens) => ({
      close: async () => {
        if (opens === 2) {
          await neverClose.promise;
        }
        await stream.close();
      },
      abort,
    }));
    const session = new KeeperSession(sink, undefined, {
      operationTimeoutMs: 10,
    });
    const gate = recordingGate();
    await session.apply(gate);
    session.push(tone(220, 0.01), KEEPER_SAMPLE_RATE);
    await session.apply({ ...gate, roomState: "paused", recordingMs: 10 });
    expect(session.files.map((file) => file.segmentIndex)).toEqual([0]);
    await session.apply({ ...gate, recordingMs: 20 });
    session.push(tone(440, 0.01), KEEPER_SAMPLE_RATE);
    const stop = session.apply({
      ...gate,
      roomState: "paused",
      recordingMs: 30,
    });
    await vi.advanceTimersByTimeAsync(20);
    await stop;
    expect(abort).toHaveBeenCalledTimes(1);
    expect(stallDetail(session)).toContain("close timed out");
    expect(session.files.map((file) => file.segmentIndex)).toEqual([0]);

    await session.apply({ ...gate, recordingMs: 40 });
    await session.retry();
    const replacement = tone(880, 0.01);
    session.push(replacement, KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(session.files.map((file) => file.segmentIndex)).toEqual([0, 2]);
    expect(session.files[1]?.samplesWritten).toBe(480);
    const replacementWav = sink.files.get(segmentPath(2));
    expect(replacementWav?.slice(44)).toEqual(pcmBytes(replacement));

    neverClose.resolve();
    await vi.advanceTimersByTimeAsync(0);
    expect(session.files.map((file) => file.segmentIndex)).toEqual([0, 2]);
    expect(session.files[1]?.samplesWritten).toBe(480);
    expect(sink.files.get(segmentPath(2))).toBe(replacementWav);
  });

  it("scales the close deadline with segment size", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    wrapSinkOpen(sink, (stream) => ({
      close: async () => {
        await new Promise((resolve) => setTimeout(resolve, 500));
        await stream.close();
      },
    }));
    // 480 samples = 960 bytes at 1 byte/ms: a 970 ms close deadline.
    const session = new KeeperSession(sink, undefined, {
      operationTimeoutMs: 10,
      closeBytesPerMs: 1,
    });
    await session.apply(recordingGate());
    session.push(tone(220, 0.01), KEEPER_SAMPLE_RATE);
    const stop = session.dispose();
    await vi.advanceTimersByTimeAsync(500);
    await stop;
    expect(session.error).toBeNull();
    expect(session.files.map((file) => file.segmentIndex)).toEqual([0]);
  });

  it("keeps metadata that lands after its commit timed out", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    const slowMetadata = deferred();
    const landed = deferred();
    const staleMetaPath = keeperMetaPath(segmentPath(0));
    const originalWrite = sink.write.bind(sink);
    sink.write = async (path, bytes) => {
      // Only the complete record stalls; the pending record at open lands.
      if (path === staleMetaPath && parseKeeperMeta(bytes)?.complete === true) {
        await slowMetadata.promise;
        await originalWrite(path, bytes);
        landed.resolve();
        return;
      }
      await originalWrite(path, bytes);
    };
    const remove = vi.spyOn(sink, "remove");
    const session = new KeeperSession(sink, undefined, {
      operationTimeoutMs: 10,
    });
    const gate = recordingGate();
    await session.apply(gate);
    session.push(tone(220, 0.01), KEEPER_SAMPLE_RATE);
    const stop = expect(session.dispose()).rejects.toThrow(
      KEEPER_STALL_MESSAGE,
    );
    await vi.advanceTimersByTimeAsync(10);
    await stop;
    expect(stallDetail(session)).toContain("metadata write timed out");
    expect(session.files).toHaveLength(0);

    await session.apply(gate);
    await session.retry();
    session.push(tone(880, 0.01), KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(session.files.map((file) => file.segmentIndex)).toEqual([1]);

    slowMetadata.resolve();
    await landed.promise;
    // The WAV closed before the metadata commit, so the late pair is complete.
    expect(sink.files.has(staleMetaPath)).toBe(true);
    expect(remove).not.toHaveBeenCalled();
    expect(session.files.map((file) => file.segmentIndex)).toEqual([1]);
  });

  it("closes a writable whose open lands after the open deadline", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    const lateOpen = deferred<ByteStream>();
    const lateClose = vi.fn(async () => undefined);
    const originalOpen = sink.open.bind(sink);
    let opens = 0;
    sink.open = async (path) => {
      opens += 1;
      return opens === 1 ? lateOpen.promise : originalOpen(path);
    };
    const session = new KeeperSession(sink, undefined, {
      operationTimeoutMs: 10,
    });
    const apply = expect(session.apply(recordingGate())).rejects.toThrow(
      KEEPER_STALL_MESSAGE,
    );
    await vi.advanceTimersByTimeAsync(10);
    await apply;
    expect(stallDetail(session)).toBe(
      "full-quality recording open timed out after 10ms",
    );

    lateOpen.resolve({ write: async () => undefined, close: lateClose });
    await vi.advanceTimersByTimeAsync(0);
    expect(lateClose).toHaveBeenCalledTimes(1);

    await session.retry();
    session.push(tone(440, 0.01), KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(session.files.map((file) => file.segmentIndex)).toEqual([1]);
  });

  it("closes the writable after an initial header write times out", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    const closes: number[] = [];
    wrapSinkOpen(sink, (stream, opens) => ({
      write: async (bytes, offset) => {
        if (opens === 1) {
          await new Promise(() => undefined);
        }
        await stream.write(bytes, offset);
      },
      close: async () => {
        closes.push(opens);
        await stream.close();
      },
    }));
    const session = new KeeperSession(sink, undefined, {
      operationTimeoutMs: 10,
    });
    const apply = expect(session.apply(recordingGate())).rejects.toThrow(
      KEEPER_STALL_MESSAGE,
    );
    await vi.advanceTimersByTimeAsync(10);
    await apply;
    expect(stallDetail(session)).toBe(
      "full-quality recording header write timed out after 10ms",
    );
    expect(closes).toEqual([1]);

    await session.retry();
    session.push(tone(440, 0.01), KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(session.files.map((file) => file.segmentIndex)).toEqual([1]);
  });

  it("does not advertise a segment whose final header write times out", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    const closes = vi.fn();
    wrapSinkOpen(sink, (stream) => {
      let headers = 0;
      return {
        write: async (bytes, offset) => {
          if (offset === 0 && ++headers === 2) {
            await new Promise(() => undefined);
          }
          await stream.write(bytes, offset);
        },
        close: async () => {
          closes();
          await stream.close();
        },
      };
    });
    const session = new KeeperSession(sink, undefined, {
      operationTimeoutMs: 10,
    });
    await session.apply(recordingGate());
    session.push(tone(220, 0.01), KEEPER_SAMPLE_RATE);
    const stop = session.dispose();
    await vi.advanceTimersByTimeAsync(10);
    await stop;
    expect(stallDetail(session)).toBe(
      "full-quality recording final header write timed out after 10ms",
    );
    expect(session.files).toHaveLength(0);
    expect(closes).toHaveBeenCalledTimes(1);
    // Only the pending record exists, so the segment stays recoverable.
    expect(
      parseKeeperMeta(sink.files.get(keeperMetaPath(segmentPath(0))) ?? null)
        ?.complete,
    ).toBe(false);
  });

  it("fails capture when the pending metadata write stalls and never completes it", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    const metaPath = keeperMetaPath(segmentPath(0));
    const originalWrite = sink.write.bind(sink);
    sink.write = async (path, bytes) => {
      if (path === metaPath) {
        await new Promise(() => undefined);
      }
      await originalWrite(path, bytes);
    };
    const session = new KeeperSession(sink, undefined, {
      operationTimeoutMs: 10,
    });
    await session.apply(recordingGate());
    session.push(tone(220, 0.01), KEEPER_SAMPLE_RATE);
    await vi.advanceTimersByTimeAsync(10);
    expect(stallDetail(session)).toBe(
      "full-quality recording pending metadata write timed out after 10ms",
    );
    await session.dispose();
    expect(session.files).toHaveLength(0);
    expect(sink.files.has(metaPath)).toBe(false);
  });

  it.each([
    ["closes", false],
    ["hangs", true],
  ])(
    "holds dispose while a failed writable %s, up to its deadline",
    async (_label, hangs) => {
      vi.useFakeTimers();
      const sink = new MemorySink();
      const slowClose = deferred();
      let writes = 0;
      wrapSinkOpen(sink, (stream) => ({
        write: async (bytes, offset) => {
          writes += 1;
          if (writes === 2) {
            throw new Error("quota exceeded");
          }
          await stream.write(bytes, offset);
        },
        close: async () => {
          await slowClose.promise;
          await stream.close();
        },
      }));
      const session = new KeeperSession(sink, undefined, {
        operationTimeoutMs: 10,
      });
      await session.apply(recordingGate());
      session.push(tone(220, 0.01), KEEPER_SAMPLE_RATE);
      await session.flush();
      let disposed = false;
      const stop = session.dispose().then(() => {
        disposed = true;
      });
      await vi.advanceTimersByTimeAsync(5);
      expect(disposed).toBe(false);
      if (hangs) {
        await vi.advanceTimersByTimeAsync(5);
      } else {
        slowClose.resolve();
      }
      await stop;
      expect(disposed).toBe(true);
      expect(session.error?.message).toBe("quota exceeded");
    },
  );

  it("times out a stalled segment scan when restoring the cursor", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    sink.nextSegmentIndex = () => new Promise(() => undefined);
    const session = new KeeperSession(sink, undefined, {
      operationTimeoutMs: 10,
    });
    const restore = expect(
      session.restoreCursor(ids.sessionId, 0, ids.participantId),
    ).rejects.toThrow(KEEPER_STALL_MESSAGE);
    await vi.advanceTimersByTimeAsync(10);
    await restore;
  });

  it("keeps later failed PCM out of metadata and resumes at the current offset", async () => {
    const sink = new MemorySink();
    let writes = 0;
    wrapSinkOpen(sink, (stream) => ({
      write: async (bytes, offset) => {
        writes += 1;
        if (writes === 3) {
          throw new Error("late quota failure");
        }
        await stream.write(bytes, offset);
      },
    }));
    const session = new KeeperSession(sink);
    const gate = recordingGate();
    await session.apply(gate);
    session.push(tone(220, 0.02), KEEPER_SAMPLE_RATE);
    await session.flush();
    session.push(tone(440, 0.02), KEEPER_SAMPLE_RATE);
    session.push(tone(880, 0.02), KEEPER_SAMPLE_RATE);
    await session.flush();
    expect(session.error?.message).toBe("late quota failure");
    expect(session.isWriting).toBe(false);
    expect(session.files).toHaveLength(0);
    expect(sink.files.get(segmentPath(0))?.byteLength).toBeGreaterThan(44);

    await session.apply({ ...gate, recordingMs: 12_000 });
    await session.retry();
    session.push(tone(440, 0.02), KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(
      session.files.map((file) => [file.segmentIndex, file.joinOffsetMs]),
    ).toEqual([[1, 12_000]]);
  });

  it("does not open the next take after a failed segment close", async () => {
    const sink = new MemorySink();
    let opens = 0;
    let failClose = true;
    wrapSinkOpen(sink, (stream, openIndex) => {
      opens = openIndex;
      return {
        close: async () => {
          if (failClose) {
            failClose = false;
            throw new Error("close failed");
          }
          await stream.close();
        },
      };
    });
    const session = new KeeperSession(sink);
    const gate = recordingGate();
    await session.apply(gate);
    session.push(tone(220, 0.02), KEEPER_SAMPLE_RATE);
    await session.apply({ ...gate, takeIndex: 1, recordingMs: 4_000 });
    expect(session.error?.message).toBe("close failed");
    expect(session.isWriting).toBe(false);
    expect(opens).toBe(1);

    await session.retry();
    expect(session.isWriting).toBe(true);
    expect(opens).toBe(2);
    session.push(tone(440, 0.02), KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(
      session.files.map((file) => [file.takeIndex, file.segmentIndex]),
    ).toEqual([[1, 0]]);
  });

  it("does not count PCM until its write resolves", async () => {
    const sink = new MemorySink();
    const pending = deferred();
    const queuedWrite = deferred();
    wrapSinkOpen(sink, (stream) => {
      let writes = 0;
      return {
        write: async (bytes, offset) => {
          writes += 1;
          if (writes > 2) {
            queuedWrite.resolve();
            await pending.promise;
          }
          await stream.write(bytes, offset);
        },
      };
    });
    const session = new KeeperSession(sink);
    await session.apply(recordingGate());
    session.push(tone(220, 0.02), KEEPER_SAMPLE_RATE);
    session.push(tone(220, 0.02), KEEPER_SAMPLE_RATE);
    const flush = session.flush();
    await queuedWrite.promise;
    try {
      expect(sink.files.get(segmentPath(0))?.byteLength).toBeGreaterThan(44);
    } finally {
      pending.resolve();
    }
    await flush;
    await session.dispose();
    expect(session.files[0]?.samplesWritten).toBe(1_920);
  });

  it("writes no bytes until recording after consent", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    await session.apply(recordingGate({ roomState: "lobby", takeIndex: -1 }));
    session.push(tone(220, 0.05), KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(sink.files.size).toBe(0);
  });

  it("keeps capturing while the pending metadata write is slow", async () => {
    const sink = new MemorySink();
    const write = sink.write.bind(sink);
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    sink.write = async (path, bytes) => {
      const meta = parseKeeperMeta(bytes);
      if (meta?.complete === false) await gate;
      await write(path, bytes);
    };
    const session = new KeeperSession(sink);
    await session.apply({
      ...ids,
      role: "guest",
      consented: true,
      roomState: "recording",
      takeIndex: 0,
      recordingMs: 0,
      streamAvailable: true,
      muted: false,
    });
    expect(session.isWriting).toBe(true);
    session.push(new Float32Array(480), KEEPER_SAMPLE_RATE);
    await session.flush();
    const wavPath = keeperWavPath({ ...ids, takeIndex: 0, segmentIndex: 0 });
    const disposed = session.dispose();
    release();
    await disposed;
    // The late pending write cannot overwrite the complete record.
    const meta = parseKeeperMeta(sink.files.get(keeperMetaPath(wavPath))!);
    expect(meta).toMatchObject({ complete: true, samplesWritten: 480 });
    const finalizedWav = await sink.read(wavPath);
    expect(meta?.byteLength).toBe(finalizedWav?.byteLength);
    expect(meta?.fileSha256).toBe(await sha256Hex(finalizedWav!));
  });

  it("latches a failed pending metadata write without finalizing", async () => {
    const sink = new MemorySink();
    const write = sink.write.bind(sink);
    sink.write = async (path, bytes) => {
      if (parseKeeperMeta(bytes)?.complete === false) {
        throw new Error("meta quota");
      }
      await write(path, bytes);
    };
    const failures: string[] = [];
    const session = new KeeperSession(sink, (e) => failures.push(e.message));
    await session.apply({
      ...ids,
      role: "guest",
      consented: true,
      roomState: "recording",
      takeIndex: 0,
      recordingMs: 0,
      streamAvailable: true,
      muted: false,
    });
    await session.dispose();
    expect(failures).toEqual(["meta quota"]);
    expect(session.files).toEqual([]);
    const wavPath = keeperWavPath({ ...ids, takeIndex: 0, segmentIndex: 0 });
    expect(sink.files.get(keeperMetaPath(wavPath))).toBeUndefined();
  });

  it("encodes a 48 kHz 16-bit mono WAV for a recording segment", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    await session.apply(recordingGate());
    session.push(tone(220, 0.1), KEEPER_SAMPLE_RATE);
    await session.flush();
    const growing = sink.files.get(segmentPath(0));
    expect(growing?.byteLength).toBeGreaterThan(44);
    const pendingMeta = JSON.parse(
      new TextDecoder().decode(sink.files.get(keeperMetaPath(segmentPath(0)))!),
    ) as { complete: boolean; joinOffsetMs: number };
    expect(pendingMeta).toMatchObject({ complete: false, joinOffsetMs: 0 });
    await session.dispose();
    const wav = sink.files.get(segmentPath(0));
    expect(wav).toBeTruthy();
    const header = parseWavHeader(wav!.buffer);
    expect(header.sampleRate).toBe(48000);
    expect(header.channels).toBe(1);
    expect(header.bitsPerSample).toBe(16);
    expect(session.files[0]?.samplesWritten).toBeGreaterThan(4000);
    const completeMeta = JSON.parse(
      new TextDecoder().decode(sink.files.get(keeperMetaPath(segmentPath(0)))!),
    ) as { complete: boolean };
    expect(completeMeta.complete).toBe(true);
  });

  it("writes zeros for a muted span without shortening the file", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    const live = recordingGate();
    await session.apply(live);
    session.push(tone(440, 0.05), KEEPER_SAMPLE_RATE);
    await session.apply({ ...live, muted: true });
    session.push(tone(440, 0.05), KEEPER_SAMPLE_RATE);
    await session.dispose();
    const wav = sink.files.get(segmentPath(0));
    expect(wav).toBeTruthy();
    const header = parseWavHeader(wav!.buffer);
    const peak = wavPcmToFloat32(wav!.buffer.slice(header.dataOffset), header);
    const half = Math.floor(peak.length / 2);
    const livePeak = Math.max(...peak.subarray(0, half));
    const mutePeak = Math.max(...peak.subarray(half));
    expect(livePeak).toBeGreaterThan(0.5);
    expect(mutePeak).toBe(0);
  });

  it("writes nothing during pause and opens a second segment on resume", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    await session.apply(recordingGate());
    session.push(tone(220, 0.02), KEEPER_SAMPLE_RATE);
    await session.apply(
      recordingGate({ roomState: "paused", recordingMs: 20 }),
    );
    const afterPause = sink.files.size;
    session.push(tone(220, 0.1), KEEPER_SAMPLE_RATE);
    expect(sink.files.size).toBe(afterPause);
    await session.apply(recordingGate({ recordingMs: 20 }));
    session.push(tone(880, 0.02), KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(session.files.map((f) => f.segmentIndex)).toEqual([0, 1]);
    expect(session.files[1]?.joinOffsetMs).toBe(20);
  });

  it("finalizes on mic loss and resumes at the next segment", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    await session.apply(recordingGate());
    session.push(tone(220, 0.02), KEEPER_SAMPLE_RATE);
    await session.apply(
      recordingGate({ streamAvailable: false, recordingMs: 20 }),
    );
    expect(session.isWriting).toBe(false);
    await session.apply(recordingGate({ recordingMs: 40 }));
    session.push(tone(880, 0.02), KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(session.files.map((file) => file.segmentIndex)).toEqual([0, 1]);
    expect(session.files[1]?.joinOffsetMs).toBe(40);
  });

  it("never writes for a producer", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    await session.apply(
      recordingGate({
        participantId: "p_prod",
        role: "producer",
        consented: null,
      }),
    );
    session.push(tone(220, 0.05), KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(sink.files.size).toBe(0);
  });

  it("serializes overlapping apply calls", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    const live = recordingGate();
    const first = session.apply(live);
    const second = session.apply({ ...live, muted: true });
    await Promise.all([first, second]);
    session.push(tone(440, 0.02), KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(session.files).toHaveLength(1);
  });

  it("resumes segment indexes from existing sink files", async () => {
    const sink = new MemorySink();
    const first = new KeeperSession(sink);
    await first.apply(recordingGate());
    first.push(tone(220, 0.02), KEEPER_SAMPLE_RATE);
    await first.dispose();
    const second = new KeeperSession(sink);
    await second.restoreCursor(ids.sessionId, 0, ids.participantId);
    await second.apply(recordingGate({ recordingMs: 20 }));
    second.push(tone(880, 0.02), KEEPER_SAMPLE_RATE);
    await second.dispose();
    expect(second.files.map((f) => f.segmentIndex)).toEqual([1]);
  });

  it("does not collide with an orphaned WAV that has no metadata after reload", async () => {
    const sink = new MemorySink();
    const orphan = new Uint8Array(64).fill(7);
    await sink.write(segmentPath(0), orphan);
    const session = new KeeperSession(sink);
    await session.restoreCursor(ids.sessionId, 0, ids.participantId);
    await session.apply(recordingGate({ recordingMs: 20 }));
    session.push(tone(880, 0.02), KEEPER_SAMPLE_RATE);
    await session.dispose();
    expect(session.files.map((f) => f.segmentIndex)).toEqual([1]);
    expect(sink.files.get(segmentPath(0))).toBe(orphan);
    expect(sink.files.has(keeperMetaPath(segmentPath(0)))).toBe(false);
  });
});

describe("KeeperSession clipping", () => {
  const hot = (n: number, at: number, total: number) => {
    const out = new Float32Array(total);
    out.fill(0.9, at, at + n);
    return out;
  };
  const rate = KEEPER_SAMPLE_RATE;

  async function complete(sink: MemorySink, segment = 0) {
    const bytes = await sink.read(keeperMetaPath(segmentPath(segment)));
    return JSON.parse(new TextDecoder().decode(bytes ?? new Uint8Array()));
  }

  it("offsets a hit by samples already committed and queued", async () => {
    const sink = new MemorySink();
    const events: KeeperClipEvent[] = [];
    const session = new KeeperSession(sink, undefined, {
      onClipping: (e) => events.push(e),
    });
    await session.apply(recordingGate());
    session.push(new Float32Array(rate).fill(0.1), rate);
    await session.flush();
    session.push(new Float32Array(rate).fill(0.1), rate);
    session.push(hot(480, 0, 480), rate);
    await session.dispose();
    const meta = await complete(sink);
    expect(meta.clippingRegions).toEqual([{ startMs: 2000, endMs: 2010 }]);
    expect(events[0]).toMatchObject({
      takeIndex: 0,
      segmentIndex: 0,
      regions: [{ startMs: 2000, endMs: 2010 }],
    });
  });

  it("re-emits while a hot run extends the open region", async () => {
    const sink = new MemorySink();
    const events: KeeperClipEvent[] = [];
    const session = new KeeperSession(sink, undefined, {
      onClipping: (e) => events.push(e),
    });
    await session.apply(recordingGate());
    session.push(hot(480, 0, 480), rate);
    session.push(hot(rate / 2, 0, rate / 2), rate);
    expect(events.at(-1)?.regions).toEqual([{ startMs: 0, endMs: 510 }]);
    await session.dispose();
  });

  it("writes clippingTruncated when the tracker hit the cap", async () => {
    const spy = vi
      .spyOn(ClipRegionTracker.prototype, "truncated", "get")
      .mockReturnValue(true);
    try {
      const sink = new MemorySink();
      const session = new KeeperSession(sink);
      await session.apply(recordingGate());
      session.push(hot(480, 0, 480), rate);
      await session.dispose();
      expect((await complete(sink)).clippingTruncated).toBe(true);
    } finally {
      spy.mockRestore();
    }
  });

  it("starts each segment with a clean tracker", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    const gate = recordingGate();
    await session.apply(gate);
    session.push(hot(480, 0, 480), rate);
    await session.apply({ ...gate, roomState: "paused" });
    await session.apply({ ...gate, recordingMs: 5000 });
    session.push(new Float32Array(480).fill(0.1), rate);
    await session.dispose();
    expect((await complete(sink, 0)).clippingRegions).toHaveLength(1);
    expect((await complete(sink, 1)).clippingRegions).toEqual([]);
  });

  it("records nothing while muted", async () => {
    const sink = new MemorySink();
    const events: KeeperClipEvent[] = [];
    const session = new KeeperSession(sink, undefined, {
      onClipping: (e) => events.push(e),
    });
    await session.apply(recordingGate({ muted: true }));
    session.push(hot(480, 0, 480), rate);
    await session.dispose();
    expect((await complete(sink)).clippingRegions).toEqual([]);
    expect(events.every((e) => e.regions.length === 0)).toBe(true);
  });
});

describe("KeeperSession pause cutoff truncation", () => {
  const rate = KEEPER_SAMPLE_RATE;
  const hot = (n: number, at: number, total: number) => {
    const out = new Float32Array(total);
    out.fill(0.9, at, at + n);
    return out;
  };

  it("truncates overrun WAV bytes, header, metadata, hash, and clipping regions on late pause", async () => {
    const sink = new MemorySink();
    const events: KeeperClipEvent[] = [];
    const session = new KeeperSession(sink, undefined, {
      onClipping: (e) => events.push(e),
    });
    await session.apply(recordingGate({ recordingMs: 100 }));
    // Push 2000 ms of audio in separate frames (100 ms..2100 ms in take time) with hot bursts at 150 ms and 1500 ms (segment-relative).
    session.push(new Float32Array(Math.round(rate * 0.15)).fill(0.1), rate);
    session.push(hot(480, 0, 480), rate);
    session.push(new Float32Array(Math.round(rate * 1.34)).fill(0.1), rate);
    session.push(hot(480, 0, 480), rate);
    session.push(new Float32Array(Math.round(rate * 0.49)).fill(0.1), rate);
    await session.flush();
    // Late pause at take clock 450 ms -> keep 350 ms (16_800 samples).
    await session.apply(
      recordingGate({
        roomState: "paused",
        recordingMs: 450,
        pauseCutoffMs: 450,
      }),
    );

    const expectedSamples = Math.round((350 * rate) / 1000);
    const expectedByteLength = 44 + expectedSamples * 2;
    const wav = sink.files.get(segmentPath(0))!;
    expect(wav.byteLength).toBe(expectedByteLength);
    const header = parseWavHeader(wav.buffer);
    expect(header.dataSize).toBe(expectedSamples * 2);

    const metaBytes = await sink.read(keeperMetaPath(segmentPath(0)));
    const meta = parseKeeperMeta(metaBytes)!;
    expect(meta.complete).toBe(true);
    expect(meta.samplesWritten).toBe(expectedSamples);
    expect(meta.byteLength).toBe(expectedByteLength);
    expect(meta.fileSha256).toBe(await sha256Hex(wav));
    expect(meta.clippingRegions).toEqual([{ startMs: 150, endMs: 160 }]);
    expect(events.at(-1)?.regions).toEqual([{ startMs: 150, endMs: 160 }]);
    expect(session.files[0]?.samplesWritten).toBe(expectedSamples);
  });

  it("keeps all samples when samplesWritten is within pauseCutoffMs", async () => {
    const sink = new MemorySink();
    const session = new KeeperSession(sink);
    await session.apply(recordingGate({ recordingMs: 0 }));
    session.push(tone(440, 0.2), rate);
    await session.flush();
    await session.apply(
      recordingGate({
        roomState: "paused",
        recordingMs: 500,
        pauseCutoffMs: 500,
      }),
    );
    const expectedSamples = Math.round(rate * 0.2);
    const wav = sink.files.get(segmentPath(0))!;
    expect(wav.byteLength).toBe(44 + expectedSamples * 2);
    expect(session.files[0]?.samplesWritten).toBe(expectedSamples);
  });

  it("discards a segment opened at or after pauseCutoffMs and reuses its index", async () => {
    const sink = new MemorySink();
    const events: KeeperClipEvent[] = [];
    const session = new KeeperSession(sink, undefined, {
      onClipping: (e) => events.push(e),
    });
    await session.apply(recordingGate({ recordingMs: 500 }));
    session.push(hot(rate * 0.1, 0, rate * 0.1), rate);
    await session.flush();
    await session.apply(
      recordingGate({
        roomState: "paused",
        recordingMs: 400,
        pauseCutoffMs: 400,
      }),
    );
    expect(sink.files.has(segmentPath(0))).toBe(false);
    expect(sink.files.has(keeperMetaPath(segmentPath(0)))).toBe(false);
    expect(session.segmentsOpened(0)).toBe(0);
    expect(events.at(-1)?.regions).toEqual([]);

    await session.apply(recordingGate({ recordingMs: 400 }));
    session.push(tone(440, 0.1), rate);
    await session.dispose();
    expect(session.files.map((f) => f.segmentIndex)).toEqual([0]);
    expect(session.files[0]?.joinOffsetMs).toBe(400);
  });

  it("truncates cleanly when sink.rewriteHeader is absent", async () => {
    const backing = new MemorySink();
    const sink = {
      write: backing.write.bind(backing),
      read: backing.read.bind(backing),
      remove: backing.remove.bind(backing),
      open: backing.open.bind(backing),
      nextSegmentIndex: backing.nextSegmentIndex.bind(backing),
    };
    const session = new KeeperSession(sink);
    await session.apply(recordingGate({ recordingMs: 0 }));
    session.push(tone(440, 0.4), rate);
    await session.flush();
    await session.apply(
      recordingGate({
        roomState: "paused",
        recordingMs: 150,
        pauseCutoffMs: 150,
      }),
    );
    const expectedSamples = Math.round((150 * rate) / 1000);
    const wav = backing.files.get(segmentPath(0))!;
    expect(wav.byteLength).toBe(44 + expectedSamples * 2);
    expect(parseWavHeader(wav.buffer).dataSize).toBe(expectedSamples * 2);
    expect(session.files[0]?.samplesWritten).toBe(expectedSamples);
    expect(session.files[0]?.fileSha256).toBe(await sha256Hex(wav));
  });

  it("closes the stream before it truncates the WAV on a late pause", async () => {
    const sink = new MemorySink();
    const events: string[] = [];
    wrapSinkOpen(sink, (stream) => ({
      async close() {
        events.push("close:start");
        await Promise.resolve();
        await stream.close();
        events.push("close:end");
      },
    }));
    const original = sink.rewriteHeader?.bind(sink);
    sink.rewriteHeader = async (...args) => {
      events.push("rewriteHeader");
      await original?.(...args);
    };
    const session = new KeeperSession(sink);
    await session.apply(recordingGate({ recordingMs: 0 }));
    session.push(tone(440, 0.4), rate);
    await session.flush();
    await session.apply(
      recordingGate({
        roomState: "paused",
        recordingMs: 150,
        pauseCutoffMs: 150,
      }),
    );
    expect(events).toEqual(["close:start", "close:end", "rewriteHeader"]);
  });

  it("never truncates when closing the stream fails", async () => {
    const sink = new MemorySink();
    wrapSinkOpen(sink, () => ({
      async close() {
        throw new Error("close failed");
      },
    }));
    const rewriteHeader = vi.fn(async () => undefined);
    sink.rewriteHeader = rewriteHeader;
    const session = new KeeperSession(sink);
    await session.apply(recordingGate({ recordingMs: 0 }));
    session.push(tone(440, 0.4), rate);
    await session.flush();
    await session.apply(
      recordingGate({
        roomState: "paused",
        recordingMs: 150,
        pauseCutoffMs: 150,
      }),
    );
    expect(session.error).not.toBeNull();
    expect(rewriteHeader).not.toHaveBeenCalled();
  });

  it("fails without writing complete metadata if rewriteHeader throws", async () => {
    const sink = new MemorySink();
    sink.rewriteHeader = async () => {
      throw new Error("truncate failed");
    };
    const failures: Error[] = [];
    const session = new KeeperSession(sink, (e) => failures.push(e));
    await session.apply(recordingGate({ recordingMs: 0 }));
    session.push(tone(440, 0.4), rate);
    await session.flush();
    await session.apply(
      recordingGate({
        roomState: "paused",
        recordingMs: 150,
        pauseCutoffMs: 150,
      }),
    );
    expect(session.error?.message).toBe("truncate failed");
    expect(failures).toHaveLength(1);
    const meta = parseKeeperMeta(
      await sink.read(keeperMetaPath(segmentPath(0))),
    );
    expect(meta?.complete).toBe(false);
    expect(session.files).toEqual([]);
  });

  it("stamps joinOffsetMs from the first pushed samples rather than stale gate open time", async () => {
    const sink = new MemorySink();
    const clippingEvents: Array<{ joinOffsetMs: number }> = [];
    const session = new KeeperSession(sink, undefined, {
      onClipping: (event) =>
        clippingEvents.push({ joinOffsetMs: event.joinOffsetMs }),
    });
    await session.apply(recordingGate({ recordingMs: 0 }));
    session.push(new Float32Array(480).fill(0.95), KEEPER_SAMPLE_RATE, 5_000);
    await session.flush();
    const pendingMeta = parseKeeperMeta(
      await sink.read(keeperMetaPath(segmentPath(0))),
    );
    expect(pendingMeta?.joinOffsetMs).toBe(5_000);

    // Subsequent pushes later in the same segment must not shift joinOffsetMs again.
    session.push(tone(440, 0.1), KEEPER_SAMPLE_RATE, 7_500);
    await session.dispose();
    expect(session.files[0]?.joinOffsetMs).toBe(5_000);
    expect(clippingEvents.at(-1)?.joinOffsetMs).toBe(5_000);
  });
});
