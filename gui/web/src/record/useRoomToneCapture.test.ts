import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { deferred } from "../test/deferred";
import { KEEPER_BYTES_PER_SECOND } from "./keeper/pcm";
import { MemorySink, roomToneWavPath } from "./keeper/store";
import {
  ROOM_TONE_DURATION_SEC,
  ROOM_TONE_GONE_COPY,
  ROOM_TONE_LAND_FAILED_COPY,
  ROOM_TONE_MIN_SEC,
  ROOM_TONE_UPLOAD_FAILED_COPY,
} from "./types";
import { sha256Hex } from "./upload/chunker";
import {
  memoryUploadTransport,
  type RecordUploadStatus,
} from "./upload/transport";
import { useRoomToneCapture } from "./useRoomToneCapture";

const encode = vi.fn();

vi.mock("./encodeRoomTone", () => ({
  encodeRoomToneWav: (...args: unknown[]) => encode(...args),
}));

function hookArgs(
  overrides: Partial<Parameters<typeof useRoomToneCapture>[0]> = {},
): Parameters<typeof useRoomToneCapture>[0] {
  return {
    enabled: true,
    canUpload: true,
    stream: {} as MediaStream,
    sessionId: "room1",
    participantId: "p_a",
    eligibleRound: 1,
    sink: new MemorySink(),
    transport: memoryUploadTransport(),
    ...overrides,
  };
}

