import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  MemorySink,
  roomToneDevicePath,
  roomToneWavPath,
} from "./keeper/store";
import { ROOM_TONE_DURATION_SEC } from "./types";
import { memoryUploadTransport } from "./upload/transport";
import { useRoomToneCapture } from "./useRoomToneCapture";

const encode = vi.fn();

vi.mock("./encodeRoomTone", () => ({
  encodeRoomToneWav: (...args: unknown[]) => encode(...args),
}));

const micOf = (deviceId: string) =>
  ({
    getAudioTracks: () => [{ getSettings: () => ({ deviceId }), label: "" }],
  }) as unknown as MediaStream;

function hookArgs(
  sink: MemorySink,
  transport: ReturnType<typeof memoryUploadTransport>,
  stream: MediaStream,
): Parameters<typeof useRoomToneCapture>[0] {
  return {
    enabled: true,
    canUpload: true,
    stream,
    sessionId: "room1",
    participantId: "p_a",
    eligibleRound: 1,
    sink,
    transport,
  };
}

describe("the bed's input after a page reload", () => {
  beforeEach(() => {
    encode.mockReset();
    encode.mockResolvedValue({
      wav: new Uint8Array(44 + 8),
      samples: new Float32Array(4).fill(0.001),
      durationSec: ROOM_TONE_DURATION_SEC,
    });
  });

  it("sends the key the bed was recorded on when it is sent again after the reload", async () => {
    const sink = new MemorySink();
    const transport = memoryUploadTransport();
    const first = renderHook(() =>
      useRoomToneCapture(hookArgs(sink, transport, micOf("mic-a"))),
    );
    transport.failNext = true;
    act(() => first.result.current.record());
    await waitFor(() => expect(first.result.current.status).toBe("error"));
    expect(transport.inputDevices).toHaveLength(0);
    first.unmount();

    const second = renderHook(() =>
      useRoomToneCapture(hookArgs(sink, transport, micOf("mic-a"))),
    );
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    act(() => second.result.current.resend());
    await waitFor(() => expect(second.result.current.delivery).toBe("saved"));
    expect(transport.inputDevices.at(-1)).toMatch(/^[0-9a-f]{32}$/);
  });

  it("sends no key when the saved one belongs to other bytes", async () => {
    const sink = new MemorySink();
    const transport = memoryUploadTransport();
    const first = renderHook(() =>
      useRoomToneCapture(hookArgs(sink, transport, micOf("mic-a"))),
    );
    transport.failNext = true;
    act(() => first.result.current.record());
    await waitFor(() => expect(first.result.current.status).toBe("error"));
    first.unmount();
    await sink.write(
      roomToneWavPath("room1", "p_a"),
      new Uint8Array(44 + 16).fill(7),
    );

    const second = renderHook(() =>
      useRoomToneCapture(hookArgs(sink, transport, micOf("mic-a"))),
    );
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    act(() => second.result.current.resend());
    await waitFor(() => expect(second.result.current.delivery).toBe("saved"));
    expect(transport.inputDevices.at(-1)).toBeUndefined();
  });

  it("drops the saved key with the bed", async () => {
    const sink = new MemorySink();
    const transport = memoryUploadTransport();
    const { result } = renderHook(() =>
      useRoomToneCapture(hookArgs(sink, transport, micOf("mic-a"))),
    );
    act(() => result.current.record());
    await waitFor(() => expect(result.current.delivery).toBe("saved"));
    expect(await sink.read(roomToneDevicePath("room1", "p_a"))).not.toBeNull();
    await act(async () => {
      result.current.skip();
    });
    await waitFor(async () =>
      expect(await sink.read(roomToneDevicePath("room1", "p_a"))).toBeNull(),
    );
  });
});
