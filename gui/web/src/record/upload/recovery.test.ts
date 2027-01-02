import { Blob as NodeBlob } from "node:buffer";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { parseWavHeader, pcmWavHeader } from "../../audio/wavHeader";
import { keeperMetaBytes, seedPendingKeeper } from "../../test/keepers";
import { KEEPER_SAMPLE_RATE } from "../keeper/pcm";
import { keeperReclaimHeld } from "../keeper/reclaim";
import { KeeperSession } from "../keeper/session";
import {
  type ByteSink,
  keeperMetaPath,
  keeperWavPath,
  MemorySink,
  ORPHAN_KEEPER_RETENTION_MS,
  pruneExpiredKeeperWavs,
  roomToneWavPath,
} from "../keeper/store";
import { KEEPER_ALL_RECLAIMED_COPY } from "../types";
import {
  downloadLocalKeeper,
  downloadLocalKeepers,
  downloadOriginKeepers,
  inspectKeeperRecovery,
  playableWavBlob,
  RECOVERY_RECLAIM_GRACE_MS,
  recoverKeeperSegment,
  recoverLocalKeepers,
  scanAllOriginKeepers,
  scanLocalTakes,
} from "./recovery";

beforeEach(() => vi.stubGlobal("Blob", NodeBlob));

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("downloadLocalKeepers", () => {
  it("excludes expired pruned segments while exporting a retained partial", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("URL", {
      createObjectURL: vi.fn(() => "blob:keeper"),
      revokeObjectURL: vi.fn(),
    });
    const filenames: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      filenames.push(this.download);
    });
    const sink = new MemorySink();
    const ids = { sessionId: "room1", takeIndex: 0, participantId: "p_guest" };
    const old = keeperWavPath({ ...ids, segmentIndex: 0 });
    await sink.write(old, new Uint8Array([1]));
    await seedPendingKeeper(sink, { ...ids, segmentIndex: 1 });
    sink.modified.set(old, Date.now() - ORPHAN_KEEPER_RETENTION_MS - 1);
    await pruneExpiredKeeperWavs(sink, () => true);
    const readBlob = vi.spyOn(sink, "readBlob");
    expect(await inspectKeeperRecovery(sink, old)).toEqual({ kind: "pruned" });
    expect(await inspectKeeperRecovery(sink, old)).toEqual({ kind: "pruned" });
    expect(readBlob).toHaveBeenCalledTimes(1);
    await expect(
      downloadLocalKeepers(sink, "room1", "p_guest", 0),
    ).rejects.toThrow(
      "Downloaded 1 full-quality recording; 1 segment expired after seven days",
    );
    expect(filenames).toEqual(["full-quality-recordings-p_guest.zip"]);
    await vi.runAllTimersAsync();
  });

  it("does not call a mixed reclaimed and expired take fully landed", async () => {
    const sink = new MemorySink();
    const ids = { sessionId: "room1", takeIndex: 0, participantId: "p_guest" };
    const old = keeperWavPath({ ...ids, segmentIndex: 0 });
    const landed = keeperWavPath({ ...ids, segmentIndex: 1 });
    await sink.write(old, new Uint8Array([1]));
    sink.modified.set(old, Date.now() - ORPHAN_KEEPER_RETENTION_MS - 1);
    await sink.write(
      keeperMetaPath(landed),
      keeperMetaBytes({ ...ids, segmentIndex: 1 }, true),
    );
    await pruneExpiredKeeperWavs(sink, () => true);
    await expect(
      downloadLocalKeepers(sink, "room1", "p_guest", 0),
    ).rejects.toThrow(
      "1 segment of your full-quality recording expired after seven days",
    );
  });
  it.each(["p_host", "p_guest"])(
    "exports every retained take and segment for %s, labeling partials, without deleting OPFS",
    async (participantId) => {
      vi.useFakeTimers();
      const urls: string[] = [];
      const blobs: Blob[] = [];
      const revokeObjectURL = vi.fn();
      const NativeURL = URL;
      class DownloadURL extends NativeURL {
        static createObjectURL(blob: Blob) {
          const url = `blob:keeper-${urls.length}`;
          urls.push(url);
          blobs.push(blob);
          return url;
        }
        static revokeObjectURL = revokeObjectURL;
      }
      vi.stubGlobal("URL", DownloadURL);
      const filenames: string[] = [];
      vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
        function (this: HTMLAnchorElement) {
          filenames.push(this.download);
        },
      );
      const sink = new MemorySink();
      const paths = [
        [0, 0],
        [0, 1],
        [1, 0],
      ] as const;
      for (const [takeIndex, segmentIndex] of paths) {
        const ids = {
          sessionId: "room1",
          participantId,
          takeIndex,
          segmentIndex,
        };
        const wavPath = await seedPendingKeeper(sink, ids);
        if (!(takeIndex === 0 && segmentIndex === 1))
          await sink.write(keeperMetaPath(wavPath), keeperMetaBytes(ids));
      }
      const remove = vi.spyOn(sink, "remove");
      await downloadLocalKeepers(sink, "room1", participantId, 1);
      expect(filenames).toEqual([
        `full-quality-recordings-${participantId}.zip`,
      ]);
      expect(blobs[0]?.type).toBe("application/zip");
      const archive = new TextDecoder("latin1").decode(
        await blobs[0]!.arrayBuffer(),
      );
      for (const name of [
        "full-quality-take-1-segment-1.wav",
        "full-quality-take-1-segment-2-partial.wav",
        "full-quality-take-2-segment-1.wav",
      ]) {
        expect(archive).toContain(name);
      }
      expect(archive).not.toContain("full-quality-take-1-segment-2.wav");
      expect(remove).not.toHaveBeenCalled();
      await vi.runAllTimersAsync();
      expect(revokeObjectURL).toHaveBeenCalledTimes(1);
    },
  );

  it("adds the room-tone bed to the archive when the browser holds it, and not otherwise", async () => {
    vi.useFakeTimers();
    const blobs: Blob[] = [];
    const NativeURL = URL;
    class DownloadURL extends NativeURL {
      static createObjectURL(blob: Blob) {
        blobs.push(blob);
        return `blob:keeper-${blobs.length}`;
      }
      static revokeObjectURL = vi.fn();
    }
    vi.stubGlobal("URL", DownloadURL);
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const sink = new MemorySink();
    const ids = { sessionId: "room1", takeIndex: 0, participantId: "p_guest" };
    await seedPendingKeeper(sink, ids);

    await downloadLocalKeepers(sink, "room1", "p_guest", 0);
    await sink.write(roomToneWavPath("room1", "p_guest"), new Uint8Array([2]));
    await downloadLocalKeepers(sink, "room1", "p_guest", 0);

    const text = async (blob: Blob | undefined) =>
      new TextDecoder("latin1").decode(await blob!.arrayBuffer());
    expect(await text(blobs[0])).not.toContain("room-tone.wav");
    expect(await text(blobs[1])).toContain("room-tone.wav");
    expect(await text(blobs[1])).toContain(
      "full-quality-take-1-segment-1-partial.wav",
    );
    await vi.runAllTimersAsync();
  });

  it("leaves out an unreadable room-tone bed rather than failing the recordings", async () => {
    vi.useFakeTimers();
    const blobs: Blob[] = [];
    const NativeURL = URL;
    class DownloadURL extends NativeURL {
      static createObjectURL(blob: Blob) {
        blobs.push(blob);
        return "blob:keeper";
      }
      static revokeObjectURL = vi.fn();
    }
    vi.stubGlobal("URL", DownloadURL);
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const sink = new MemorySink();
    const ids = { sessionId: "room1", takeIndex: 0, participantId: "p_guest" };
    await seedPendingKeeper(sink, ids);
    const bed = roomToneWavPath("room1", "p_guest");
    await sink.write(bed, new Uint8Array([2]));
    const readBlob = sink.readBlob.bind(sink);
    vi.spyOn(sink, "readBlob").mockImplementation(async (path: string) => {
      if (path === bed) throw new Error("NotReadableError");
      return readBlob(path);
    });

    await downloadLocalKeepers(sink, "room1", "p_guest", 0);

    const text = new TextDecoder("latin1").decode(
      await blobs[0]!.arrayBuffer(),
    );
    expect(text).toContain("full-quality-take-1-segment-1-partial.wav");
    expect(text).not.toContain("room-tone.wav");
    await vi.runAllTimersAsync();
  });

  describe("a room-tone bed that fails after it was opened", () => {
    async function archiveWithBed(bedBehavior: {
      stream: () => ReadableStream<Uint8Array>;
      arrayBuffer: () => Promise<ArrayBuffer>;
    }) {
      vi.useFakeTimers();
      const blobs: Blob[] = [];
      const NativeURL = URL;
      class DownloadURL extends NativeURL {
        static createObjectURL(blob: Blob) {
          blobs.push(blob);
          return "blob:keeper";
        }
        static revokeObjectURL = vi.fn();
      }
      vi.stubGlobal("URL", DownloadURL);
      vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
        () => {},
      );
      const sink = new MemorySink();
      const ids = {
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_guest",
      };
      await seedPendingKeeper(sink, ids);
      const bedPath = roomToneWavPath("room1", "p_guest");
      const bed = {
        size: 1,
        type: "audio/wav",
        stream: vi.fn(bedBehavior.stream),
        arrayBuffer: vi.fn(bedBehavior.arrayBuffer),
      };
      const readBlob = sink.readBlob.bind(sink);
      vi.spyOn(sink, "readBlob").mockImplementation(async (path: string) =>
        path === bedPath ? (bed as unknown as Blob) : readBlob(path),
      );

      await downloadLocalKeepers(sink, "room1", "p_guest", 0);

      const text = new TextDecoder("latin1").decode(
        await blobs[0]!.arrayBuffer(),
      );
      await vi.runAllTimersAsync();
      return { bed, text };
    }

    const failingStream = () =>
      new ReadableStream<Uint8Array>({
        pull(controller) {
          controller.error(new TypeError("network error"));
        },
      });

    it("drops a room-tone bed whose read fails mid-stream", async () => {
      const { text } = await archiveWithBed({
        stream: failingStream,
        arrayBuffer: () => Promise.reject(new TypeError("network error")),
      });

      expect(text).toContain("full-quality-take-1-segment-1-partial.wav");
      expect(text).not.toContain("room-tone.wav");
    });

    it("drops a room-tone bed that reads as zero bytes", async () => {
      const { text } = await archiveWithBed({
        stream: failingStream,
        arrayBuffer: async () => new ArrayBuffer(0),
      });

      expect(text).toContain("full-quality-take-1-segment-1-partial.wav");
      expect(text).not.toContain("room-tone.wav");
    });

    it("keeps a bed that reads once, and never reads it again", async () => {
      const { bed, text } = await archiveWithBed({
        stream: failingStream,
        arrayBuffer: async () => new Uint8Array([2]).buffer,
      });

      expect(text).toContain("room-tone.wav");
      expect(bed.stream).not.toHaveBeenCalled();
      expect(bed.arrayBuffer).toHaveBeenCalledTimes(1);
    });
  });

  it("does not call a room-tone bed alone a full-quality recording", async () => {
    const sink = new MemorySink();
    await sink.write(roomToneWavPath("room1", "p_guest"), new Uint8Array([2]));
    await expect(
      downloadLocalKeepers(sink, "room1", "p_guest", 0),
    ).rejects.toThrow("No full-quality recording is available");
  });

  it("reports a missing local copy rather than silently succeeding", async () => {
    await expect(
      downloadLocalKeepers(new MemorySink(), "room1", "p_guest", 0),
    ).rejects.toThrow("No full-quality recording is available");
  });

  it("exports surviving sparse segments before reporting missing copies", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("URL", {
      createObjectURL: vi.fn(() => "blob:keeper"),
      revokeObjectURL: vi.fn(),
    });
    const filenames: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      filenames.push(this.download);
    });
    const sink = new MemorySink();
    for (const [takeIndex, segmentIndex] of [
      [0, 0],
      [0, 2],
      [1, 0],
    ] as const) {
      await seedPendingKeeper(sink, {
        sessionId: "room1",
        participantId: "p_guest",
        takeIndex,
        segmentIndex,
      });
    }
    await expect(
      downloadLocalKeepers(sink, "room1", "p_guest", 1),
    ).rejects.toThrow(
      "Downloaded 3 full-quality recordings; 1 missing segment",
    );
    expect(filenames).toEqual(["full-quality-recordings-p_guest.zip"]);
    await vi.runAllTimersAsync();
  });

  it("uses singular copy and plural segments in the partial-export message", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("URL", {
      createObjectURL: vi.fn(() => "blob:keeper"),
      revokeObjectURL: vi.fn(),
    });
    const filenames: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      filenames.push(this.download);
    });
    const sink = new MemorySink();
    await seedPendingKeeper(sink, {
      sessionId: "room1",
      participantId: "p_guest",
      takeIndex: 0,
      segmentIndex: 2,
    });
    await expect(
      downloadLocalKeepers(sink, "room1", "p_guest", 0),
    ).rejects.toThrow(
      "Downloaded 1 full-quality recording; 2 missing segments",
    );
    expect(filenames).toEqual(["full-quality-recordings-p_guest.zip"]);
    await vi.runAllTimersAsync();
  });

  function stubDownloads(): string[] {
    vi.stubGlobal("URL", {
      createObjectURL: vi.fn(() => "blob:keeper"),
      revokeObjectURL: vi.fn(),
    });
    const filenames: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      filenames.push(this.download);
    });
    return filenames;
  }

  async function seedSegment(
    sink: MemorySink,
    segmentIndex: number,
    { wav, meta }: { wav: boolean; meta: boolean },
  ): Promise<string> {
    const path = keeperWavPath({
      sessionId: "room1",
      participantId: "p_guest",
      takeIndex: 0,
      segmentIndex,
    });
    if (wav)
      await seedPendingKeeper(sink, {
        sessionId: "room1",
        participantId: "p_guest",
        takeIndex: 0,
        segmentIndex,
      });
    if (meta) {
      await sink.write(
        keeperMetaPath(path),
        keeperMetaBytes({
          sessionId: "room1",
          participantId: "p_guest",
          takeIndex: 0,
          segmentIndex,
        }),
      );
    }
    return path;
  }

  it("skips reclaimed segments instead of reporting them missing", async () => {
    vi.useFakeTimers();
    const filenames = stubDownloads();
    const sink = new MemorySink();
    await seedSegment(sink, 0, { wav: false, meta: true });
    await seedSegment(sink, 1, { wav: false, meta: true });
    await seedSegment(sink, 2, { wav: true, meta: false });
    await expect(
      downloadLocalKeepers(sink, "room1", "p_guest", 0),
    ).resolves.toBeUndefined();
    expect(filenames).toEqual(["full-quality-recordings-p_guest.zip"]);
    await vi.runAllTimersAsync();
  });

  it("explains when every segment was reclaimed after landing", async () => {
    vi.useFakeTimers();
    const filenames = stubDownloads();
    const sink = new MemorySink();
    await seedSegment(sink, 0, { wav: false, meta: true });
    await expect(
      downloadLocalKeepers(sink, "room1", "p_guest", 0),
    ).rejects.toThrow(KEEPER_ALL_RECLAIMED_COPY);
    expect(filenames).toEqual([]);
    await vi.runAllTimersAsync();
  });

  it("holds keeper reclaim through the download grace window", async () => {
    vi.useFakeTimers();
    stubDownloads();
    const sink = new MemorySink();
    await seedSegment(sink, 0, { wav: true, meta: true });
    await downloadLocalKeepers(sink, "room1", "p_guest", 0);
    expect(keeperReclaimHeld(sink)).toBe(true);
    await vi.advanceTimersByTimeAsync(RECOVERY_RECLAIM_GRACE_MS - 1);
    expect(keeperReclaimHeld(sink)).toBe(true);
    await vi.advanceTimersByTimeAsync(1);
    expect(keeperReclaimHeld(sink)).toBe(false);
  });

  it("downloads a native OPFS File without reading its bytes", async () => {
    vi.useFakeTimers();
    const ids = {
      sessionId: "room1",
      takeIndex: 0,
      participantId: "p_guest",
      segmentIndex: 0,
    };
    const path = keeperWavPath(ids);
    const file = new File(
      [new Uint8Array(pcmWavHeader(8)), new Uint8Array(8)],
      "keeper.wav",
      {
        type: "audio/wav",
      },
    );
    const createObjectURL = vi.fn(() => "blob:keeper");
    vi.stubGlobal("URL", {
      createObjectURL,
      revokeObjectURL: vi.fn(),
    });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
      () => undefined,
    );
    const read = vi.fn(async (file: string) => {
      if (file !== keeperMetaPath(path))
        throw new Error("WAV bytes should not be read");
      return keeperMetaBytes(ids);
    });
    const sink = {
      read,
      readBlob: async () => file,
    } as unknown as ByteSink;
    expect(await downloadLocalKeeper(sink, path, "keeper.wav")).toBe(true);
    expect(createObjectURL).toHaveBeenCalledWith(file);
    expect(read).not.toHaveBeenCalledWith(path);
    await vi.runAllTimersAsync();
  });
});

