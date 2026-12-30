import { afterEach, describe, expect, it, vi } from "vitest";
import { encodeRoomToneWav } from "./encodeRoomTone";
import { subscribeMicPcm } from "./keeper/graph";
import { KEEPER_SAMPLE_RATE } from "./keeper/pcm";

vi.mock("./keeper/graph", () => ({
  subscribeMicPcm: vi.fn(
    async (
      _stream,
      onPcm: (pcm: Float32Array, rate: number, at: number) => void,
    ) => {
      onPcm(
        new Float32Array(KEEPER_SAMPLE_RATE).fill(0.01),
        KEEPER_SAMPLE_RATE,
        0,
      );
      return {
        stop: () => undefined,
        resume: async () => "running" as AudioContextState,
      };
    },
  ),
}));

const e2eWindow = window as Window & {
  __SHARECUT_E2E?: boolean;
  __SHARECUT_E2E_ROOM_TONE_PCM?: boolean;
};

afterEach(() => {
  e2eWindow.__SHARECUT_E2E = undefined;
  e2eWindow.__SHARECUT_E2E_ROOM_TONE_PCM = undefined;
  window.history.replaceState({}, "", "/");
  vi.clearAllMocks();
});

describe("encodeRoomToneWav", () => {
  it("encodes a PCM WAV of the asked length from the keeper tap", async () => {
    const encoded = await encodeRoomToneWav({} as MediaStream, {
      durationSec: 1,
    });
    expect(encoded.wav.byteLength).toBeGreaterThan(44);
    expect(encoded.samples.length).toBe(KEEPER_SAMPLE_RATE);
    expect(subscribeMicPcm).toHaveBeenCalledOnce();
  });

  it("uses deterministic PCM only for the room-tone E2E harness", async () => {
    e2eWindow.__SHARECUT_E2E = true;
    e2eWindow.__SHARECUT_E2E_ROOM_TONE_PCM = true;
    window.history.replaceState({}, "", "?e2e=1");

    const encoded = await encodeRoomToneWav({} as MediaStream);

    expect(encoded.wav.byteLength).toBe(5_760_044);
    expect(encoded.samples).toHaveLength(2_880_000);
    expect(subscribeMicPcm).not.toHaveBeenCalled();
  });

  it("stops the tap even when samples arrive during attach", async () => {
    const stop = vi.fn();
    vi.mocked(subscribeMicPcm).mockImplementationOnce(
      async (
        _stream,
        onPcm: (pcm: Float32Array, rate: number, at: number) => void,
      ) => {
        onPcm(
          new Float32Array(KEEPER_SAMPLE_RATE).fill(0.01),
          KEEPER_SAMPLE_RATE,
          0,
        );
        return { stop, resume: async () => "running" as AudioContextState };
      },
    );
    await encodeRoomToneWav({} as MediaStream, { durationSec: 1 });
    expect(stop).toHaveBeenCalled();
  });

  it("keeps what was captured when it is ended early", async () => {
    const stop = vi.fn();
    const ender = new AbortController();
    vi.mocked(subscribeMicPcm).mockImplementationOnce(
      async (
        _stream,
        onPcm: (pcm: Float32Array, rate: number, at: number) => void,
      ) => {
        onPcm(
          new Float32Array(KEEPER_SAMPLE_RATE * 12).fill(0.01),
          KEEPER_SAMPLE_RATE,
          0,
        );
        queueMicrotask(() => ender.abort());
        return { stop, resume: async () => "running" as AudioContextState };
      },
    );
    const encoded = await encodeRoomToneWav({} as MediaStream, {
      stopSignal: ender.signal,
    });
    expect(encoded.durationSec).toBe(12);
    expect(encoded.samples.length).toBe(KEEPER_SAMPLE_RATE * 12);
    expect(encoded.wav.byteLength).toBe(44 + KEEPER_SAMPLE_RATE * 12 * 2);
    expect(stop).toHaveBeenCalled();
  });

  it("defaults to one minute", async () => {
    vi.mocked(subscribeMicPcm).mockImplementationOnce(
      async (
        _stream,
        onPcm: (pcm: Float32Array, rate: number, at: number) => void,
      ) => {
        onPcm(
          new Float32Array(KEEPER_SAMPLE_RATE * 75).fill(0.01),
          KEEPER_SAMPLE_RATE,
          0,
        );
        return {
          stop: () => undefined,
          resume: async () => "running" as AudioContextState,
        };
      },
    );
    const encoded = await encodeRoomToneWav({} as MediaStream);
    expect(encoded.durationSec).toBe(60);
    expect(encoded.wav.byteLength).toBe(44 + KEEPER_SAMPLE_RATE * 60 * 2);
  });

  it("rejects when aborted before samples arrive", async () => {
    const stop = vi.fn();
    const controller = new AbortController();
    vi.mocked(subscribeMicPcm).mockImplementationOnce(async () => {
      controller.abort();
      return { stop, resume: async () => "running" as AudioContextState };
    });
    await expect(
      encodeRoomToneWav({} as MediaStream, {
        durationSec: 3,
        signal: controller.signal,
      }),
    ).rejects.toMatchObject({ name: "AbortError" });
    expect(stop).toHaveBeenCalled();
  });

  it("times out if samples never arrive", async () => {
    vi.useFakeTimers();
    const stop = vi.fn();
    vi.mocked(subscribeMicPcm).mockImplementationOnce(async () => ({
      stop,
      resume: async () => "running" as AudioContextState,
    }));
    const pending = encodeRoomToneWav({} as MediaStream, { durationSec: 1 });
    const expectation = expect(pending).rejects.toThrow(/timed out/);
    await vi.advanceTimersByTimeAsync(2000);
    await expectation;
    expect(stop).toHaveBeenCalled();
    vi.useRealTimers();
  });
});
