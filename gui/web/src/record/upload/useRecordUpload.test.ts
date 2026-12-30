import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { pcmWavHeader } from "../../audio/wavHeader";
import { keeperMetaBytes, seedPendingKeeper } from "../../test/keepers";
import { ApiError } from "../../utils/apiError";
import { sha256Hex } from "../keeper/fingerprint";
import {
  holdKeeperReclaim,
  KEEPER_RECLAIM_MAX_FAILURES,
} from "../keeper/reclaim";
import {
  type ByteSink,
  keeperMetaPath,
  keeperWavPath,
  MemorySink,
  ORPHAN_KEEPER_RETENTION_MS,
  pruneExpiredKeeperWavs,
} from "../keeper/store";
import { RECORD_UPLOAD_PART_PCM_BYTES } from "./chunker";
import { recoverLocalKeepers } from "./recovery";
import { memoryUploadTransport, type RecordUploadTransport } from "./transport";
import { keeperCaptureSettled, useRecordUpload } from "./useRecordUpload";

function pendingMeta(
  ids: { sessionId: string; takeIndex: number; participantId: string },
  segmentIndex: number,
): Uint8Array {
  return new TextEncoder().encode(
    JSON.stringify({
      ...ids,
      segmentIndex,
      sampleRate: 48_000,
      joinOffsetMs: 0,
      samplesWritten: 0,
      complete: false,
    }),
  );
}

function wavWithPcm(bytes: number): Uint8Array {
  const wav = new Uint8Array(44 + bytes);
  wav.set(pcmWavHeader(bytes));
  wav.fill(7, 44);
  return wav;
}

const LANDED_WAV_LENGTH = 52;
let landedHash = "";
async function fingerprintForTestWav() {
  landedHash = await sha256Hex(wavWithPcm(8));
  return { fileSha256: landedHash, byteLength: LANDED_WAV_LENGTH };
}

function sinkForTakes(): ByteSink {
  const wav = wavWithPcm(8);
  return {
    async write() {
      return;
    },
    async read(path: string) {
      if (path.endsWith(".json")) {
        const parts = path.split("/");
        return new TextEncoder().encode(
          JSON.stringify({
            sessionId: parts[1],
            takeIndex: Number(parts[2]),
            participantId: parts[3],
            segmentIndex: Number(parts[4]?.replace(/\.json$/, "")),
            sampleRate: 48_000,
            joinOffsetMs: path.includes("/1/") ? 2000 : 0,
            samplesWritten: 4,
            complete: true,
          }),
        );
      }
      if (path.includes("/0/") || path.includes("/1/")) {
        return wav;
      }
      return null;
    },
    async open() {
      return {
        async write() {
          return;
        },
        async close() {
          return;
        },
      };
    },
    async nextSegmentIndex(_sessionId, takeIndex) {
      return takeIndex <= 1 ? 1 : 0;
    },
    async remove() {
      return;
    },
  };
}