const META = {
  sessionId: "room1",
  participantId: "p_guest",
  takeIndex: 2,
  segmentIndex: 3,
  sampleRate: 48_000,
  joinOffsetMs: 1250,
  samplesWritten: 0,
  complete: false,
};

async function writeRawMeta(
  sink: ByteSink,
  wavPath: string,
  meta: Record<string, unknown>,
): Promise<void> {
  await sink.write(
    keeperMetaPath(wavPath),
    new TextEncoder().encode(JSON.stringify(meta)),
  );
}

function wavBytes(declared: number, pcm: number[]): Uint8Array {
  const wav = new Uint8Array(44 + pcm.length);
  wav.set(pcmWavHeader(declared), 0);
  wav.set(pcm, 44);
  return wav;
}

async function inspectAndRecover(sink: ByteSink, wavPath: string) {
  const status = await inspectKeeperRecovery(sink, wavPath);
  if (status.kind !== "recoverable") {
    throw new Error(`expected recoverable, got ${status.kind}`);
  }
  await recoverKeeperSegment(sink, wavPath, status.plan);
  return status.plan;
}

/** A sink with neither readBlob nor rewriteHeader (full-read fallback). */
function plainSink(inner: MemorySink): ByteSink {
  return {
    write: (p, b) => inner.write(p, b),
    read: (p) => inner.read(p),
    remove: (p) => inner.remove(p),
    open: (p) => inner.open(p),
    nextSegmentIndex: (s, t, p) => inner.nextSegmentIndex(s, t, p),
  };
}

