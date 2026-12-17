import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { useRoomToneMicSwitch } from "./useRoomToneMicSwitch";

function streamOf(deviceId: string): MediaStream {
  const track = { getSettings: () => ({ deviceId }), label: "" };
  return { getAudioTracks: () => [track] } as unknown as MediaStream;
}

const IDS = { sessionId: "s1", participantId: "p1" };

describe("useRoomToneMicSwitch", () => {
  it("names the input the bed was recorded on", async () => {
    const mic = streamOf("a");
    const { result } = renderHook(() =>
      useRoomToneMicSwitch({ stream: mic, recorded: true, ...IDS }),
    );
    let key: string | null = null;
    await act(async () => {
      key = await result.current.noteBed(mic);
    });
    expect(key).toMatch(/^[0-9a-f]{32}$/);
    expect(result.current.bedDevice.current).toBe(key);
    expect(result.current.switched).toBe(false);
  });

  it("asks once the live input differs from the bed's, and Keep silences it for that input", async () => {
    const first = streamOf("a");
    const second = streamOf("b");
    const { result, rerender } = renderHook(
      ({ stream }) => useRoomToneMicSwitch({ stream, recorded: true, ...IDS }),
      { initialProps: { stream: first } },
    );
    await act(async () => {
      await result.current.noteBed(first);
    });

    rerender({ stream: second });
    await waitFor(() => expect(result.current.switched).toBe(true));

    act(() => result.current.keep());
    expect(result.current.switched).toBe(false);

    rerender({ stream: first });
    await waitFor(() => expect(result.current.switched).toBe(false));
    rerender({ stream: second });
    await waitFor(() => expect(result.current.switched).toBe(false));
  });

  it("does not ask before a bed is recorded or while it is not recorded", async () => {
    const first = streamOf("a");
    const second = streamOf("b");
    const { result, rerender } = renderHook(
      ({ stream, recorded }) =>
        useRoomToneMicSwitch({ stream, recorded, ...IDS }),
      { initialProps: { stream: first, recorded: true } },
    );
    rerender({ stream: second, recorded: true });
    await act(async () => undefined);
    expect(result.current.switched).toBe(false);

    await act(async () => {
      await result.current.noteBed(first);
    });
    await waitFor(() => expect(result.current.switched).toBe(true));
    rerender({ stream: second, recorded: false });
    expect(result.current.switched).toBe(false);
  });

  it("a new bed on the live input ends the question, and forgetting drops it", async () => {
    const first = streamOf("a");
    const second = streamOf("b");
    const { result, rerender } = renderHook(
      ({ stream }) => useRoomToneMicSwitch({ stream, recorded: true, ...IDS }),
      { initialProps: { stream: first } },
    );
    await act(async () => {
      await result.current.noteBed(first);
    });
    rerender({ stream: second });
    await waitFor(() => expect(result.current.switched).toBe(true));

    await act(async () => {
      await result.current.noteBed(second);
    });
    expect(result.current.switched).toBe(false);

    rerender({ stream: first });
    await waitFor(() => expect(result.current.switched).toBe(true));
    act(() => result.current.forgetBed());
    expect(result.current.switched).toBe(false);
    expect(result.current.bedDevice.current).toBeNull();
  });
});
