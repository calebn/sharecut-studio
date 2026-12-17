import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MemorySink } from "./keeper/store";
import { ROOM_TONE_DURATION_SEC, ROOM_TONE_MIN_SEC } from "./types";
import { memoryUploadTransport } from "./upload/transport";
import { useRoomToneCapture } from "./useRoomToneCapture";

const encode = vi.fn();
const keyOf = vi.hoisted(() => vi.fn());

vi.mock("./encodeRoomTone", () => ({
  encodeRoomToneWav: (...args: unknown[]) => encode(...args),
}));

vi.mock("./roomToneDevice", async (original) => {
  const actual = await original<typeof import("./roomToneDevice")>();
  keyOf.mockImplementation(actual.inputDeviceKey);
  return { inputDeviceKey: keyOf };
});

const micOf = (deviceId: string) =>
  ({
    getAudioTracks: () => [{ getSettings: () => ({ deviceId }), label: "" }],
  }) as unknown as MediaStream;

function takeOf(durationSec: number) {
  encode.mockResolvedValue({
    wav: new Uint8Array(44 + 8),
    samples: new Float32Array(4).fill(0.001),
    durationSec,
  });
}

describe("the bed's input key", () => {
  beforeEach(() => {
    encode.mockReset();
    keyOf.mockClear();
  });

  it("is read only for a take that is kept, never for one that is too short", async () => {
    const transport = memoryUploadTransport();
    const sink = new MemorySink();
    const mic = micOf("mic-b");
    const { result } = renderHook(() =>
      useRoomToneCapture({
        enabled: true,
        canUpload: true,
        stream: mic,
        sessionId: "room1",
        participantId: "p_a",
        eligibleRound: 1,
        sink,
        transport,
      }),
    );
    await waitFor(() => expect(keyOf).toHaveBeenCalledTimes(1));

    takeOf(ROOM_TONE_MIN_SEC - 0.5);
    act(() => result.current.record());
    act(() => result.current.endEarly());
    await waitFor(() => expect(result.current.status).toBe("too_short"));
    expect(keyOf).toHaveBeenCalledTimes(1);

    takeOf(ROOM_TONE_DURATION_SEC);
    act(() => result.current.record());
    await waitFor(() => expect(result.current.delivery).toBe("saved"));
    expect(keyOf).toHaveBeenCalledTimes(2);
    expect(transport.inputDevices).toHaveLength(1);
  });
});