describe("keeper recovery", () => {
  const path = keeperWavPath({
    sessionId: "room1",
    participantId: "p_guest",
    takeIndex: 2,
    segmentIndex: 3,
  });

  it("restores a new capture cursor after a readable interrupted segment", async () => {
    const sink = new MemorySink();
    const first = new KeeperSession(sink);
    const gate = {
      sessionId: "room1",
      participantId: "p_guest",
      role: "guest" as const,
      consented: true as const,
      roomState: "recording" as const,
      takeIndex: 2,
      recordingMs: 1250,
      streamAvailable: true,
      muted: false,
    };
    await first.apply(gate);
    first.push(new Float32Array([0.25, -0.25]), KEEPER_SAMPLE_RATE);
    await first.flush();
    // Simulate a tab crash: the first session never finalizes its open WAV.
    const interrupted = keeperWavPath({ ...gate, segmentIndex: 0 });
    const retainedPcm = (await sink.read(interrupted))!.slice(44);
    const restored = new KeeperSession(sink);
    await restored.restoreCursor("room1", 2, "p_guest");
    await inspectAndRecover(sink, interrupted);
    expect(Array.from((await sink.read(interrupted))!.slice(44))).toEqual(
      Array.from(retainedPcm),
    );
    await restored.apply({ ...gate, recordingMs: 2250 });
    restored.push(new Float32Array([0.25, -0.25]), KEEPER_SAMPLE_RATE);
    await restored.dispose();
    expect(restored.files[0]?.segmentIndex).toBe(1);
    expect((await sink.read(interrupted))!.length).toBe(
      44 + retainedPcm.length,
    );
  });

  it("recovers readable pending PCM while preserving the recorded join offset", async () => {
    const sink = new MemorySink();
    const pcm = [1, 0, 2, 0, 3, 0, 4, 0];
    await sink.write(path, wavBytes(0, pcm));
    await writeRawMeta(sink, path, META);
    const read = vi.spyOn(sink, "read");
    const plan = await inspectAndRecover(sink, path);
    expect(plan).toMatchObject({ pcmBytes: 8, trimmedBytes: 0 });
    // Recovery reads the patched WAV to fingerprint the finalized bytes.
    expect(read.mock.calls.map(([p]) => p)).toContain(path);
    const wav = await sink.read(path);
    expect(parseWavHeader(wav!.buffer).dataSize).toBe(pcm.length);
    expect(Array.from(wav!.subarray(44))).toEqual(pcm);
    const meta = JSON.parse(
      new TextDecoder().decode((await sink.read(keeperMetaPath(path)))!),
    ) as { joinOffsetMs: number; samplesWritten: number; complete: boolean };
    expect(meta).toMatchObject({
      joinOffsetMs: 1250,
      samplesWritten: 4,
      complete: true,
    });
    expect(await inspectKeeperRecovery(sink, path)).toEqual({
      kind: "complete",
      samplesWritten: 4,
      joinOffsetMs: 1250,
    });
  });

  it("falls back to a full rewrite on sinks without header patching", async () => {
    const inner = new MemorySink();
    const sink = plainSink(inner);
    await sink.write(path, wavBytes(0, [1, 0, 2, 0, 9]));
    await writeRawMeta(sink, path, META);
    const plan = await inspectAndRecover(sink, path);
    expect(plan).toMatchObject({ pcmBytes: 4, trimmedBytes: 1 });
    const wav = (await sink.read(path))!;
    expect(wav.length).toBe(48);
    expect(parseWavHeader(wav.buffer).dataSize).toBe(4);
  });

  it("refuses a fallback rewrite when the WAV shrank after inspection", async () => {
    const inner = new MemorySink();
    const sink = plainSink(inner);
    await sink.write(path, wavBytes(0, [1, 0, 2, 0]));
    await writeRawMeta(sink, path, META);
    const status = await inspectKeeperRecovery(sink, path);
    if (status.kind !== "recoverable") throw new Error("expected recoverable");
    await sink.write(path, wavBytes(0, [1, 0]));
    await expect(recoverKeeperSegment(sink, path, status.plan)).rejects.toThrow(
      /changed during recovery/,
    );
  });

  it("does not probe a pending WAV while capture may still be writing it", async () => {
    const sink = new MemorySink();
    await sink.write(path, wavBytes(0, [1, 0]));
    await writeRawMeta(sink, path, META);
    const readBlob = vi.spyOn(sink, "readBlob");
    const read = vi.spyOn(sink, "read");
    expect(
      await inspectKeeperRecovery(sink, path, { inspectPending: false }),
    ).toEqual({ kind: "pending" });
    expect(readBlob).not.toHaveBeenCalled();
    expect(read.mock.calls.map(([p]) => p)).toEqual([keeperMetaPath(path)]);
  });

  it("retains closed WAV bytes with absent completion without automatic recovery", async () => {
    const sink = new MemorySink();
    const wav = wavBytes(4, [1, 0, 2, 0]);
    await sink.write(path, wav);
    const { complete: _omit, ...retired } = { ...META, samplesWritten: 2 };
    await writeRawMeta(sink, path, retired);
    expect(await inspectKeeperRecovery(sink, path)).toEqual({
      kind: "unrecoverable",
      reason: "This device's copy has no readable recovery information.",
    });
    await expect(
      recoverLocalKeepers(sink, META.sessionId, META.participantId, 0),
    ).resolves.toEqual({ recovered: 0, trimmed: 0 });
    expect(await sink.read(path)).toEqual(wav);
  });

  it("does not claim recovery for an OPFS-crash zero-byte file", async () => {
    const sink = new MemorySink();
    await sink.write(path, new Uint8Array());
    await writeRawMeta(sink, path, META);
    const result = await inspectKeeperRecovery(sink, path);
    expect(result).toMatchObject({
      kind: "unrecoverable",
      reason: expect.stringMatching(/no saved audio/i),
    });
  });

  it("reports missing or malformed metadata as unrecoverable", async () => {
    const sink = new MemorySink();
    await sink.write(path, wavBytes(0, [1, 0]));
    expect(await inspectKeeperRecovery(sink, path)).toMatchObject({
      kind: "unrecoverable",
      reason: expect.stringMatching(/no readable recovery information/),
    });
    await sink.write(keeperMetaPath(path), new TextEncoder().encode("{"));
    expect((await inspectKeeperRecovery(sink, path)).kind).toBe(
      "unrecoverable",
    );
    await writeRawMeta(sink, path, { ...META, sampleRate: 44_100 });
    expect((await inspectKeeperRecovery(sink, path)).kind).toBe(
      "unrecoverable",
    );
  });

  it("rejects metadata that would place audio in a different segment", async () => {
    const sink = new MemorySink();
    await sink.write(path, wavBytes(0, [1, 0]));
    await writeRawMeta(sink, path, { ...META, sessionId: "wrong-room" });
    expect(await inspectKeeperRecovery(sink, path)).toMatchObject({
      kind: "unrecoverable",
      reason: expect.stringMatching(/invalid placement information/),
    });
  });

  it("rejects a WAV that is not in the keeper PCM format", async () => {
    const sink = new MemorySink();
    const stereo = new Uint8Array(48);
    stereo.set(pcmWavHeader(0, 48_000, 2), 0);
    await sink.write(path, stereo);
    await writeRawMeta(sink, path, META);
    expect(await inspectKeeperRecovery(sink, path)).toMatchObject({
      kind: "unrecoverable",
      reason: expect.stringMatching(/not a readable WAV/),
    });
    await sink.write(path, new Uint8Array(48).fill(7));
    expect((await inspectKeeperRecovery(sink, path)).kind).toBe(
      "unrecoverable",
    );
  });

  it("keeps all readable PCM when the stale header underdeclares it", async () => {
    const sink = new MemorySink();
    await sink.write(path, wavBytes(2, [1, 0, 2, 0]));
    await writeRawMeta(sink, path, META);
    await inspectAndRecover(sink, path);
    expect(Array.from((await sink.read(path))!.subarray(44))).toEqual([
      1, 0, 2, 0,
    ]);
  });

  it("repairs a truncated but frame-aligned WAV without inventing samples", async () => {
    const sink = new MemorySink();
    await sink.write(path, wavBytes(8, [1, 0, 2, 0]));
    await writeRawMeta(sink, path, META);
    await inspectAndRecover(sink, path);
    const recovered = (await sink.read(path))!;
    expect(parseWavHeader(recovered.buffer).dataSize).toBe(4);
    expect(Array.from(recovered.subarray(44))).toEqual([1, 0, 2, 0]);
  });

  it("drops only an incomplete trailing frame", async () => {
    const sink = new MemorySink();
    await sink.write(path, wavBytes(0, [1, 0, 2, 0, 9]));
    await writeRawMeta(sink, path, META);
    const plan = await inspectAndRecover(sink, path);
    expect(plan).toMatchObject({ pcmBytes: 4, trimmedBytes: 1 });
    expect(Array.from((await sink.read(path))!.subarray(44))).toEqual([
      1, 0, 2, 0,
    ]);
    // A lone partial frame holds no whole sample to keep.
    await sink.write(path, wavBytes(0, [9]));
    await writeRawMeta(sink, path, META);
    expect((await inspectKeeperRecovery(sink, path)).kind).toBe(
      "unrecoverable",
    );
  });
});

