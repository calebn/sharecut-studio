import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ROOM_TONE_DURATION_SEC } from "./types";
import { memoryUploadTransport } from "./upload/transport";
import { useRoomToneCapture } from "./useRoomToneCapture";
import type { RoomToneConfirmOutcome } from "./useRoomToneConfirm";

const confirm = vi.hoisted(() => ({
  onOutcome: null as null | ((outcome: RoomToneConfirmOutcome) => void),
}));

vi.mock("./useRoomToneConfirm", () => ({
  useRoomToneConfirm: (args: {
    onOutcome: (outcome: RoomToneConfirmOutcome) => void;
  }) => {
    confirm.onOutcome = args.onOutcome;
  },
}));

vi.mock("./encodeRoomTone", () => ({
  encodeRoomToneWav: async () => ({
    wav: new Uint8Array(44 + 8).fill(7),
    samples: new Float32Array(4).fill(0.001),
    durationSec: ROOM_TONE_DURATION_SEC,
  }),
}));

describe("useRoomToneCapture confirm outcomes", () => {
  it("ignores an outcome for bytes that are no longer the ones being watched", async () => {
    const transport = memoryUploadTransport();
    transport.landOutcome = "waits";
    const { result } = renderHook(() =>
      useRoomToneCapture({
        enabled: true,
        canUpload: true,
        stream: {} as MediaStream,
        sessionId: "room1",
        participantId: "p_a",
        sink: {
          read: async () => null,
          write: async () => undefined,
          remove: async () => undefined,
        } as never,
        transport,
      }),
    );
    act(() => result.current.record());
    await vi.waitFor(() => expect(result.current.delivery).toBe("sent"));
    act(() => confirm.onOutcome?.({ kind: "failed", sha256: "0".repeat(64) }));
    expect(result.current.delivery).toBe("sent");
    expect(result.current.status).toBe("recorded");
  });
});