describe("useRoomToneCapture", () => {
  beforeEach(() => {
    encode.mockReset();
    encode.mockResolvedValue({
      wav: new Uint8Array(44 + 8),
      samples: new Float32Array(4).fill(0.001),
      durationSec: ROOM_TONE_DURATION_SEC,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("skips without capturing", () => {
    const { result } = renderHook(() => useRoomToneCapture(hookArgs()));
    act(() => {
      result.current.skip();
    });
    expect(result.current.status).toBe("skipped");
    expect(result.current.ready).toBe(true);
    expect(encode).not.toHaveBeenCalled();
  });

  it("producers never enable capture", () => {
    const { result } = renderHook(() =>
      useRoomToneCapture(hookArgs({ enabled: false })),
    );
    act(() => {
      result.current.record();
    });
    expect(encode).not.toHaveBeenCalled();
    expect(result.current.status).toBe("idle");
  });

  it("writes OPFS and uploads a quiet bed when canUpload", async () => {
    const sink = new MemorySink();
    const transport = memoryUploadTransport();
    const { result } = renderHook(() =>
      useRoomToneCapture(hookArgs({ sink, transport })),
    );
    act(() => {
      result.current.record();
    });
    await waitFor(() => {
      expect(result.current.status).toBe("recorded");
    });
    expect(result.current.ready).toBe(true);
    expect(
      await sink.read("Sharecut Recordings/room1/room-tone/p_a.wav"),
    ).toEqual(new Uint8Array(44 + 8));
    expect(transport.puts).toBe(1);
    expect(result.current.delivery).toBe("saved");
  });

  describe("capturing a missing bed for a round", () => {
    const emptyStatus: RecordUploadStatus = {
      session_id: "room1",
      segments: [],
      room_tone_status: [],
    };

    it("captures only when both storage and matching room status report no bed", async () => {
      const transport = memoryUploadTransport();
      vi.spyOn(transport, "status").mockResolvedValue(emptyStatus);
      const revoke = vi.spyOn(transport, "revokeRoomTone");
      const sink = new MemorySink();
      const remove = vi.spyOn(sink, "remove");
      const args = hookArgs({ sink, transport });
      const { result } = renderHook(() => useRoomToneCapture(args));

      act(() => result.current.recordMissingBed(60_000));

      await waitFor(() => expect(result.current.status).toBe("recorded"));
      expect(encode).toHaveBeenCalledOnce();
      expect(revoke).not.toHaveBeenCalled();
      expect(remove).not.toHaveBeenCalled();
    });

    it("keeps either a local bed or an acknowledged bed after reloading", async () => {
      const sink = new MemorySink();
      const path = roomToneWavPath("room1", "p_a");
      const original = new Uint8Array([42]);
      await sink.write(path, original);
      const transport = memoryUploadTransport();
      const status = vi
        .spyOn(transport, "status")
        .mockResolvedValue(emptyStatus);
      const args = hookArgs({ sink, transport });
      const { result } = renderHook(() => useRoomToneCapture(args));

      await act(async () => result.current.recordMissingBed(60_000));
      expect(await sink.read(path)).toEqual(original);
      expect(encode).not.toHaveBeenCalled();

      await sink.remove(path);
      status.mockResolvedValue({
        ...emptyStatus,
        room_tone_status: [{ participant_id: "p_a", file_ack: true }],
      });
      await act(async () => result.current.recordMissingBed(60_000));
      expect(result.current.status).toBe("idle");
      expect(encode).not.toHaveBeenCalled();
    });

    it("skips when the status is stale, missing, or unavailable", async () => {
      const transport = memoryUploadTransport();
      const status = vi
        .spyOn(transport, "status")
        .mockResolvedValueOnce({ ...emptyStatus, session_id: "room2" })
        .mockResolvedValueOnce({ ...emptyStatus, room_tone_status: undefined })
        .mockRejectedValueOnce(new Error("offline"));
      const args = hookArgs({ transport });
      const { result } = renderHook(() => useRoomToneCapture(args));

      for (let i = 0; i < 3; i += 1) {
        await act(async () => result.current.recordMissingBed(60_000));
      }
      expect(status).toHaveBeenCalledTimes(3);
      expect(result.current.status).toBe("idle");
      expect(encode).not.toHaveBeenCalled();
    });

    it.each([
      ["a new room", { sessionId: "room2" }],
      ["a new take", { takeIndex: 0 }],
      ["the mic turns off", { enabled: false }],
      ["consent is withdrawn", { eligibleRound: undefined }],
      ["a newer round arrives", { eligibleRound: 2 }],
    ] as const)(
      "abandons a pending check when %s",
      async (_reason, changed) => {
        const pending = deferred<RecordUploadStatus>();
        const transport = memoryUploadTransport();
        const status = vi
          .spyOn(transport, "status")
          .mockReturnValue(pending.promise);
        const args = hookArgs({ transport, takeIndex: -1 });
        const { result, rerender } = renderHook(useRoomToneCapture, {
          initialProps: args,
        });

        act(() => result.current.recordMissingBed(60_000));
        rerender({ ...args, ...changed });
        expect(status.mock.calls[0]?.[0]?.aborted).toBe(true);
        await act(async () => pending.resolve(emptyStatus));
        expect(encode).not.toHaveBeenCalled();
      },
    );

    it("lets a Devices capture supersede the pending round", async () => {
      const pending = deferred<RecordUploadStatus>();
      const transport = memoryUploadTransport();
      const status = vi
        .spyOn(transport, "status")
        .mockReturnValue(pending.promise);
      const args = hookArgs({ transport });
      const { result } = renderHook(() => useRoomToneCapture(args));

      act(() => result.current.recordMissingBed(60_000));
      act(() => result.current.record());
      expect(status.mock.calls[0]?.[0]?.aborted).toBe(true);
      await waitFor(() => expect(result.current.status).toBe("recorded"));
      await act(async () => pending.resolve(emptyStatus));
      expect(encode).toHaveBeenCalledOnce();
    });

    it.each(["skip", "retry"] as const)(
      "abandons a pending round when the user chooses %s",
      async (action) => {
        const pending = deferred<RecordUploadStatus>();
        const transport = memoryUploadTransport();
        const status = vi
          .spyOn(transport, "status")
          .mockReturnValue(pending.promise);
        const args = hookArgs({ transport });
        const { result } = renderHook(() => useRoomToneCapture(args));

        act(() => result.current.recordMissingBed(60_000));
        act(() => result.current[action]());
        expect(status.mock.calls[0]?.[0]?.aborted).toBe(true);
        await act(async () => pending.resolve(emptyStatus));
        expect(encode).not.toHaveBeenCalled();
      },
    );

    it("does not start a round that expires while checking storage and server status", async () => {
      const pending = deferred<RecordUploadStatus>();
      const transport = memoryUploadTransport();
      vi.spyOn(transport, "status").mockReturnValue(pending.promise);
      const now = vi.spyOn(Date, "now").mockReturnValue(1000);
      const args = hookArgs({ transport });
      const { result } = renderHook(() => useRoomToneCapture(args));

      act(() => result.current.recordMissingBed(100));
      now.mockReturnValue(1100);
      await act(async () => pending.resolve(emptyStatus));
      expect(encode).not.toHaveBeenCalled();
    });
  });

  it("reports an error and offers a retake when the host received the bed but could not save it", async () => {
    const sink = new MemorySink();
    const base = memoryUploadTransport();
    const transport = {
      ...base,
      put: async (...a: Parameters<typeof base.put>) => ({
        ...(await base.put(...a)),
        landed: false,
        land_failed: true,
      }),
    };
    const { result } = renderHook(() =>
      useRoomToneCapture(hookArgs({ sink, transport })),
    );
    act(() => {
      result.current.record();
    });
    await waitFor(() => {
      expect(result.current.status).toBe("error");
    });
    expect(result.current.error).toBe(ROOM_TONE_LAND_FAILED_COPY);
    expect(result.current.delivery).toBe("device");
    expect(result.current.ready).toBe(false);
    act(() => {
      result.current.retry();
    });
    expect(result.current.status).toBe("idle");
  });

  it("revokes the bed the host could not save when the guest records again from the error", async () => {
    const sink = new MemorySink();
    const base = memoryUploadTransport();
    const revoke = vi.spyOn(base, "revokeRoomTone");
    let fail = true;
    const transport = {
      ...base,
      put: async (...a: Parameters<typeof base.put>) => ({
        ...(await base.put(...a)),
        landed: !fail,
        land_failed: fail,
      }),
    };
    const { result } = renderHook(() =>
      useRoomToneCapture(hookArgs({ sink, transport })),
    );
    act(() => {
      result.current.record();
    });
    await waitFor(() => {
      expect(result.current.status).toBe("error");
    });
    fail = false;
    act(() => {
      result.current.record();
    });
    await waitFor(() => {
      expect(result.current.status).toBe("recorded");
    });
    expect(revoke).toHaveBeenCalledTimes(1);
    expect(result.current.delivery).toBe("saved");
    expect(result.current.error).toBeNull();
  });

  it("keeps saying the bed is on this device until the host acknowledges the file", async () => {
    const sink = new MemorySink();
    const base = memoryUploadTransport();
    const transport = {
      ...base,
      put: async (...a: Parameters<typeof base.put>) => ({
        ...(await base.put(...a)),
        file_ack: false,
      }),
    };
    const { result } = renderHook(() =>
      useRoomToneCapture(hookArgs({ sink, transport })),
    );
    act(() => {
      result.current.record();
    });
    await waitFor(() => {
      expect(result.current.status).toBe("recorded");
    });
    expect(result.current.delivery).toBe("device");
  });

  it("goes back to this device when the bed is recorded again", async () => {
    const sink = new MemorySink();
    const transport = memoryUploadTransport();
    const { result } = renderHook(() =>
      useRoomToneCapture(hookArgs({ sink, transport })),
    );
    act(() => {
      result.current.record();
    });
    await waitFor(() => {
      expect(result.current.delivery).toBe("saved");
    });
    act(() => {
      result.current.record();
    });
    expect(result.current.delivery).toBe("device");
    await waitFor(() => {
      expect(result.current.delivery).toBe("saved");
    });
  });

  it("defers upload until canUpload becomes true", async () => {
    const sink = new MemorySink();
    const transport = memoryUploadTransport();
    const { result, rerender } = renderHook(
      (props: { canUpload: boolean }) =>
        useRoomToneCapture(
          hookArgs({ sink, transport, canUpload: props.canUpload }),
        ),
      { initialProps: { canUpload: false } },
    );
    act(() => {
      result.current.record();
    });
    await waitFor(() => {
      expect(result.current.status).toBe("recorded");
    });
    expect(transport.puts).toBe(0);
    expect(result.current.delivery).toBe("device");
    rerender({ canUpload: true });
    await waitFor(() => {
      expect(transport.puts).toBe(1);
    });
    await waitFor(() => {
      expect(result.current.delivery).toBe("saved");
    });
  });

  it("reports the failed save when a deferred upload is the one the host could not register", async () => {
    const sink = new MemorySink();
    const base = memoryUploadTransport();
    const transport = {
      ...base,
      put: async (...a: Parameters<typeof base.put>) => ({
        ...(await base.put(...a)),
        landed: false,
        land_failed: true,
      }),
    };
    const { result, rerender } = renderHook(
      (props: { canUpload: boolean }) =>
        useRoomToneCapture(
          hookArgs({ sink, transport, canUpload: props.canUpload }),
        ),
      { initialProps: { canUpload: false } },
    );
    act(() => {
      result.current.record();
    });
    await waitFor(() => {
      expect(result.current.status).toBe("recorded");
    });
    rerender({ canUpload: true });
    await waitFor(() => {
      expect(result.current.status).toBe("error");
    });
    expect(result.current.error).toBe(ROOM_TONE_LAND_FAILED_COPY);
    expect(result.current.delivery).toBe("device");
    expect(result.current.ready).toBe(false);
    expect(base.puts).toBe(1);
  });

  it("does not upload a too-loud bed", async () => {
    encode.mockResolvedValue({
      wav: new Uint8Array(44 + 8),
      samples: new Float32Array(4).fill(1),
    });
    const sink = new MemorySink();
    const transport = memoryUploadTransport();
    const { result } = renderHook(() =>
      useRoomToneCapture(hookArgs({ sink, transport })),
    );
    act(() => {
      result.current.record();
    });
    await waitFor(() => {
      expect(result.current.status).toBe("too_loud");
    });
    expect(result.current.ready).toBe(true);
    expect(transport.puts).toBe(0);
    expect(
      await sink.read("Sharecut Recordings/room1/room-tone/p_a.wav"),
    ).toBeNull();
  });

  it("still revokes the remote bed when the local delete throws on skip", async () => {
    const sink = new MemorySink();
    vi.spyOn(sink, "remove").mockRejectedValue(
      new DOMException("locked", "NoModificationAllowedError"),
    );
    const transport = memoryUploadTransport();
    const revokeRoomTone = vi.fn(async () => undefined);
    transport.revokeRoomTone = revokeRoomTone;
    const { result } = renderHook(() =>
      useRoomToneCapture(hookArgs({ sink, transport })),
    );
    act(() => {
      result.current.record();
    });
    await waitFor(() => {
      expect(result.current.status).toBe("recorded");
    });
    act(() => {
      result.current.skip();
    });
    await waitFor(() => expect(revokeRoomTone).toHaveBeenCalledTimes(1));
    expect(result.current.status).toBe("skipped");
    expect(result.current.error).toBeNull();
  });

  it("reports too_loud even when deleting the loud bed throws", async () => {
    encode.mockResolvedValue({
      wav: new Uint8Array(44 + 8),
      samples: new Float32Array(4).fill(1),
    });
    const sink = new MemorySink();
    vi.spyOn(sink, "remove").mockRejectedValue(
      new DOMException("stale", "InvalidStateError"),
    );
    const { result } = renderHook(() => useRoomToneCapture(hookArgs({ sink })));
    act(() => {
      result.current.record();
    });
    await waitFor(() => {
      expect(result.current.status).toBe("too_loud");
    });
    expect(result.current.error).toBeNull();
  });

  it("swallows a throwing delete when capture is disabled", async () => {
    const sink = new MemorySink();
    const remove = vi
      .spyOn(sink, "remove")
      .mockRejectedValue(
        new DOMException("locked", "NoModificationAllowedError"),
      );
    const { rerender } = renderHook(
      (props: { enabled: boolean }) =>
        useRoomToneCapture(hookArgs({ sink, enabled: props.enabled })),
      { initialProps: { enabled: true } },
    );
    rerender({ enabled: false });
    await waitFor(() => expect(remove).toHaveBeenCalled());
  });

  it("surfaces an error when the hook is not ready", () => {
    const { result } = renderHook(() =>
      useRoomToneCapture(
        hookArgs({
          sink: null,
          sessionId: null,
        }),
      ),
    );
    act(() => {
      result.current.record();
    });
    expect(result.current.status).toBe("error");
    expect(result.current.error).toMatch(/joined the session.*try again/);
    expect(encode).not.toHaveBeenCalled();
  });

  it("only the latest capture clears inflight after skip", async () => {
    let releaseFirst: (() => void) | undefined;
    encode.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          releaseFirst = () =>
            resolve({
              wav: new Uint8Array(44 + 8),
              samples: new Float32Array(4).fill(0.001),
            });
        }),
    );
    encode.mockResolvedValue({
      wav: new Uint8Array(44 + 8),
      samples: new Float32Array(4).fill(0.001),
    });
    const transport = memoryUploadTransport();
    const { result } = renderHook(() =>
      useRoomToneCapture(hookArgs({ transport })),
    );
    act(() => {
      result.current.record();
    });
    act(() => {
      result.current.skip();
    });
    expect(result.current.status).toBe("skipped");
    await act(async () => {
      releaseFirst?.();
    });
    act(() => {
      result.current.record();
    });
    await waitFor(() => {
      expect(result.current.status).toBe("recorded");
    });
    expect(transport.puts).toBe(1);
  });

  it("cancels a capture in flight when it is disabled, such as a take starting", async () => {
    encode.mockImplementationOnce(
      (_stream: MediaStream, { signal }: { signal: AbortSignal }) =>
        new Promise((_resolve, reject) => {
          signal.addEventListener("abort", () => reject(signal.reason));
        }),
    );
    const { result, rerender } = renderHook(
      (props: { enabled: boolean }) =>
        useRoomToneCapture(hookArgs({ enabled: props.enabled })),
      { initialProps: { enabled: true } },
    );
    act(() => {
      result.current.record();
    });
    expect(result.current.status).toBe("capturing");
    rerender({ enabled: false });
    await waitFor(() => expect(result.current.status).toBe("idle"));
    expect(result.current.error).toBeNull();
  });

  describe("the one-minute take", () => {
    type EncodeOptions = { signal: AbortSignal; stopSignal: AbortSignal };

    /** A take that runs until stopped, then keeps `keptSec` of audio. */
    function takeStoppedAt(keptSec: number) {
      encode.mockImplementationOnce(
        (_stream: MediaStream, { signal, stopSignal }: EncodeOptions) =>
          new Promise((resolve, reject) => {
            signal.addEventListener("abort", () => reject(signal.reason));
            stopSignal.addEventListener("abort", () =>
              resolve({
                wav: new Uint8Array(44 + 8),
                samples: new Float32Array(4).fill(0.001),
                durationSec: keptSec,
              }),
            );
          }),
      );
    }

    afterEach(() => {
      vi.useRealTimers();
    });

    it("counts the minute down a second at a time", () => {
      vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"] });
      takeStoppedAt(ROOM_TONE_DURATION_SEC);
      const { result } = renderHook(() => useRoomToneCapture(hookArgs()));
      expect(result.current.clock.remainingSec).toBe(ROOM_TONE_DURATION_SEC);
      act(() => {
        result.current.record();
      });
      expect(result.current.clock).toEqual({
        remainingSec: 60,
        progress: 0,
        saving: false,
      });
      act(() => {
        vi.advanceTimersByTime(18_000);
      });
      expect(result.current.clock.remainingSec).toBe(42);
      expect(result.current.clock.progress).toBeCloseTo(0.3);
      act(() => {
        vi.advanceTimersByTime(42_000);
      });
      expect(result.current.clock.remainingSec).toBe(0);
      expect(result.current.clock.progress).toBe(1);
    });

    it("keeps a take ended early once it is long enough", async () => {
      const sink = new MemorySink();
      const transport = memoryUploadTransport();
      takeStoppedAt(ROOM_TONE_MIN_SEC);
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ sink, transport })),
      );
      act(() => {
        result.current.record();
      });
      act(() => {
        result.current.endEarly();
      });
      await waitFor(() => expect(result.current.status).toBe("recorded"));
      expect(transport.puts).toBe(1);
      expect(
        await sink.read("Sharecut Recordings/room1/room-tone/p_a.wav"),
      ).toEqual(new Uint8Array(44 + 8));
    });

    it("discards a take ended before the minimum and writes and sends nothing", async () => {
      const sink = new MemorySink();
      const transport = memoryUploadTransport();
      takeStoppedAt(ROOM_TONE_MIN_SEC - 0.5);
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ sink, transport })),
      );
      act(() => {
        result.current.record();
      });
      act(() => {
        result.current.endEarly();
      });
      await waitFor(() => expect(result.current.status).toBe("too_short"));
      expect(result.current.ready).toBe(true);
      expect(transport.puts).toBe(0);
      expect(
        await sink.read("Sharecut Recordings/room1/room-tone/p_a.wav"),
      ).toBeNull();
    });

    it("cancels back to idle, drops the take and lets a new one start", async () => {
      const transport = memoryUploadTransport();
      takeStoppedAt(ROOM_TONE_DURATION_SEC);
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => {
        result.current.record();
      });
      expect(result.current.status).toBe("capturing");
      act(() => {
        result.current.cancel();
      });
      expect(result.current.status).toBe("idle");
      expect(result.current.ready).toBe(false);
      expect(transport.puts).toBe(0);
      act(() => {
        result.current.record();
      });
      await waitFor(() => expect(result.current.status).toBe("recorded"));
    });

    it("ignores Cancel once nothing is capturing", async () => {
      const { result } = renderHook(() => useRoomToneCapture(hookArgs()));
      act(() => {
        result.current.record();
      });
      await waitFor(() => expect(result.current.status).toBe("recorded"));
      act(() => {
        result.current.cancel();
      });
      expect(result.current.status).toBe("recorded");
    });

    it("freezes the clock and says it is saving once End early is pressed", () => {
      vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"] });
      takeStoppedAt(30);
      const { result } = renderHook(() => useRoomToneCapture(hookArgs()));
      act(() => {
        result.current.record();
      });
      act(() => {
        vi.advanceTimersByTime(30_000);
      });
      expect(result.current.clock).toMatchObject({
        remainingSec: 30,
        saving: false,
      });
      act(() => {
        result.current.endEarly();
      });
      expect(result.current.clock).toMatchObject({
        remainingSec: 30,
        saving: true,
      });
      act(() => {
        vi.advanceTimersByTime(40_000);
      });
      expect(result.current.clock).toMatchObject({
        remainingSec: 30,
        saving: true,
      });
    });

    it("revokes a bed whose upload was cancelled between its two parts", async () => {
      const base = memoryUploadTransport();
      const revoke = vi.fn(async () => undefined);
      let release: () => void = () => undefined;
      let parts = 0;
      const transport = {
        ...base,
        revokeRoomTone: revoke,
        put: async (...a: Parameters<typeof base.put>) => {
          parts += 1;
          if (parts === 2) {
            await new Promise<void>((resolve) => {
              release = resolve;
            });
          }
          return base.put(...a);
        },
      };
      encode.mockResolvedValue({
        wav: new Uint8Array(44 + KEEPER_BYTES_PER_SECOND * 40),
        samples: new Float32Array(4).fill(0.001),
        durationSec: 40,
      });
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => {
        result.current.record();
      });
      await waitFor(() => expect(parts).toBe(2));
      act(() => {
        result.current.cancel();
      });
      expect(result.current.status).toBe("idle");
      await act(async () => {
        release();
      });
      await waitFor(() => expect(revoke).toHaveBeenCalledOnce());
    });

    it("revokes the earlier bed when a re-take comes out too short", async () => {
      const sink = new MemorySink();
      const transport = memoryUploadTransport();
      const revoke = vi.spyOn(transport, "revokeRoomTone");
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ sink, transport })),
      );
      act(() => {
        result.current.record();
      });
      await waitFor(() => expect(result.current.status).toBe("recorded"));
      takeStoppedAt(ROOM_TONE_MIN_SEC - 1);
      act(() => {
        result.current.record();
      });
      act(() => {
        result.current.endEarly();
      });
      await waitFor(() => expect(result.current.status).toBe("too_short"));
      expect(revoke).toHaveBeenCalledOnce();
      expect(result.current.delivery).toBe("device");
      expect(
        await sink.read("Sharecut Recordings/room1/room-tone/p_a.wav"),
      ).toBeNull();
    });

    it("removes the local bed after a write that a cancel overtook", async () => {
      const sink = new MemorySink();
      let land: () => void = () => undefined;
      const slowWrite = sink.write.bind(sink);
      sink.write = async (path, bytes) => {
        await new Promise<void>((resolve) => {
          land = resolve;
        });
        return slowWrite(path, bytes);
      };
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ sink, canUpload: false })),
      );
      act(() => {
        result.current.record();
      });
      await waitFor(() => expect(result.current.status).toBe("capturing"));
      await waitFor(() => expect(land).not.toBe(undefined));
      await act(async () => {});
      act(() => {
        result.current.cancel();
      });
      await act(async () => {
        land();
      });
      await waitFor(async () =>
        expect(
          await sink.read("Sharecut Recordings/room1/room-tone/p_a.wav"),
        ).toBeNull(),
      );
    });
  });

  describe("delivery to the project", () => {
    const wav = new Uint8Array(44 + 8).fill(7);
    const path = roomToneWavPath("room1", "p_a");
    const statusRow = (
      sha: string,
      over: Partial<
        NonNullable<RecordUploadStatus["room_tone_status"]>[number]
      > = {},
    ) => ({
      participant_id: "p_a",
      file_ack: true,
      landed: false,
      land_failed: false,
      file_sha256: sha,
      ...over,
    });
    const statusWith = (
      rows: NonNullable<RecordUploadStatus["room_tone_status"]>,
    ): RecordUploadStatus => ({
      session_id: "room1",
      segments: [],
      room_tone_status: rows,
    });
    const settle = async () => {
      for (let i = 0; i < 120; i += 1) {
        await act(async () => {
          await new Promise((resolve) => setImmediate(resolve));
        });
      }
    };
    const until = async (done: () => boolean) => {
      for (let i = 0; i < 2000 && !done(); i += 1) {
        await act(async () => {
          await new Promise((resolve) => setImmediate(resolve));
        });
      }
    };
    const advance = async (ms: number) => {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });
      await settle();
    };

    beforeEach(() => {
      encode.mockResolvedValue({
        wav,
        samples: new Float32Array(4).fill(0.001),
        durationSec: ROOM_TONE_DURATION_SEC,
      });
      vi.useFakeTimers({
        toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"],
      });
    });

    afterEach(() => {
      vi.useRealTimers();
    });

    it("shows saved only when the final reply says it landed", async () => {
      const transport = memoryUploadTransport();
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      expect(result.current.delivery).toBe("saved");
      expect(result.current.sent).toBeNull();
      expect(result.current.status).toBe("recorded");
    });

    it("says sending while the parts are on their way", async () => {
      const transport = memoryUploadTransport();
      const gate = deferred<void>();
      const put = transport.put.bind(transport);
      transport.put = async (putArgs) => {
        await gate.promise;
        return put(putArgs);
      };
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await settle();
      expect(result.current.delivery).toBe("sending");
      await act(async () => gate.resolve());
      await until(() => result.current.delivery === "saved");
      expect(result.current.delivery).toBe("saved");
    });

    it("waits for the first take when the reply is neither landed nor failed", async () => {
      const transport = memoryUploadTransport();
      transport.landOutcome = "waits";
      const status = vi.spyOn(transport, "status");
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      expect(result.current.delivery).toBe("sent");
      expect(result.current.sent).toBe("waiting");
      expect(status).not.toHaveBeenCalled();
      status.mockResolvedValue(
        statusWith([statusRow(await sha256Hex(wav), { landed: true })]),
      );
      await advance(3000);
      expect(result.current.delivery).toBe("saved");
      expect(result.current.sent).toBeNull();
    });

    it("reads the host's reason for a bed it holds", async () => {
      const transport = memoryUploadTransport();
      transport.landOutcome = "held";
      vi.spyOn(transport, "status").mockResolvedValue(statusWith([]));
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      expect(result.current.delivery).toBe("sent");
      expect(result.current.sent).toBe("held");
    });

    it("moves a held bed to kept when the host keeps the earlier one", async () => {
      const transport = memoryUploadTransport();
      transport.landOutcome = "held";
      const status = vi
        .spyOn(transport, "status")
        .mockResolvedValue(statusWith([]));
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      status.mockResolvedValue(
        statusWith([
          statusRow(await sha256Hex(wav), {
            land_conflict_reason: "room_tone_kept",
          }),
        ]),
      );
      await advance(3000);
      expect(result.current.sent).toBe("kept");
      status.mockClear();
      await advance(60_000);
      expect(status).not.toHaveBeenCalled();
    });

    it("reports a bed the host could not save, with Send again on offer", async () => {
      const transport = memoryUploadTransport();
      transport.landOutcome = "failed";
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      expect(result.current.status).toBe("error");
      expect(result.current.errorKind).toBe("land_failed");
      expect(result.current.error).toBe(ROOM_TONE_LAND_FAILED_COPY);
      expect(result.current.canResend).toBe(true);
      expect(result.current.delivery).toBe("device");
    });

    it("turns a bed the host later fails to save into the same error", async () => {
      const transport = memoryUploadTransport();
      transport.landOutcome = "waits";
      vi.spyOn(transport, "status").mockResolvedValue(
        statusWith([statusRow(await sha256Hex(wav), { land_failed: true })]),
      );
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      await advance(3000);
      expect(result.current.status).toBe("error");
      expect(result.current.errorKind).toBe("land_failed");
      expect(result.current.canResend).toBe(true);
    });

    it("keeps the bed on this device when sending fails, and sends the same bytes again", async () => {
      const sink = new MemorySink();
      const transport = memoryUploadTransport();
      const revoke = vi.spyOn(transport, "revokeRoomTone");
      const remove = vi.spyOn(sink, "remove");
      const sentBytes: Uint8Array[] = [];
      const put = transport.put.bind(transport);
      transport.put = async (putArgs) => {
        sentBytes.push(putArgs.data);
        return put(putArgs);
      };
      transport.failNext = true;
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ sink, transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      expect(result.current.status).toBe("error");
      expect(result.current.errorKind).toBe("upload_failed");
      expect(result.current.error).toBe(ROOM_TONE_UPLOAD_FAILED_COPY);
      expect(result.current.canResend).toBe(true);
      expect(await sink.read(path)).toEqual(wav);
      const removedBefore = remove.mock.calls.length;

      act(() => result.current.resend());
      await until(() => result.current.delivery === "saved");
      await settle();
      expect(result.current.status).toBe("recorded");
      expect(result.current.delivery).toBe("saved");
      expect(result.current.error).toBeNull();
      expect(result.current.errorKind).toBeNull();
      expect(sentBytes).toHaveLength(2);
      expect(sentBytes[1]).toEqual(sentBytes[0]);
      expect(revoke).not.toHaveBeenCalled();
      expect(remove).toHaveBeenCalledTimes(removedBefore);
      expect(await sink.read(path)).toEqual(wav);
      expect(encode).toHaveBeenCalledOnce();
    });

    it("resends the identical bytes after a land failure without a new take", async () => {
      const transport = memoryUploadTransport();
      transport.landOutcome = "failed";
      const shas: (string | undefined)[] = [];
      const put = transport.put.bind(transport);
      transport.put = async (putArgs) => {
        if (putArgs.final) shas.push(putArgs.fileSha256);
        return put(putArgs);
      };
      const revoke = vi.spyOn(transport, "revokeRoomTone");
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      transport.landOutcome = "landed";
      act(() => result.current.resend());
      await until(() => result.current.delivery === "saved");
      expect(result.current.delivery).toBe("saved");
      expect(shas).toHaveLength(2);
      expect(shas[0]).toBe(shas[1]);
      expect(shas[0]).toBe(await sha256Hex(wav));
      expect(revoke).not.toHaveBeenCalled();
      expect(encode).toHaveBeenCalledOnce();
    });

    it("resends from the device file after the page was reloaded", async () => {
      const sink = new MemorySink();
      await sink.write(path, wav);
      const transport = memoryUploadTransport();
      const revoke = vi.spyOn(transport, "revokeRoomTone");
      const sentBytes: Uint8Array[] = [];
      const put = transport.put.bind(transport);
      transport.put = async (putArgs) => {
        sentBytes.push(putArgs.data);
        return put(putArgs);
      };
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ sink, transport })),
      );
      act(() => result.current.resend());
      await until(() => result.current.delivery === "saved");
      await settle();
      expect(result.current.status).toBe("recorded");
      expect(result.current.delivery).toBe("saved");
      expect(sentBytes.length).toBeGreaterThan(0);
      expect(revoke).not.toHaveBeenCalled();
      expect(await sink.read(path)).toEqual(wav);
      expect(encode).not.toHaveBeenCalled();
    });

    it("says the bed is gone when the device file is missing, and only Record again is left", async () => {
      const transport = memoryUploadTransport();
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.resend());
      await settle();
      expect(result.current.status).toBe("error");
      expect(result.current.errorKind).toBe("gone");
      expect(result.current.error).toBe(ROOM_TONE_GONE_COPY);
      expect(result.current.canResend).toBe(false);
      expect(transport.puts).toBe(0);
    });

    it("does not send twice when Send again is pressed while the deferred upload is pending", async () => {
      const transport = memoryUploadTransport();
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      const before = transport.puts;
      act(() => result.current.resend());
      act(() => result.current.resend());
      await until(() => result.current.delivery === "saved");
      await settle();
      expect(transport.puts - before).toBe(1);
    });

    it("ignores a status row for other bytes", async () => {
      const transport = memoryUploadTransport();
      transport.landOutcome = "waits";
      vi.spyOn(transport, "status").mockResolvedValue(
        statusWith([statusRow("0".repeat(64), { landed: true })]),
      );
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      await advance(3000);
      expect(result.current.delivery).toBe("sent");
      expect(result.current.sent).toBe("waiting");
    });

    it("keeps what is shown when a status read fails", async () => {
      const transport = memoryUploadTransport();
      transport.landOutcome = "waits";
      const status = vi
        .spyOn(transport, "status")
        .mockRejectedValue(new Error("offline"));
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      await advance(3000);
      await advance(3000);
      expect(status).toHaveBeenCalledTimes(2);
      expect(result.current.delivery).toBe("sent");
      expect(result.current.status).toBe("recorded");
    });

    it("polls every 3 s five times, then every 15 s", async () => {
      const transport = memoryUploadTransport();
      transport.landOutcome = "waits";
      const status = vi
        .spyOn(transport, "status")
        .mockResolvedValue(statusWith([]));
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      for (let i = 0; i < 5; i += 1) {
        await advance(3000);
      }
      expect(status).toHaveBeenCalledTimes(5);
      await advance(3000);
      expect(status).toHaveBeenCalledTimes(5);
      await advance(12_000);
      expect(status).toHaveBeenCalledTimes(6);
    });

    it("asks again when the tab comes back or the network returns", async () => {
      const transport = memoryUploadTransport();
      transport.landOutcome = "waits";
      const status = vi
        .spyOn(transport, "status")
        .mockResolvedValue(statusWith([]));
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      act(() => {
        window.dispatchEvent(new Event("online"));
      });
      await settle();
      expect(status).toHaveBeenCalledTimes(1);
      act(() => {
        document.dispatchEvent(new Event("visibilitychange"));
      });
      await settle();
      expect(status).toHaveBeenCalledTimes(2);
    });

    it.each([
      [
        "a retake",
        (r: { current: ReturnType<typeof useRoomToneCapture> }) =>
          r.current.record(),
      ],
      [
        "a skip",
        (r: { current: ReturnType<typeof useRoomToneCapture> }) =>
          r.current.skip(),
      ],
    ] as const)("stops asking after %s", async (_name, act1) => {
      const transport = memoryUploadTransport();
      transport.landOutcome = "waits";
      const status = vi
        .spyOn(transport, "status")
        .mockResolvedValue(statusWith([]));
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      act(() => act1(result));
      transport.landOutcome = "landed";
      await settle();
      await advance(60_000);
      expect(status).not.toHaveBeenCalled();
    });

    it("stops asking and sets no state when unmounted", async () => {
      const transport = memoryUploadTransport();
      transport.landOutcome = "waits";
      const status = vi
        .spyOn(transport, "status")
        .mockResolvedValue(statusWith([]));
      const errors = vi.spyOn(console, "error").mockImplementation(() => {});
      const { result, unmount } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      unmount();
      await advance(60_000);
      expect(status).not.toHaveBeenCalled();
      expect(errors).not.toHaveBeenCalled();
    });

    it("stops asking when capture is disabled", async () => {
      const transport = memoryUploadTransport();
      transport.landOutcome = "waits";
      const status = vi
        .spyOn(transport, "status")
        .mockResolvedValue(statusWith([]));
      const args = hookArgs({ transport });
      const { result, rerender } = renderHook(useRoomToneCapture, {
        initialProps: args,
      });
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      rerender({ ...args, enabled: false });
      await settle();
      await advance(60_000);
      expect(status).not.toHaveBeenCalled();
    });

    it("abandons an answer that arrives after a resend", async () => {
      const transport = memoryUploadTransport();
      transport.landOutcome = "waits";
      const pending = deferred<RecordUploadStatus>();
      vi.spyOn(transport, "status").mockReturnValue(pending.promise);
      const { result } = renderHook(() =>
        useRoomToneCapture(hookArgs({ transport })),
      );
      act(() => result.current.record());
      await until(() => ["recorded", "error"].includes(result.current.status));
      await settle();
      await advance(3000);
      transport.landOutcome = "landed";
      act(() => result.current.resend());
      await act(async () =>
        pending.resolve(
          statusWith([statusRow("0".repeat(64), { land_failed: true })]),
        ),
      );
      await until(() => result.current.delivery === "saved");
      expect(result.current.status).toBe("recorded");
      expect(result.current.delivery).toBe("saved");
    });
  });
});