describe("recoverLocalKeepers", () => {
  function segPath(segmentIndex: number): string {
    return keeperWavPath({
      sessionId: "room1",
      participantId: "p_guest",
      takeIndex: 0,
      segmentIndex,
    });
  }

  async function seed(sink: MemorySink, segmentIndex: number, pcm: number[]) {
    await sink.write(segPath(segmentIndex), wavBytes(0, pcm));
    await writeRawMeta(sink, segPath(segmentIndex), {
      ...META,
      takeIndex: 0,
      segmentIndex,
    });
  }

  it("recovers every readable segment and counts trimmed tails", async () => {
    const sink = new MemorySink();
    await seed(sink, 0, [1, 0]);
    await seed(sink, 1, [1, 0, 2]);
    await seed(sink, 2, []);
    expect(await recoverLocalKeepers(sink, "room1", "p_guest", 0)).toEqual({
      recovered: 2,
      trimmed: 1,
    });
  });

  it("keeps going past a failing segment and reports every failure", async () => {
    const sink = new MemorySink();
    await seed(sink, 0, [1, 0]);
    await seed(sink, 1, [2, 0]);
    await seed(sink, 2, [3, 0]);
    const rewrite = sink.rewriteHeader.bind(sink);
    vi.spyOn(sink, "rewriteHeader").mockImplementation(
      async (p, header, length) => {
        if (p === segPath(1)) throw new Error("disk full");
        await rewrite(p, header, length);
      },
    );
    await expect(
      recoverLocalKeepers(sink, "room1", "p_guest", 0),
    ).rejects.toThrow(
      "Recovered 2 partial segments. Take 1, segment 2: disk full",
    );
    expect((await inspectKeeperRecovery(sink, segPath(2))).kind).toBe(
      "complete",
    );
  });

  it("stops before touching a take that resumed mid-run", async () => {
    const sink = new MemorySink();
    await seed(sink, 0, [1, 0]);
    await seed(sink, 1, [2, 0]);
    let allowed = 1;
    await expect(
      recoverLocalKeepers(sink, "room1", "p_guest", 0, () => allowed-- > 0),
    ).rejects.toThrow(/Recording resumed/);
    expect((await inspectKeeperRecovery(sink, segPath(0))).kind).toBe(
      "complete",
    );
    expect((await inspectKeeperRecovery(sink, segPath(1))).kind).toBe(
      "recoverable",
    );
  });
});