describe("useRecordUpload", () => {
  it("reports both an expired and a recoverable segment", async () => {
    const sink = new MemorySink();
    const ids = { sessionId: "room1", takeIndex: 0, participantId: "p_a" };
    const old = keeperWavPath({ ...ids, segmentIndex: 0 });
    const pending = keeperWavPath({ ...ids, segmentIndex: 1 });
    await sink.write(old, wavWithPcm(8));
    sink.modified.set(old, Date.now() - ORPHAN_KEEPER_RETENTION_MS - 1);
    await pruneExpiredKeeperWavs(sink, () => true);
    // Use the second slot for the recoverable segment.
    await sink.write(pending, wavWithPcm(8));
    await sink.write(keeperMetaPath(pending), pendingMeta(ids, 1));
    const transport = memoryUploadTransport();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await waitFor(() =>
      expect(result.current.error).toMatch(/expired after seven days/),
    );
    expect(result.current.error).toMatch(
      /Recover it before saving to the project/,
    );
    expect([...result.current.takes]).toEqual([
      [0, { segments: 2, acked: false, landed: false }],
    ]);
    unmount();
  });

  it("cleans a previous room while uploading/status polling in a new stopped room", async () => {
    const sink = new MemorySink();
    const old = keeperWavPath({
      sessionId: "previous-room",
      takeIndex: 0,
      participantId: "old-guest",
      segmentIndex: 0,
    });
    await sink.write(old, wavWithPcm(8));
    sink.modified.set(old, 0);
    const transport = memoryUploadTransport();
    const status = vi.spyOn(transport, "status");
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "new-room",
        captureExpected: false,
        takeIndex: 0,
        participantId: "new-guest",
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(result.current.pending).toBe(false));
    await waitFor(async () => expect(await sink.read(old)).toBeNull());
    expect(status).toHaveBeenCalled();
    expect(result.current.error).toBeNull();
    unmount();
  });

  it("does not await a slow maintenance iterator before publishing upload status", async () => {
    const sink = new MemorySink();
    let finishScan: () => void = () => undefined;
    const scanning = new Promise<void>((resolve) => {
      finishScan = resolve;
    });
    sink.entries = async function* () {
      await scanning;
      yield* [];
    };
    const transport = memoryUploadTransport();
    const status = vi.spyOn(transport, "status");
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "new-room",
        takeIndex: 0,
        participantId: "new-guest",
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(result.current.pending).toBe(false));
    expect(status).toHaveBeenCalled();
    unmount();
    finishScan();
  });

  it("rechecks expiry in a stopped room after the retention deadline passes", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    const path = keeperWavPath({
      sessionId: "room1",
      takeIndex: 0,
      participantId: "p_a",
      segmentIndex: 0,
    });
    await sink.write(path, wavWithPcm(8));
    const clock = Date.now();
    const transport = memoryUploadTransport();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(result.current.pending).toBe(false);
    expect(await sink.read(path)).not.toBeNull();
    vi.setSystemTime(clock + ORPHAN_KEEPER_RETENTION_MS + 60 * 60_000);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_010);
    });
    expect(result.current.error).toMatch(/expired after seven days/);
    expect(await sink.read(path)).toBeNull();
    unmount();
  });
  it("expires an old metadata-free WAV only after capture settles", async () => {
    const sink = new MemorySink();
    const path = keeperWavPath({
      sessionId: "room1",
      takeIndex: 0,
      participantId: "p_a",
      segmentIndex: 0,
    });
    await sink.write(path, wavWithPcm(8));
    sink.modified.set(path, Date.now() - ORPHAN_KEEPER_RETENTION_MS - 1);
    const transport = memoryUploadTransport();
    const { result, rerender, unmount } = renderHook(
      ({ roomState, captureSettled }) =>
        useRecordUpload({
          enabled: true,
          roomState,
          captureSettled,
          sessionId: "room1",
          takeIndex: 0,
          participantId: "p_a",
          transport,
          sink,
        }),
      { initialProps: { roomState: "recording", captureSettled: false } },
    );
    await waitFor(() => expect(result.current.pending).toBe(false));
    expect(await sink.read(path)).not.toBeNull();
    rerender({ roomState: "stopped", captureSettled: true });
    await waitFor(() =>
      expect(result.current.error).toMatch(/expired after seven days/),
    );
    expect(result.current.landed).toBe(false);
    expect(await sink.read(path)).toBeNull();
    expect(await sink.nextSegmentIndex("room1", 0, "p_a")).toBe(1);
    unmount();
  });
  it("reports a metadata-only crash without pretending the missing PCM can upload", async () => {
    const sink = new MemorySink();
    const path = keeperWavPath({
      sessionId: "room1",
      takeIndex: 0,
      participantId: "p_a",
      segmentIndex: 0,
    });
    await sink.write(
      keeperMetaPath(path),
      new TextEncoder().encode(
        JSON.stringify({
          sessionId: "room1",
          takeIndex: 0,
          participantId: "p_a",
          segmentIndex: 0,
          sampleRate: 48_000,
          joinOffsetMs: 0,
          samplesWritten: 0,
          complete: false,
        }),
      ),
    );
    const transport = memoryUploadTransport();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await waitFor(() =>
      expect(result.current.error).toMatch(/no saved audio/i),
    );
    expect(result.current.recoverable).toBe(false);
    expect(result.current.uploading).toBe(false);
    unmount();
  });

  it("raises no upload error when the status call fails and this device holds nothing", async () => {
    const transport = memoryUploadTransport();
    const status = vi.fn(async () => {
      throw new TypeError("Failed to fetch");
    });
    transport.status = status;
    const sink = new MemorySink();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "idle",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(status).toHaveBeenCalled());
    await act(async () => {
      await Promise.resolve();
    });
    expect(result.current.error).toBeNull();
    unmount();
  });

  it("raises an upload error when the status call fails and this device holds a segment", async () => {
    const transport = memoryUploadTransport();
    transport.status = async () => {
      throw new ApiError("Not allowed", null, 403);
    };
    const sink = sinkForTakes();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(result.current.error).toBe("Not allowed"));
    unmount();
  });

  it("does not confirm landing when no local segment exists", async () => {
    const nextSegmentIndex = vi.fn(async () => 0);
    const transport = memoryUploadTransport();
    const sink = {
      ...sinkForTakes(),
      nextSegmentIndex,
    };
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await waitFor(() => {
      expect(nextSegmentIndex).toHaveBeenCalled();
      expect(result.current.pending).toBe(false);
    });
    expect(result.current.landed).toBe(false);
    unmount();
  });
  afterEach(() => vi.useRealTimers());

  it("pumps keepers from earlier takes, keyed by participant", async () => {
    const transport = memoryUploadTransport();
    const sink = sinkForTakes();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 1,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await waitFor(() => {
      expect(result.current.fileAck).toBe(true);
    });
    expect(
      [...result.current.takes].map(([take, ack]) => [
        take,
        ack.segments,
        ack.acked,
      ]),
    ).toEqual([
      [0, 1, true],
      [1, 1, true],
    ]);
    expect(transport.puts).toBe(2);
    expect(transport.joinOffsets).toEqual([0, 2000]);
    expect(result.current.segments).toEqual([
      {
        take: 0,
        segment: 0,
        state: "saved",
        chunks: null,
        landFailed: false,
      },
      {
        take: 1,
        segment: 0,
        state: "saved",
        chunks: null,
        landFailed: false,
      },
    ]);
    const status = await transport.status();
    expect(
      status.segments.map((row) => row.take_index).sort((a, b) => a - b),
    ).toEqual([0, 1]);
    expect(status.segments.every((row) => row.participant_id === "p_a")).toBe(
      true,
    );
    unmount();
  });

  it("uploads the segment's stored clip regions with its final part", async () => {
    const sink = new MemorySink();
    const ids = { sessionId: "room1", takeIndex: 0, participantId: "p_a" };
    const wavPath = keeperWavPath({ ...ids, segmentIndex: 0 });
    await sink.write(wavPath, wavWithPcm(8));
    await sink.write(
      keeperMetaPath(wavPath),
      new TextEncoder().encode(
        JSON.stringify({
          ...ids,
          segmentIndex: 0,
          sampleRate: 48_000,
          joinOffsetMs: 0,
          samplesWritten: 4,
          complete: true,
          clippingRegions: [{ startMs: 100, endMs: 250 }],
          clippingTruncated: true,
        }),
      ),
    );
    const transport = memoryUploadTransport();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: ids.sessionId,
        takeIndex: ids.takeIndex,
        participantId: ids.participantId,
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(result.current.fileAck).toBe(true));
    expect(transport.clippingRegions).toEqual([[{ startMs: 100, endMs: 250 }]]);
    expect(transport.clippingTruncated).toEqual([true]);
    unmount();
  });

  it("does not read the current take as acknowledged while an earlier take is still unsent", async () => {
    const sink = new MemorySink();
    const early = { sessionId: "room1", takeIndex: 0, participantId: "p_a" };
    const late = { ...early, takeIndex: 1 };
    const stuck = keeperWavPath({ ...early, segmentIndex: 0 });
    await sink.write(stuck, wavWithPcm(8));
    await sink.write(keeperMetaPath(stuck), pendingMeta(early, 0));
    const done = keeperWavPath({ ...late, segmentIndex: 0 });
    await sink.write(done, wavWithPcm(8));
    await sink.write(
      keeperMetaPath(done),
      new TextEncoder().encode(
        JSON.stringify({
          ...late,
          segmentIndex: 0,
          sampleRate: 48_000,
          joinOffsetMs: 0,
          samplesWritten: 4,
          complete: true,
        }),
      ),
    );
    const transport = memoryUploadTransport();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 1,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(transport.puts).toBe(1));
    await waitFor(() => expect(result.current.takes.size).toBe(2));
    expect(
      [...result.current.takes].map(([take, ack]) => [take, ack.acked]),
    ).toEqual([
      [0, false],
      [1, true],
    ]);
    expect(result.current.fileAck).toBe(false);
    expect(result.current.landed).toBe(false);
    unmount();
  });

  it("skips a finalized zero-sample segment instead of blocking later segments", async () => {
    const sink = new MemorySink();
    const ids = { sessionId: "room1", takeIndex: 0, participantId: "p_a" };
    const emptyPath = keeperWavPath({ ...ids, segmentIndex: 0 });
    const audioPath = keeperWavPath({ ...ids, segmentIndex: 1 });
    const meta = (segmentIndex: number, samplesWritten: number) =>
      new TextEncoder().encode(
        JSON.stringify({
          ...ids,
          segmentIndex,
          sampleRate: 48_000,
          joinOffsetMs: segmentIndex * 4000,
          samplesWritten,
          complete: true,
        }),
      );
    await sink.write(emptyPath, wavWithPcm(0));
    await sink.write(keeperMetaPath(emptyPath), meta(0, 0));
    await sink.write(audioPath, wavWithPcm(8));
    await sink.write(keeperMetaPath(audioPath), meta(1, 4));
    const transport = memoryUploadTransport();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: ids.sessionId,
        takeIndex: ids.takeIndex,
        participantId: ids.participantId,
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(transport.joinOffsets).toContain(4000));
    await waitFor(() => expect(result.current.uploading).toBe(false));
    expect(result.current).toMatchObject({ total: 1, acked: 1 });
    expect(result.current.takes.get(0)).toMatchObject({ segments: 1 });
    expect(result.current.error).toBeNull();
    unmount();
  });

  it("retains an abandoned partial and releases Leave after complete segments upload", async () => {
    const sink = new MemorySink();
    const ids = { sessionId: "room1", takeIndex: 0, participantId: "p_a" };
    const partialPath = keeperWavPath({ ...ids, segmentIndex: 0 });
    const completePath = keeperWavPath({ ...ids, segmentIndex: 1 });
    await sink.write(partialPath, wavWithPcm(8));
    await sink.write(completePath, wavWithPcm(8));
    await sink.write(
      keeperMetaPath(completePath),
      new TextEncoder().encode(
        JSON.stringify({
          sessionId: "room1",
          takeIndex: 0,
          participantId: "p_a",
          segmentIndex: 1,
          sampleRate: 48_000,
          joinOffsetMs: 4000,
          samplesWritten: 4,
          complete: true,
        }),
      ),
    );
    const transport = memoryUploadTransport();
    const { result, rerender, unmount } = renderHook(
      ({ settled }) =>
        useRecordUpload({
          enabled: true,
          roomState: "stopped",
          captureSettled: settled,
          sessionId: ids.sessionId,
          takeIndex: ids.takeIndex,
          participantId: ids.participantId,
          transport,
          sink,
        }),
      { initialProps: { settled: false } },
    );
    await waitFor(() => expect(result.current.pending).toBe(false));
    expect(result.current.uploading).toBe(true);
    expect(result.current.takes.get(0)).toEqual({
      segments: 2,
      acked: false,
      landed: false,
    });

    rerender({ settled: true });
    await waitFor(() =>
      expect(result.current.error).toContain(
        "no readable recovery information",
      ),
    );
    expect(result.current.fileAck).toBe(false);
    expect(result.current.uploading).toBe(false);
    expect(await sink.read(partialPath)).not.toBeNull();
    expect(transport.joinOffsets).toContain(4000);
    unmount();
  });

  it("reports a missing file ACK as stalled, unblocks Leave, then retries on demand", async () => {
    // Real timers let async hashing settle even on a slow CI runner.
    const setInterval = window.setInterval.bind(window);
    vi.spyOn(window, "setInterval").mockImplementation(
      (handler, _delay, ...args) =>
        setInterval(handler, 50, ...args) as unknown as ReturnType<
          typeof globalThis.setInterval
        >,
    );
    const memory = memoryUploadTransport();
    let allowFileAck = false;
    const transport: RecordUploadTransport = {
      async status(signal) {
        const response = await memory.status(signal);
        return {
          segments: response.segments.map((segment) => ({
            ...segment,
            file_ack: allowFileAck && segment.file_ack,
          })),
        };
      },
      async put(args) {
        const response = await memory.put(args);
        return { ...response, file_ack: allowFileAck && response.file_ack };
      },
    };
    const sink = sinkForTakes();
    const { result, rerender, unmount } = renderHook(
      ({ retryNonce }) =>
        useRecordUpload({
          enabled: true,
          roomState: "stopped",
          captureSettled: true,
          sessionId: "room1",
          takeIndex: 0,
          participantId: "p_a",
          transport,
          sink,
          retryNonce,
        }),
      { initialProps: { retryNonce: 0 } },
    );
    await waitFor(() => expect(result.current.error).toMatch(/stalled/i));
    expect(result.current.takes.get(0)).toMatchObject({ segments: 1 });
    expect(result.current.acked).toBe(1);
    expect(result.current.total).toBe(1);
    expect(result.current.error).toMatch(/stalled/i);

    allowFileAck = true;
    rerender({ retryNonce: 1 });
    await waitFor(() => expect(result.current.fileAck).toBe(true));
    expect(result.current.error).toBeNull();
    unmount();
  });

  it("does not stall an open segment while the room is recording", async () => {
    vi.useFakeTimers();
    const sink = sinkForTakes();
    const transport: RecordUploadTransport = {
      async status() {
        return { segments: [] };
      },
      async put(args) {
        return {
          acked: true,
          take_index: args.takeIndex,
          participant_id: "p_a",
          segment_index: args.segmentIndex,
          part_seq: args.partSeq,
          file_ack: false,
        };
      },
    };
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "recording",
        captureSettled: false,
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(8000);
    });
    expect(result.current.error).toBeNull();
    unmount();
  });

  it("uses the declared total for an assembled segment whose parts are gone", async () => {
    const wav = wavWithPcm(8);
    const sink: ByteSink = {
      async write() {
        return;
      },
      async read(path) {
        return path.endsWith(".json")
          ? new TextEncoder().encode(
              JSON.stringify({
                sessionId: "room1",
                takeIndex: 0,
                participantId: "p_a",
                segmentIndex: path.endsWith("1.json") ? 1 : 0,
                sampleRate: 48_000,
                joinOffsetMs: 0,
                samplesWritten: 4,
                complete: true,
              }),
            )
          : wav;
      },
      async open() {
        return {
          async write() {
            return;
          },
          async close() {
            return;
          },
        };
      },
      async nextSegmentIndex() {
        return 2;
      },
      async remove() {
        return;
      },
    };
    const transport: RecordUploadTransport = {
      async status() {
        return {
          segments: [
            {
              take_index: 0,
              participant_id: "p_a",
              segment_index: 0,
              acked_parts: [],
              expected_parts: 3,
              file_ack: true,
            },
          ],
        };
      },
      async put(args) {
        return {
          acked: true,
          take_index: args.takeIndex,
          participant_id: "p_a",
          segment_index: args.segmentIndex,
          part_seq: args.partSeq,
          file_ack: false,
        };
      },
    };
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await waitFor(() => {
      expect(result.current).toMatchObject({ acked: 4, total: 4 });
    });
    unmount();
  });

  it("reports a stopped, settled take with no segment as not recorded, not as saved", async () => {
    const sink = { ...sinkForTakes(), nextSegmentIndex: async () => 0 };
    const transport = memoryUploadTransport();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 2,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(result.current.notRecorded).toBe(3));
    expect(result.current.fileAck).toBe(false);
    expect(result.current.error).toBeNull();
    expect(result.current.takes.size).toBe(0);
    unmount();
  });

  it("reports a take whose only segment is a header-only WAV as not recorded", async () => {
    const sink = new MemorySink();
    const ids = { sessionId: "room1", takeIndex: 0, participantId: "p_a" };
    const path = keeperWavPath({ ...ids, segmentIndex: 0 });
    await sink.write(path, wavWithPcm(0));
    await sink.write(
      keeperMetaPath(path),
      new TextEncoder().encode(
        JSON.stringify({
          ...ids,
          segmentIndex: 0,
          sampleRate: 48_000,
          joinOffsetMs: 0,
          samplesWritten: 0,
          complete: true,
        }),
      ),
    );
    const transport = memoryUploadTransport();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: ids.sessionId,
        takeIndex: ids.takeIndex,
        participantId: ids.participantId,
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(result.current.notRecorded).toBe(1));
    expect(result.current.fileAck).toBe(false);
    expect(result.current.takes.size).toBe(0);
    expect(transport.puts).toBe(0);
    unmount();
  });

  it("reports a take whose only segment is a truncated WAV as not recorded and sends nothing", async () => {
    const sink = new MemorySink();
    const ids = { sessionId: "room1", takeIndex: 0, participantId: "p_a" };
    const path = keeperWavPath({ ...ids, segmentIndex: 0 });
    await sink.write(path, wavWithPcm(9_600));
    await sink.write(
      keeperMetaPath(path),
      new TextEncoder().encode(
        JSON.stringify({
          ...ids,
          segmentIndex: 0,
          sampleRate: 48_000,
          joinOffsetMs: 0,
          samplesWritten: 48_000,
          complete: true,
        }),
      ),
    );
    const transport = memoryUploadTransport();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: ids.sessionId,
        takeIndex: ids.takeIndex,
        participantId: ids.participantId,
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(result.current.notRecorded).toBe(1));
    expect(result.current.takes.size).toBe(0);
    expect(transport.puts).toBe(0);
    unmount();
  });

  it("does not claim an acknowledgement for a stopped take that has no segment, because an earlier take was acked", async () => {
    const sink = {
      ...sinkForTakes(),
      nextSegmentIndex: async (_sessionId: string, takeIndex: number) =>
        takeIndex === 0 ? 1 : 0,
    };
    const transport = memoryUploadTransport();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 1,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(transport.puts).toBe(1));
    await waitFor(() => expect(result.current.uploading).toBe(false));
    expect(result.current.fileAck).toBe(false);
    unmount();
  });

  it("reclaims a finalized WAV only after authoritative landing", async () => {
    const sink = new MemorySink();
    const wavPath = keeperWavPath({
      sessionId: "room1",
      takeIndex: 0,
      participantId: "p_a",
      segmentIndex: 0,
    });
    await sink.write(wavPath, wavWithPcm(8));
    await sink.write(
      keeperMetaPath(wavPath),
      keeperMetaBytes(
        {
          sessionId: "room1",
          takeIndex: 0,
          participantId: "p_a",
        },
        true,
        await fingerprintForTestWav(),
      ),
    );
    const transport = memoryUploadTransport();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(result.current.landed).toBe(true));
    await waitFor(async () => expect(await sink.read(wavPath)).toBeNull());
    expect(await sink.read(wavPath.replace(/\.wav$/, ".json"))).not.toBeNull();
    expect(await sink.nextSegmentIndex("room1", 0, "p_a")).toBe(1);
    unmount();
  });

  it("retains a landed WAV and surfaces a mismatch when metadata has no fingerprint", async () => {
    const sink = new MemorySink();
    const wavPath = keeperWavPath({
      sessionId: "room1",
      takeIndex: 0,
      participantId: "p_a",
      segmentIndex: 0,
    });
    await sink.write(wavPath, wavWithPcm(8));
    await sink.write(
      keeperMetaPath(wavPath),
      keeperMetaBytes(
        { sessionId: "room1", takeIndex: 0, participantId: "p_a" },
        true,
      ),
    );
    const transport: RecordUploadTransport = {
      async status() {
        return {
          segments: [
            {
              take_index: 0,
              segment_index: 0,
              participant_id: "p_a",
              acked_parts: [0],
              file_ack: true,
              landed: true,
              file_sha256: await sha256Hex(wavWithPcm(8)),
              byte_length: 52,
            },
          ],
        };
      },
      async put() {
        throw new Error("already landed");
      },
    };
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(result.current.reclaimMismatch).toBe(true));
    expect(result.current.landed).toBe(true);
    expect(await sink.read(wavPath)).not.toBeNull();
    unmount();
  });

  it("keeps a pending WAV even when the host reports it landed", async () => {
    const sink = new MemorySink();
    const ids = {
      sessionId: "room1",
      takeIndex: 0,
      participantId: "p_a",
    };
    const wavPath = keeperWavPath({ ...ids, segmentIndex: 0 });
    await sink.write(wavPath, wavWithPcm(8));
    await sink.write(keeperMetaPath(wavPath), pendingMeta(ids, 0));
    const remove = vi.spyOn(sink, "remove");
    const status = vi.fn(async () => ({
      segments: [
        {
          take_index: 0,
          participant_id: "p_a",
          segment_index: 0,
          acked_parts: [0],
          file_ack: true,
          landed: true,
        },
      ],
    }));
    const put = vi.fn(async () => {
      throw new Error("already landed");
    });
    const transport: RecordUploadTransport = {
      status,
      put,
    };
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        ...ids,
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(result.current.pending).toBe(false));
    expect(status).toHaveBeenCalled();
    expect(put).not.toHaveBeenCalled();
    expect(remove).not.toHaveBeenCalled();
    expect(await sink.read(wavPath)).not.toBeNull();
    expect(result.current).toMatchObject({
      fileAck: false,
      landed: false,
      recoverable: true,
      error: expect.stringMatching(/Recover it before saving to the project/),
    });
    unmount();
  });

  it("retains a finalized WAV when landing is not confirmed", async () => {
    const sink = new MemorySink();
    const wavPath = keeperWavPath({
      sessionId: "room1",
      takeIndex: 0,
      participantId: "p_a",
      segmentIndex: 0,
    });
    await sink.write(wavPath, wavWithPcm(8));
    await sink.write(
      keeperMetaPath(wavPath),
      keeperMetaBytes(
        {
          sessionId: "room1",
          takeIndex: 0,
          participantId: "p_a",
        },
        true,
        await fingerprintForTestWav(),
      ),
    );
    const transport = memoryUploadTransport();
    const originalStatus = transport.status.bind(transport);
    transport.status = async () => {
      const status = await originalStatus();
      return {
        segments: status.segments.map((segment) => ({
          ...segment,
          landed: false,
          land_failed: true,
        })),
      };
    };
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(result.current.landFailed).toBe(true));
    expect(await sink.read(wavPath)).not.toBeNull();
    unmount();
  });

  it("reclaims prior takes, protects the active take and missing metadata, and does not repeat cleanup", async () => {
    const sink = new MemorySink();
    const path = (takeIndex: number, segmentIndex: number) =>
      keeperWavPath({
        sessionId: "room1",
        takeIndex,
        participantId: "p_a",
        segmentIndex,
      });
    for (const [take, segment] of [
      [0, 0],
      [1, 0],
      [1, 1],
    ] as const) {
      const wavPath = path(take, segment);
      await sink.write(wavPath, wavWithPcm(8));
      if (segment === 0) {
        await sink.write(
          keeperMetaPath(wavPath),
          keeperMetaBytes(
            {
              sessionId: "room1",
              takeIndex: take,
              participantId: "p_a",
              segmentIndex: segment,
            },
            true,
            await fingerprintForTestWav(),
          ),
        );
      }
    }
    const remove = vi.spyOn(sink, "remove");
    const transport: RecordUploadTransport = {
      async status() {
        return {
          segments: (
            [
              [0, 0],
              [1, 0],
              [1, 1],
            ] as const
          ).map(([take, segment]) => ({
            take_index: take,
            segment_index: segment,
            participant_id: "p_a",
            acked_parts: [0],
            file_ack: true,
            landed: true,
            file_sha256: landedHash,
            byte_length: LANDED_WAV_LENGTH,
          })),
        };
      },
      async put() {
        throw new Error("already landed");
      },
    };
    const { rerender, unmount } = renderHook(
      ({ roomState, captureSettled, retryNonce }) =>
        useRecordUpload({
          enabled: true,
          roomState,
          captureSettled,
          sessionId: "room1",
          takeIndex: 1,
          participantId: "p_a",
          transport,
          sink,
          retryNonce,
        }),
      {
        initialProps: {
          roomState: "recording",
          captureSettled: false,
          retryNonce: 0,
        },
      },
    );
    await waitFor(() => expect(remove).toHaveBeenCalledWith(path(0, 0)));
    expect(await sink.read(path(1, 0))).not.toBeNull();
    expect(await sink.read(path(1, 1))).not.toBeNull();

    rerender({ roomState: "stopped", captureSettled: true, retryNonce: 0 });
    await waitFor(() => expect(remove).toHaveBeenCalledWith(path(1, 0)));
    expect(await sink.read(path(1, 1))).not.toBeNull();
    expect(await sink.nextSegmentIndex("room1", 1, "p_a")).toBe(2);

    rerender({ roomState: "stopped", captureSettled: true, retryNonce: 1 });
    await waitFor(() => expect(remove).toHaveBeenCalledTimes(2));
    unmount();
  });

  async function landedKeeper(sink: MemorySink): Promise<string> {
    const wavPath = keeperWavPath({
      sessionId: "room1",
      takeIndex: 0,
      participantId: "p_a",
      segmentIndex: 0,
    });
    await sink.write(wavPath, wavWithPcm(8));
    await sink.write(
      keeperMetaPath(wavPath),
      keeperMetaBytes(
        {
          sessionId: "room1",
          takeIndex: 0,
          participantId: "p_a",
        },
        true,
        await fingerprintForTestWav(),
      ),
    );
    return wavPath;
  }

  function landedTransport(state: { dropRow: boolean }): RecordUploadTransport {
    return {
      async status() {
        return {
          segments: state.dropRow
            ? []
            : [
                {
                  take_index: 0,
                  segment_index: 0,
                  participant_id: "p_a",
                  acked_parts: [0],
                  file_ack: true,
                  landed: true,
                  file_sha256: landedHash,
                  byte_length: LANDED_WAV_LENGTH,
                },
              ],
        };
      },
      async put() {
        throw new Error("a reclaimed segment must not re-upload");
      },
    };
  }

  function stoppedHook(sink: ByteSink, transport: RecordUploadTransport) {
    return renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 0,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
  }

  it.each([
    ["says so", new Set([0]), []],
    ["only refuses it", undefined, [0]],
  ] as const)(
    "sends nothing more of a discarded take once the room %s",
    async (_how, discardedTakes, refusedPuts) => {
      const sink = new MemorySink();
      const ids = { sessionId: "room1", participantId: "p_a" };
      for (const takeIndex of [0, 1]) {
        const path = keeperWavPath({ ...ids, takeIndex, segmentIndex: 0 });
        await sink.write(path, wavWithPcm(8));
        await sink.write(
          keeperMetaPath(path),
          keeperMetaBytes({ ...ids, takeIndex, segmentIndex: 0 }),
        );
      }
      const memory = memoryUploadTransport();
      const puts: number[] = [];
      const status = vi.fn(async () => {
        const { segments } = await memory.status();
        return {
          segments: segments.map((s) => ({ ...s, participant_id: "p_a" })),
        };
      });
      const transport: RecordUploadTransport = {
        status,
        put: async (args) => {
          puts.push(args.takeIndex);
          if (args.takeIndex === 0) {
            throw new ApiError("discarded", "take_discarded", 400);
          }
          return memory.put(args);
        },
      };
      const { result, unmount } = renderHook(() =>
        useRecordUpload({
          ...ids,
          enabled: true,
          roomState: "stopped",
          captureSettled: true,
          takeIndex: 1,
          transport,
          sink,
          discardedTakes,
        }),
      );
      await waitFor(() => expect(result.current.fileAck).toBe(true));
      await waitFor(() => expect(status.mock.calls.length).toBeGreaterThan(2), {
        timeout: 6_000,
      });
      expect(puts).toEqual([...refusedPuts, 1]);
      expect(result.current).toMatchObject({
        error: null,
        landed: true,
        notRecorded: null,
      });
      expect(result.current.outage?.audio).toBeUndefined();
      // The person's own copy stays: only a landed file is cleared.
      const kept = keeperWavPath({ ...ids, takeIndex: 0, segmentIndex: 0 });
      expect(sink.files.has(kept)).toBe(true);
      unmount();
    },
    15_000,
  );

  it("still sends the other takes when the host refuses one file", async () => {
    const memory = memoryUploadTransport();
    const sent: number[] = [];
    const transport: RecordUploadTransport = {
      status: () => memory.status(),
      put: async (args) => {
        if (args.takeIndex === 0) {
          throw new ApiError("discarded", "record_upload_refused", 400);
        }
        sent.push(args.takeIndex);
        return memory.put(args);
      },
    };
    const sink = sinkForTakes();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        sessionId: "room1",
        takeIndex: 1,
        participantId: "p_a",
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(result.current.error).toBeTruthy());
    expect(sent).toEqual([1]);
    unmount();
  });

  it("does not stall on a reclaimed segment whose host row disappears", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    const wavPath = await landedKeeper(sink);
    const state = { dropRow: false };
    const { result, unmount } = stoppedHook(sink, landedTransport(state));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(await sink.read(wavPath)).toBeNull();
    // Host discards the landed take: its status row is tombstoned away.
    state.dropRow = true;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(result.current).toMatchObject({
      fileAck: true,
      landed: true,
      uploading: false,
      error: null,
    });
    unmount();
  });

  it("publishes the host's rows for this participant as read from status", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    await landedKeeper(sink);
    const { result, unmount } = stoppedHook(
      sink,
      landedTransport({ dropRow: false }),
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.remote).toEqual([
      {
        take_index: 0,
        segment_index: 0,
        participant_id: "p_a",
        acked_parts: [0],
        file_ack: true,
        landed: true,
        file_sha256: landedHash,
        byte_length: LANDED_WAV_LENGTH,
      },
    ]);
    unmount();
  });

  it("treats a reclaimed segment as landed after a reload without its row", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    const wavPath = await landedKeeper(sink);
    await sink.remove(wavPath);
    const { result, unmount } = stoppedHook(
      sink,
      landedTransport({ dropRow: true }),
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(result.current.takes.get(0)).toEqual({
      segments: 1,
      acked: true,
      landed: true,
    });
    expect(result.current).toMatchObject({
      total: 0,
      fileAck: true,
      landed: true,
      uploading: false,
      error: null,
    });
    unmount();
  });

  it("surfaces repeated reclaim failures and keeps the WAV", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    const wavPath = await landedKeeper(sink);
    const remove = vi
      .spyOn(sink, "remove")
      .mockRejectedValue(
        new DOMException("locked", "NoModificationAllowedError"),
      );
    const { result, unmount } = stoppedHook(
      sink,
      landedTransport({ dropRow: false }),
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.reclaimFailed).toBe(false);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4_000);
    });
    expect(remove).toHaveBeenCalledTimes(KEEPER_RECLAIM_MAX_FAILURES);
    expect(result.current.reclaimFailed).toBe(true);
    expect(result.current.landed).toBe(true);
    expect(await sink.read(wavPath)).not.toBeNull();
    unmount();
  });

  it("pauses reclaim while a recovery download holds the sink", async () => {
    vi.useFakeTimers();
    const sink = new MemorySink();
    const wavPath = await landedKeeper(sink);
    const release = await holdKeeperReclaim(sink);
    const { unmount } = stoppedHook(sink, landedTransport({ dropRow: false }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4_000);
    });
    expect(await sink.read(wavPath)).not.toBeNull();
    release();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_000);
    });
    expect(await sink.read(wavPath)).toBeNull();
    unmount();
  });
});

