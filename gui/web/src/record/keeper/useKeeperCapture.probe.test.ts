import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { parseWavHeader } from "../../audio/wavHeader";
import { recordSnapshot } from "../../test/fixtures";
import { MemorySink } from "./store";
import { useKeeperCapture } from "./useKeeperCapture";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
type State = "recording" | "paused" | "stopped";
async function room(startState: State = "recording") {
  let now = 1000;
  vi.spyOn(performance, "now").mockImplementation(() => now);
  const inputs: ReadableStreamDefaultController<Partial<AudioData>>[] = [];
  vi.stubGlobal(
    "MediaStreamTrackProcessor",
    class {
      readable = new ReadableStream<Partial<AudioData>>({
        start(c) {
          inputs.push(c);
        },
      });
    },
  );
  const track = { readyState: "live", getSettings: () => ({ groupId: "mic" }) };
  const newStream = () =>
    ({ getAudioTracks: () => [track] }) as unknown as MediaStream;
  const stream = newStream();
  const sink = new MemorySink();
  const snap = recordSnapshot({ session_id: "room1", recording_ms: 0 });
  const hook = renderHook(
    ({ muted, state, stream }) =>
      useKeeperCapture({
        enabled: true,
        role: "guest",
        muted,
        consented: true,
        stream,
        sink,
        participantId: "p_g",
        snapshot: { ...snap, state },
      }),
    { initialProps: { muted: false, state: startState, stream } },
  );
  await waitFor(() => expect(inputs).toHaveLength(1));
  async function settle() {
    await act(async () => {
      await new Promise((r) => setTimeout(r, 5));
    });
  }
  return {
    hook,
    files(marker?: number) {
      return [...sink.files]
        .filter(([p]) => p.endsWith(".wav"))
        .map(([, s]) => {
          const h = parseWavHeader(s.buffer);
          const pcm = new Int16Array(s.buffer, h.dataOffset, h.dataSize / 2);
          return [
            pcm.length,
            pcm.filter((n) => (marker === undefined ? n !== 0 : n === marker))
              .length,
          ];
        });
    },
    async at(ms: number) {
      now = 1000 + ms;
      await settle();
    },
    async gate(ms: number, state: State = "recording", muted = false) {
      now = 1000 + ms;
      hook.rerender({ muted, state, stream });
      await settle();
    },
    async switchMic(ms: number) {
      now = 1000 + ms;
      hook.rerender({
        muted: false,
        state: "recording",
        stream: newStream(),
      });
      await waitFor(() => expect(inputs).toHaveLength(2));
    },
    async packet(ms: number, rate = 48000, source = 0) {
      const n = 480;
      inputs[source]!.enqueue({
        timestamp: (1000 + ms) * 1000,
        sampleRate: rate,
        numberOfFrames: n,
        numberOfChannels: 1,
        copyTo: (dst) => {
          if (dst instanceof Float32Array) dst.fill(source === 0 ? 0.25 : 0.5);
        },
        close: () => {},
      });
      await settle();
    },
  };
}
it("retains prefix of verified packet on mute while first read pending", async () => {
  const r = await room();
  await r.gate(5, "recording", true);
  await r.at(20);
  await r.packet(0);
  await r.gate(20, "stopped", true);
  await r.packet(10);
  await waitFor(() =>
    expect(r.hook.result.current.recordingLocally).toBe(false),
  );
  expect(r.files()).toEqual([[960, 240]]);
});
it("warns on a gap spanning paused and active state", async () => {
  const r = await room("paused");
  await r.at(10);
  await r.packet(0);
  await r.at(20);
  await r.packet(10, 0);
  await r.gate(20);
  await r.at(30);
  await r.packet(20, 0);
  await r.at(40);
  await r.packet(30);
  await r.gate(40, "stopped");
  await waitFor(() =>
    expect(r.hook.result.current.recordingLocally).toBe(false),
  );
  expect(r.hook.result.current.incompleteTakes).toEqual([0]);
});
it("drains a delayed first packet spanning leave", async () => {
  const r = await room();
  await r.at(5);
  r.hook.unmount();
  await r.at(20);
  await r.packet(0);
  await waitFor(() => expect(r.files()).toEqual([[240, 240]]));
});

it("keeps the incoming microphone's pre-switch prefix out of the earlier file", async () => {
  const r = await room();
  await r.at(10);
  await r.packet(0);
  await r.switchMic(15);
  await r.at(20);
  await r.packet(10, 48000, 1);
  await r.packet(10);
  await r.at(30);
  await r.packet(20, 48000, 1);
  r.hook.unmount();
  await waitFor(() =>
    expect(r.files(8192)).toEqual([
      [720, 720],
      [720, 0],
    ]),
  );
  expect(r.files(16384)).toEqual([
    [720, 0],
    [720, 720],
  ]);
});

it.each([10, 300])(
  "marks %i ms missing before the first microphone packet and keeps that packet",
  async (delay) => {
    const r = await room();
    await r.at(delay + 10);
    await r.packet(delay);
    await r.gate(delay + 10, "stopped");
    await waitFor(() =>
      expect(r.hook.result.current.recordingLocally).toBe(false),
    );
    expect(r.files(8192)).toEqual([[480, 480]]);
    expect(r.hook.result.current.incompleteTakes).toEqual([0]);
  },
);

it("does not warn when only paused time preceded the first packet", async () => {
  const r = await room("paused");
  await r.gate(300);
  await r.at(310);
  await r.packet(300);
  await r.gate(310, "stopped");
  await waitFor(() =>
    expect(r.hook.result.current.recordingLocally).toBe(false),
  );
  expect(r.files(8192)).toEqual([[480, 480]]);
  expect(r.hook.result.current.incompleteTakes).toBeUndefined();
});

it("does not warn for a late first delivery that still covers the gate", async () => {
  const r = await room();
  await r.gate(10, "stopped");
  await r.at(310);
  await r.packet(0);
  await waitFor(() =>
    expect(r.hook.result.current.recordingLocally).toBe(false),
  );
  expect(r.files(8192)).toEqual([[480, 480]]);
  expect(r.hook.result.current.incompleteTakes).toBeUndefined();
});