describe("scanAllOriginKeepers and playableWavBlob", () => {
  it("ignores 44-byte header-only WAVs and keeps WAVs with PCM audio", async () => {
    const sink = new MemorySink();
    const emptyPath = keeperWavPath({
      sessionId: "sess-a",
      takeIndex: 0,
      participantId: "p_guest",
      segmentIndex: 0,
    });
    const realPath = keeperWavPath({
      sessionId: "sess-a",
      takeIndex: 0,
      participantId: "p_guest",
      segmentIndex: 1,
    });
    await sink.write(emptyPath, pcmWavHeader(0, KEEPER_SAMPLE_RATE, 1));
    const realWav = new Uint8Array(44 + 64);
    realWav.set(pcmWavHeader(0, KEEPER_SAMPLE_RATE, 1), 0);
    await sink.write(realPath, realWav);

    const found = await scanAllOriginKeepers(sink);
    expect(found).toHaveLength(1);
    expect(found[0]?.wavPath).toBe(realPath);
    expect(found[0]?.byteLength).toBe(44 + 64);
  });

  it("patches zeroed RIFF and data chunk sizes on unfinalized WAV exports without mutating OPFS", async () => {
    const sink = new MemorySink();
    const wavPath = keeperWavPath({
      sessionId: "sess-crash",
      takeIndex: 0,
      participantId: "p_guest",
      segmentIndex: 0,
    });
    // Odd byte count (44 + 101) to also prove frame alignment drops the trailing odd byte.
    const crashWav = new Uint8Array(44 + 101);
    crashWav.set(pcmWavHeader(0, KEEPER_SAMPLE_RATE, 1), 0);
    crashWav[44] = 9;
    crashWav[45] = 3;
    await sink.write(wavPath, crashWav);
    await sink.write(
      keeperMetaPath(wavPath),
      keeperMetaBytes(
        { sessionId: "sess-crash", takeIndex: 0, participantId: "p_guest" },
        false,
      ),
    );

    const patched = await playableWavBlob(new Blob([crashWav]));
    expect(patched.size).toBe(44 + 100);
    const patchedBuf = await patched.arrayBuffer();
    const header = parseWavHeader(patchedBuf);
    expect(header.sampleRate).toBe(KEEPER_SAMPLE_RATE);
    expect(header.channels).toBe(1);
    expect(header.dataSize).toBe(100);
    expect(new DataView(patchedBuf).getUint32(4, true)).toBe(36 + 100);

    // downloadOriginKeepers exports the patched WAV without touching OPFS bytes.
    const exportedBlobs: Blob[] = [];
    const NativeURL = URL;
    class CaptureURL extends NativeURL {
      static createObjectURL(blob: Blob) {
        exportedBlobs.push(blob);
        return "blob:patched";
      }
      static revokeObjectURL() {}
    }
    vi.stubGlobal("URL", CaptureURL);
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
      () => undefined,
    );

    const files = await scanAllOriginKeepers(sink);
    await downloadOriginKeepers(sink, files);
    expect(exportedBlobs).toHaveLength(1);
    const exportedBuf = await exportedBlobs[0]!.arrayBuffer();
    expect(new DataView(exportedBuf).getUint32(4, true)).toBe(36 + 100);
    expect(new DataView(exportedBuf).getUint32(40, true)).toBe(100);

    // Original OPFS file was NOT modified.
    const rawAfter = await sink.read(wavPath);
    expect(new DataView(rawAfter!.buffer).getUint32(40, true)).toBe(0);
  });
});