describe("useRecordUpload finalization and recovery", () => {
  const ids = { sessionId: "room1", takeIndex: 0, participantId: "p_a" };

  function render(sink: ByteSink, state: string, settled: boolean) {
    const transport = memoryUploadTransport();
    return renderHook(
      ({ roomState, captureSettled }) =>
        useRecordUpload({
          enabled: true,
          roomState,
          captureSettled,
          ...ids,
          transport,
          sink,
        }),
      { initialProps: { roomState: state, captureSettled: settled } },
    );
  }

  it("keeps uploading for a lone segment that Stop is still finalizing", async () => {
    const sink = new MemorySink();
    const path = keeperWavPath({ ...ids, segmentIndex: 0 });
    await sink.write(path, wavWithPcm(8));
    await sink.write(keeperMetaPath(path), pendingMeta(ids, 0));
    const { result, rerender, unmount } = render(sink, "stopped", false);
    await waitFor(() => expect(result.current.pending).toBe(false));
    expect(result.current.takes.get(0)).toEqual({
      segments: 1,
      acked: false,
      landed: false,
    });
    expect(result.current.total).toBe(0);
    expect(result.current.error).toBeNull();
    expect(result.current.uploading).toBe(true);

    rerender({ roomState: "stopped", captureSettled: true });
    await waitFor(() => expect(result.current.recoverable).toBe(true));
    expect(result.current.error).toMatch(
      /Recover it before saving to the project/,
    );
    unmount();
  });

  it("uploads a recovered partial, reclaims it only after landing, and keeps its identity", async () => {
    const sink = new MemorySink();
    const path = await seedPendingKeeper(sink, ids, [1, 0, 2, 0, 3]);
    const remove = vi.spyOn(sink, "remove");
    const { result, rerender, unmount } = render(sink, "stopped", true);
    await waitFor(() => expect(result.current.recoverable).toBe(true));
    // Pending (complete:false) metadata never allows reclaim or upload.
    expect(remove).not.toHaveBeenCalled();
    expect(result.current.total).toBe(0);

    await expect(
      recoverLocalKeepers(sink, ids.sessionId, ids.participantId, 0),
    ).resolves.toEqual({ recovered: 1, trimmed: 1 });
    rerender({ roomState: "stopped", captureSettled: true });
    await waitFor(() => expect(result.current.landed).toBe(true), {
      timeout: 5_000,
    });
    await waitFor(() => expect(remove).toHaveBeenCalledWith(path));
    expect(await sink.read(path)).toBeNull();
    const meta = await sink.read(keeperMetaPath(path));
    expect(JSON.parse(new TextDecoder().decode(meta!))).toMatchObject({
      complete: true,
      samplesWritten: 2,
    });
    expect(
      await sink.nextSegmentIndex(ids.sessionId, 0, ids.participantId),
    ).toBe(1);
    await expect(
      recoverLocalKeepers(sink, ids.sessionId, ids.participantId, 0),
    ).resolves.toEqual({ recovered: 0, trimmed: 0 });
    expect(result.current.error).toBeNull();
    unmount();
  });

  it("never reads a pending WAV while the room is recording", async () => {
    const sink = new MemorySink();
    const path = keeperWavPath({ ...ids, segmentIndex: 0 });
    await sink.write(path, wavWithPcm(8));
    await sink.write(keeperMetaPath(path), pendingMeta(ids, 0));
    const readBlob = vi.spyOn(sink, "readBlob");
    const read = vi.spyOn(sink, "read");
    const { result, unmount } = render(sink, "recording", false);
    await waitFor(() => expect(result.current.pending).toBe(false));
    expect(readBlob).not.toHaveBeenCalled();
    expect(read.mock.calls.map(([p]) => p)).not.toContain(path);
    expect(result.current).toMatchObject({ uploading: false, error: null });
    unmount();
  });

  it("reports unrecoverable segments alongside a recoverable one", async () => {
    const sink = new MemorySink();
    const readable = keeperWavPath({ ...ids, segmentIndex: 0 });
    const empty = keeperWavPath({ ...ids, segmentIndex: 1 });
    await sink.write(readable, wavWithPcm(8));
    await sink.write(keeperMetaPath(readable), pendingMeta(ids, 0));
    await sink.write(empty, new Uint8Array());
    await sink.write(keeperMetaPath(empty), pendingMeta(ids, 1));
    const { result, unmount } = render(sink, "stopped", true);
    await waitFor(() => expect(result.current.recoverable).toBe(true));
    expect(result.current.error).toMatch(
      /Recover it before saving to the project/,
    );
    expect(result.current.error).toMatch(/no saved audio/);
    unmount();
  });
});