describe("scanLocalTakes", () => {
  const ids = { sessionId: "room1", participantId: "p_guest" };
  const wav = (pcm: number) => {
    const bytes = new Uint8Array(44 + pcm);
    bytes.set(pcmWavHeader(pcm));
    return bytes;
  };
  const meta = (takeIndex: number, samplesWritten: number, complete = true) =>
    new TextEncoder().encode(
      JSON.stringify({
        ...ids,
        takeIndex,
        segmentIndex: 0,
        sampleRate: KEEPER_SAMPLE_RATE,
        joinOffsetMs: 0,
        samplesWritten,
        complete,
      }),
    );

  it("lists only takes that hold audio and counts their segments", async () => {
    const sink = new MemorySink();
    const withAudio = keeperWavPath({ ...ids, takeIndex: 0, segmentIndex: 0 });
    const headerOnly = keeperWavPath({ ...ids, takeIndex: 1, segmentIndex: 0 });
    await sink.write(withAudio, wav(96_000));
    await sink.write(keeperMetaPath(withAudio), meta(0, 48_000));
    await sink.write(headerOnly, wav(0));
    await sink.write(keeperMetaPath(headerOnly), meta(1, 0));
    const takes = await scanLocalTakes(
      sink,
      ids.sessionId,
      ids.participantId,
      1,
    );
    expect([...takes]).toEqual([
      [
        0,
        {
          segments: 1,
          spans: [{ startMs: 0, durationMs: 1000 }],
          unsent: true,
        },
      ],
    ]);
  });

  it("reads a finalized segment whose WAV is shorter than its metadata says as lost", async () => {
    const sink = new MemorySink();
    const truncated = keeperWavPath({ ...ids, takeIndex: 0, segmentIndex: 0 });
    await sink.write(truncated, wav(9_600));
    await sink.write(keeperMetaPath(truncated), meta(0, 48_000));
    const emptied = keeperWavPath({ ...ids, takeIndex: 1, segmentIndex: 0 });
    await sink.write(emptied, wav(0));
    await sink.write(keeperMetaPath(emptied), meta(1, 48_000));
    const takes = await scanLocalTakes(
      sink,
      ids.sessionId,
      ids.participantId,
      1,
    );
    expect([...takes]).toEqual([]);
  });

  it("counts an unfinished segment that holds PCM, and a reclaimed one as sent", async () => {
    const sink = new MemorySink();
    const pending = keeperWavPath({ ...ids, takeIndex: 0, segmentIndex: 0 });
    const reclaimed = keeperWavPath({ ...ids, takeIndex: 1, segmentIndex: 0 });
    await sink.write(pending, wav(96));
    await sink.write(keeperMetaPath(pending), meta(0, 0, false));
    await sink.write(keeperMetaPath(reclaimed), meta(1, 48));
    const takes = await scanLocalTakes(
      sink,
      ids.sessionId,
      ids.participantId,
      1,
    );
    expect([...takes]).toEqual([
      [
        0,
        { segments: 1, spans: [{ startMs: 0, durationMs: 1 }], unsent: true },
      ],
      [
        1,
        { segments: 1, spans: [{ startMs: 0, durationMs: 1 }], unsent: false },
      ],
    ]);
  });
});