describe("keeperCaptureSettled", () => {
  it("settles once capture stops, or when finalization latched a failure", () => {
    const idle = { recordingLocally: false, finalizing: false, error: null };
    expect(keeperCaptureSettled(idle)).toBe(true);
    expect(keeperCaptureSettled({ ...idle, recordingLocally: true })).toBe(
      false,
    );
    expect(keeperCaptureSettled({ ...idle, finalizing: true })).toBe(false);
    expect(
      keeperCaptureSettled({ ...idle, finalizing: true, error: "disk full" }),
    ).toBe(true);
  });
});

describe("useRecordUpload per-segment status while uploading", () => {
  const ids = { sessionId: "room1", takeIndex: 0, participantId: "p_a" };

  /** A transport whose puts wait until the test releases that segment. */
  function gatedTransport() {
    const inner = memoryUploadTransport();
    const gates = new Map<number, () => void>();
    const started: number[] = [];
    const transport: RecordUploadTransport = {
      status: (signal) => inner.status(signal),
      async put(args) {
        started.push(args.segmentIndex);
        await new Promise<void>((resolve) => {
          gates.set(args.segmentIndex, resolve);
        });
        return inner.put(args);
      },
    };
    return {
      transport,
      started,
      release: (segmentIndex: number) => gates.get(segmentIndex)?.(),
    };
  }

  it("shows each segment as saving when its upload starts and saved when it lands", async () => {
    const sink = new MemorySink();
    const own = ids;
    for (const segmentIndex of [0, 1]) {
      const path = keeperWavPath({ ...own, segmentIndex });
      await sink.write(path, wavWithPcm(8));
      await sink.write(
        keeperMetaPath(path),
        keeperMetaBytes({ ...own, segmentIndex }),
      );
    }
    const { transport, started, release } = gatedTransport();
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        ...own,
        transport,
        sink,
      }),
    );

    await waitFor(() => expect(started).toEqual([0]));
    await waitFor(() =>
      expect(result.current.segments).toEqual([
        {
          take: 0,
          segment: 0,
          state: "saving",
          chunks: { acked: 0, total: 1 },
          landFailed: false,
        },
      ]),
    );
    expect(result.current).toMatchObject({
      uploading: true,
      acked: 0,
      total: 1,
    });

    release(0);
    await waitFor(() => expect(started).toEqual([0, 1]));
    await waitFor(() =>
      expect(result.current.segments).toEqual([
        {
          take: 0,
          segment: 0,
          state: "saved",
          chunks: null,
          landFailed: false,
        },
        {
          take: 0,
          segment: 1,
          state: "saving",
          chunks: { acked: 0, total: 1 },
          landFailed: false,
        },
      ]),
    );

    expect(result.current).toMatchObject({ acked: 1, total: 2 });
    expect(result.current.takes.get(0)).toEqual({
      segments: 2,
      acked: false,
      landed: false,
    });
    release(1);
    await waitFor(() => expect(result.current.fileAck).toBe(true));
    expect(result.current).toMatchObject({ acked: 2, total: 2 });
    expect(result.current.takes.get(0)?.segments).toBe(2);
    expect(result.current.segments.map((save) => save.state)).toEqual([
      "saved",
      "saved",
    ]);
    unmount();
  });

  it("moves the chunk count inside a multi-chunk segment", async () => {
    const sink = new MemorySink();
    const path = keeperWavPath({ ...ids, segmentIndex: 0 });
    await sink.write(path, wavWithPcm(RECORD_UPLOAD_PART_PCM_BYTES + 8));
    await sink.write(keeperMetaPath(path), keeperMetaBytes(ids));
    const inner = memoryUploadTransport();
    const gates: (() => void)[] = [];
    const transport: RecordUploadTransport = {
      status: (signal) => inner.status(signal),
      async put(args) {
        await new Promise<void>((resolve) => gates.push(resolve));
        return inner.put(args);
      },
    };
    const { result, unmount } = renderHook(() =>
      useRecordUpload({
        enabled: true,
        roomState: "stopped",
        captureSettled: true,
        ...ids,
        transport,
        sink,
      }),
    );
    await waitFor(() => expect(gates).toHaveLength(1));
    expect(result.current.segments[0]?.chunks).toEqual({ acked: 0, total: 2 });
    gates[0]?.();
    await waitFor(() => expect(gates).toHaveLength(2));
    await waitFor(() =>
      expect(result.current.segments[0]?.chunks).toEqual({
        acked: 1,
        total: 2,
      }),
    );
    gates[1]?.();
    await waitFor(() => expect(result.current.fileAck).toBe(true));
    unmount();
  });
});