it("rechecks authorization on a stale file list and never exports an unverified or replaced WAV", async () => {
  const sink = new MemorySink();
  const ids = {
    sessionId: "s_local",
    participantId: "p_guest",
    takeIndex: 0,
    segmentIndex: 0,
  };
  const path = await seedPendingKeeper(sink, ids);
  const sidecar = keeperMetaPath(path);
  const list = await scanAllOriginKeepers(sink);
  const saved = (await sink.read(sidecar))!;
  const click = vi
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(() => {});
  vi.useFakeTimers();
  for (const marker of [
    null,
    new Uint8Array(),
    new TextEncoder().encode(
      JSON.stringify({
        ...JSON.parse(new TextDecoder().decode(saved)),
        waiting: true,
      }),
    ),
  ]) {
    if (marker) await sink.write(sidecar, marker);
    else await sink.remove(sidecar);
    expect((await scanAllOriginKeepers(sink))[0]).toMatchObject({
      unavailable: true,
    });
    await expect(downloadOriginKeepers(sink, list)).rejects.toThrow(/verif/);
  }
  await sink.write(sidecar, saved);
  const read = sink.readBlob.bind(sink);
  vi.spyOn(sink, "readBlob").mockImplementationOnce(async (p) => {
    const blob = await read(p);
    await sink.remove(sidecar);
    return blob;
  });
  await expect(downloadOriginKeepers(sink, list)).rejects.toThrow(/verif/);
  expect(click).not.toHaveBeenCalled();
  expect(await sink.read(path)).toBeTruthy();
  await vi.runAllTimersAsync();
});
