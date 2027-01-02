import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { parseWavHeader } from "../../audio/wavHeader";
import { encodeRoomToneWav } from "../encodeRoomTone";
import { dropPendingOpen, subscribeMicPcm } from "./graph";
import { KeeperSession } from "./session";
import { MemorySink } from "./store";

type FakeWorklet = {
  port: { onmessage: unknown; postMessage: ReturnType<typeof vi.fn> };
};
const nodes: FakeWorklet[] = [];
let contexts = 0;
type FakeCtx = {
  state: string;
  onstatechange: (() => void) | null;
  resume: () => Promise<void>;
};
const opened: FakeCtx[] = [];
const closeSpy = vi.fn(async (): Promise<void> => undefined);

function install(rejects: number) {
  let left = rejects;
  class Ctx {
    constructor() {
      contexts += 1;
      opened.push(this);
    }
    state = "suspended";
    onstatechange: (() => void) | null = null;
    sampleRate = 48000;
    destination = {};
    audioWorklet = { addModule: vi.fn(async () => undefined) };
    async resume() {
      if (left > 0) {
        left -= 1;
        throw new Error("blocked");
      }
      this.state = "running";
    }
    close = closeSpy;
    createMediaStreamSource() {
      return { connect: () => undefined, disconnect: () => undefined };
    }
    createGain() {
      return {
        gain: { value: 1 },
        connect: () => undefined,
        disconnect: () => undefined,
      };
    }
  }
  class Worklet {
    port = { onmessage: null as unknown, postMessage: vi.fn() };
    constructor() {
      nodes.push(this);
    }
    connect() {
      return undefined;
    }
    disconnect() {
      return undefined;
    }
  }
  vi.stubGlobal("AudioContext", Ctx);
  vi.stubGlobal("AudioWorkletNode", Worklet);
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  nodes.length = 0;
  opened.length = 0;
  contexts = 0;
  closeSpy.mockReset();
  closeSpy.mockImplementation(async () => undefined);
});

let stream = {} as MediaStream;
beforeEach(() => {
  stream = {} as MediaStream;
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.stubGlobal("performance", { timeOrigin: 0, now: () => Date.now() });
});
const emit = (
  node: FakeWorklet | undefined,
  data: Float32Array,
  capturedAt = 1234,
) => {
  if (!node) throw new Error("No worklet node");
  (node.port.onmessage as (e: { data: unknown }) => void)({
    data: { pcm: data, capturedAt },
  });
};

describe("subscribeMicPcm", () => {
  it("fences queued worklet packets across clock steps without interrupting room tone", async () => {
    install(0);
    vi.setSystemTime(9200);
    let elapsed = 200;
    vi.stubGlobal("performance", { timeOrigin: 10000, now: () => elapsed });
    const keeper = vi.fn();
    const tone = vi.fn();
    const missing = vi.fn();
    await subscribeMicPcm(stream, keeper, "keeper", missing);
    await subscribeMicPcm(stream, tone, "room-tone");
    const node = nodes[0];
    if (!node) throw new Error("No worklet node");
    const ack = (fence: number) =>
      (node.port.onmessage as (e: { data: unknown }) => void)({
        data: { fence },
      });
    const data = new Float32Array(128);
    emit(node, data, 9150);
    expect(keeper).toHaveBeenCalledWith(data, 48000, 10150 - data.length / 48);
    elapsed = 400;
    vi.setSystemTime(9100);
    emit(node, data, 9050);
    expect(node.port.postMessage).toHaveBeenCalledWith({ fence: 1 });
    emit(node, data, 9100);
    expect(keeper).toHaveBeenCalledOnce();
    expect(tone).toHaveBeenLastCalledWith(data, 48000, 9100);
    expect(missing).toHaveBeenCalledOnce();
    ack(1);
    elapsed = 410;
    vi.setSystemTime(9110);
    emit(node, data, 9105);
    expect(keeper).toHaveBeenLastCalledWith(
      data,
      48000,
      10405 - data.length / 48,
    );
    vi.setSystemTime(19110);
    emit(node, data, 9110);
    ack(1);
    emit(node, data, 19110);
    expect(keeper).toHaveBeenCalledTimes(2);
    expect(missing).toHaveBeenCalledTimes(2);
    ack(2);
    emit(node, data, 19110);
    expect(keeper).toHaveBeenLastCalledWith(
      data,
      48000,
      10410 - data.length / 48,
    );
    expect(tone).toHaveBeenCalledTimes(7);
  });
  it("does not deliver invalid or reversed keeper times to an eligible window", async () => {
    install(0);
    const keeper = vi.fn();
    const missing = vi.fn();
    await subscribeMicPcm(stream, keeper, "keeper", missing);
    const data = new Float32Array(128);
    emit(nodes[0], data, 1000);
    emit(nodes[0], data, 900);
    emit(nodes[0], data, Number.NaN);
    emit(nodes[0], data, Date.now() + 1000);
    emit(nodes[0], data, 1010);
    expect(missing).toHaveBeenCalledOnce();
    expect(keeper.mock.calls.map((args) => args[2])).toEqual([
      1000 - data.length / 48,
      1010 - data.length / 48,
    ]);
  });
  it("reports only a drain that timed out waiting for the permitted tail", async () => {
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"] });
    install(0);
    const tap = await subscribeMicPcm(stream, vi.fn(), "keeper");
    const timedOut = vi.fn();
    const arrived = tap.drain?.(1234, timedOut);
    const missing = tap.drain?.(1240, timedOut);
    emit(nodes[0], new Float32Array(4));
    await arrived;
    await vi.advanceTimersByTimeAsync(499);
    expect(timedOut).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    await missing;
    expect(timedOut).toHaveBeenCalledOnce();
    const cancelled = tap.drain?.(1250, timedOut);
    tap.stop();
    await cancelled;
    await vi.advanceTimersByTimeAsync(500);
    expect(timedOut).toHaveBeenCalledOnce();
  });
  it("opens despite rejected resumes and resume() recovers", async () => {
    install(2);
    const tap = await subscribeMicPcm(stream, () => undefined, "keeper");
    expect(await tap.resume()).toBe("running");
  });
  it("reports suspended without throwing", async () => {
    install(Number.POSITIVE_INFINITY);
    const tap = await subscribeMicPcm(stream, () => undefined, "keeper");
    expect(await tap.resume()).toBe("suspended");
  });
  it("forwards pcm and stop cleans up", async () => {
    install(0);
    const onPcm = vi.fn();
    const tap = await subscribeMicPcm(stream, onPcm, "keeper");
    const data = new Float32Array(4);
    const node = nodes[0];
    if (!node) throw new Error("No worklet node");
    emit(node, data);
    expect(onPcm).toHaveBeenCalledWith(data, 48000, 1_234 - data.length / 48);
    tap.stop();
    expect(node.port.onmessage).toBeNull();
    expect(closeSpy).toHaveBeenCalled();
  });
  it("swallows a rejected close on a double stop", async () => {
    install(0);
    closeSpy.mockRejectedValue(new DOMException("closed", "InvalidStateError"));
    const tap = await subscribeMicPcm(stream, () => undefined, "keeper");
    tap.stop();
    tap.stop();
    await Promise.resolve();
    expect(closeSpy).toHaveBeenCalledTimes(1);
  });
  describe("shared by two subscribers on one stream", () => {
    it("builds one context and worklet", async () => {
      install(0);
      await subscribeMicPcm(stream, () => undefined, "keeper");
      await subscribeMicPcm(stream, () => undefined, "room-tone");
      expect(contexts).toBe(1);
      expect(nodes).toHaveLength(1);
    });
    it("fans each chunk out to every subscriber", async () => {
      install(0);
      const a = vi.fn();
      const b = vi.fn();
      await subscribeMicPcm(stream, a, "keeper");
      await subscribeMicPcm(stream, b, "room-tone");
      const data = new Float32Array(4);
      emit(nodes[0], data);
      expect(a).toHaveBeenCalledWith(data, 48000, 1_234 - data.length / 48);
      expect(b).toHaveBeenCalledWith(data, 48000, 1_234);
    });
    it("keeps feeding the later subscriber when an earlier one throws", async () => {
      install(0);
      const later = vi.fn();
      await subscribeMicPcm(
        stream,
        () => {
          throw new Error("collector failed");
        },
        "room-tone",
      );
      await subscribeMicPcm(stream, later, "keeper");
      const data = new Float32Array(4);
      emit(nodes[0], data);
      expect(later).toHaveBeenCalledWith(data, 48000, 1_234 - data.length / 48);
    });
    it("keeps the second flowing and closes nothing after the first stops", async () => {
      install(0);
      const a = vi.fn();
      const b = vi.fn();
      const first = await subscribeMicPcm(stream, a, "keeper");
      await subscribeMicPcm(stream, b, "room-tone");
      first.stop();
      emit(nodes[0], new Float32Array(2));
      expect(a).not.toHaveBeenCalled();
      expect(b).toHaveBeenCalledOnce();
      expect(closeSpy).not.toHaveBeenCalled();
    });
    it("closes once when the last subscriber stops, even on a double stop", async () => {
      install(0);
      const first = await subscribeMicPcm(stream, () => undefined, "keeper");
      const second = await subscribeMicPcm(
        stream,
        () => undefined,
        "room-tone",
      );
      first.stop();
      second.stop();
      second.stop();
      first.stop();
      expect(closeSpy).toHaveBeenCalledTimes(1);
    });
    it("opens a fresh context for a subscriber after the last one left", async () => {
      install(0);
      const first = await subscribeMicPcm(stream, () => undefined, "keeper");
      first.stop();
      await subscribeMicPcm(stream, () => undefined, "keeper");
      expect(contexts).toBe(2);
    });
    it("joins a context that is still opening", async () => {
      install(0);
      const [a, b] = await Promise.all([
        subscribeMicPcm(stream, () => undefined, "keeper"),
        subscribeMicPcm(stream, () => undefined, "room-tone"),
      ]);
      expect(contexts).toBe(1);
      a.stop();
      b.stop();
      expect(closeSpy).toHaveBeenCalledTimes(1);
    });
  });
  it("opens a fresh context for a new subscriber after the browser closed the shared one", async () => {
    install(0);
    const keeper = vi.fn();
    await subscribeMicPcm(stream, keeper, "keeper");
    const first = opened[0];
    if (!first) throw new Error("No context");
    first.state = "closed";
    first.onstatechange?.();
    const tone = vi.fn();
    const later = await subscribeMicPcm(stream, tone, "room-tone");
    expect(contexts).toBe(2);
    expect(await later.resume()).toBe("running");
    const data = new Float32Array(2);
    emit(nodes[1], data);
    expect(tone).toHaveBeenCalledWith(data, 48000, 1_234);
    expect(keeper).not.toHaveBeenCalled();
  });
  it("drops a context that resume() finds closed even without a statechange", async () => {
    install(0);
    const tap = await subscribeMicPcm(stream, () => undefined, "keeper");
    const first = opened[0];
    if (!first) throw new Error("No context");
    first.state = "closed";
    first.resume = async () => {
      throw new DOMException("closed", "InvalidStateError");
    };
    expect(await tap.resume()).toBe("closed");
    await subscribeMicPcm(stream, () => undefined, "room-tone");
    expect(contexts).toBe(2);
  });
  it("keeps sharing a context that was only suspended", async () => {
    install(0);
    await subscribeMicPcm(stream, () => undefined, "keeper");
    const first = opened[0];
    if (!first) throw new Error("No context");
    first.state = "suspended";
    first.onstatechange?.();
    await subscribeMicPcm(stream, () => undefined, "room-tone");
    expect(contexts).toBe(1);
  });
  it("leaves the fresh context open when the last subscriber of the closed one stops", async () => {
    install(0);
    const old = await subscribeMicPcm(stream, () => undefined, "keeper");
    const first = opened[0];
    if (!first) throw new Error("No context");
    first.state = "closed";
    first.onstatechange?.();
    await subscribeMicPcm(stream, () => undefined, "room-tone");
    old.stop();
    await subscribeMicPcm(stream, () => undefined, "keeper");
    expect(contexts).toBe(2);
  });
  it("retries with a fresh context after a failed open", async () => {
    install(0);
    vi.stubGlobal(
      "AudioWorkletNode",
      class {
        constructor() {
          throw new Error("worklet failed");
        }
      },
    );
    await expect(
      subscribeMicPcm(stream, () => undefined, "keeper"),
    ).rejects.toThrow("worklet failed");
    install(0);
    await subscribeMicPcm(stream, () => undefined, "keeper");
    expect(contexts).toBe(2);
  });
  it("dropping a stuck open rejects everyone waiting on it", async () => {
    install(0);
    vi.stubGlobal(
      "AudioContext",
      class {
        onstatechange = null;
        resume = () => new Promise<void>(() => {});
        close = closeSpy;
      },
    );
    const waiting = [
      subscribeMicPcm(stream, () => undefined, "keeper"),
      subscribeMicPcm(stream, () => undefined, "room-tone"),
    ];
    dropPendingOpen(stream);
    for (const tap of waiting) {
      await expect(tap).rejects.toMatchObject({ name: "AbortError" });
    }
    expect(closeSpy).toHaveBeenCalledOnce();
  });
  it("dropping leaves an open tap shared and running", async () => {
    install(0);
    const onPcm = vi.fn();
    await subscribeMicPcm(stream, onPcm, "keeper");
    dropPendingOpen(stream);
    await subscribeMicPcm(stream, () => undefined, "room-tone");
    emit(nodes[0], new Float32Array(2));
    expect(onPcm).toHaveBeenCalledOnce();
    expect(contexts).toBe(1);
    expect(closeSpy).not.toHaveBeenCalled();
  });
  it("room tone aborted at take start leaves keeper PCM flowing with no close", async () => {
    install(0);
    const keeper = vi.fn();
    await subscribeMicPcm(stream, keeper, "keeper");
    const abort = new AbortController();
    const tone = encodeRoomToneWav(stream, { signal: abort.signal });
    await vi.waitFor(() => expect(nodes).toHaveLength(1));
    await Promise.resolve();
    abort.abort();
    await expect(tone).rejects.toMatchObject({ name: "AbortError" });
    const data = new Float32Array(3);
    emit(nodes[0], data);
    expect(keeper).toHaveBeenCalledWith(data, 48000, 1_234 - data.length / 48);
    expect(closeSpy).not.toHaveBeenCalled();
    expect(contexts).toBe(1);
  });
});

const gate = {
  role: "guest",
  sessionId: "room",
  participantId: "p_g",
  takeIndex: 0,
  streamAvailable: true,
  consented: true,
  recordingMs: 0,
  muted: false,
  roomState: "recording",
} as const;

it("never moves a completed muted worklet packet past unmute when delivery stalls", async () => {
  install(0);
  vi.setSystemTime(9990);
  const sink = new MemorySink();
  const session = new KeeperSession(sink);
  const tap = await subscribeMicPcm(
    stream,
    (p, r, t) => session.push(p, r, t),
    "keeper",
    (from, until) => session.captureGap(from, until),
  );
  session.attachDrain(tap.drain);
  await session.apply({ ...gate, muted: true }, 9990);
  vi.setSystemTime(10001);
  const enabling = session.apply(gate, 10001);
  vi.setSystemTime(10004);
  emit(nodes[0], new Float32Array(128).fill(0.25), 10000);
  emit(nodes[0], new Float32Array(128).fill(0.5), 10004);
  await enabling;
  await session.dispose(10004);
  tap.stop();
  const wav = [...sink.files].find(([path]) => path.endsWith(".wav"))![1];
  const h = parseWavHeader(wav.buffer);
  const samples = new Int16Array(wav.buffer, h.dataOffset, h.dataSize / 2);
  expect(samples).toEqual(new Int16Array(256).fill(16384, 128));
});

it.each(["suspended", "interrupted"])(
  "splits at a short %s interval after draining queued keeper audio, leaving room tone alone",
  async (state) => {
    install(0);
    vi.setSystemTime(9990);
    const sink = new MemorySink();
    const missing = vi.fn();
    const session = new KeeperSession(sink, undefined, {
      onIncomplete: missing,
    });
    const gap = vi.fn((from?: number, until?: number) =>
      session.captureGap(from, until),
    );
    const tap = await subscribeMicPcm(
      stream,
      (p, r, t) => session.push(p, r, t),
      "keeper",
      gap,
    );
    const tone = vi.fn();
    const toneGap = vi.fn();
    const other = await subscribeMicPcm(stream, tone, "room-tone", toneGap);
    session.attachDrain(tap.drain);
    await session.apply(gate, 9990);
    const ctx = opened[0]!;
    const block = new Float32Array(128).fill(0.25);
    vi.setSystemTime(10000);
    emit(nodes[0], block, 9993);
    ctx.state = state;
    ctx.onstatechange?.();
    vi.setSystemTime(10300);
    ctx.state = "running";
    ctx.onstatechange?.();
    emit(nodes[0], new Float32Array(128).fill(0.375), 10000);
    expect(missing).not.toHaveBeenCalled();
    vi.setSystemTime(10303);
    const resumed = new Float32Array(128).fill(0.5);
    emit(nodes[0], resumed, 10303);
    await session.dispose(10303);
    tap.stop();
    other.stop();
    expect(gap).toHaveBeenCalledExactlyOnceWith(10000, 10303 - 128 / 48);
    expect(missing).toHaveBeenCalledExactlyOnceWith(0);
    expect(session.files.map((f) => f.samplesWritten)).toEqual([256, 128]);
    const wavs = [...sink.files]
      .filter(([path]) => path.endsWith(".wav"))
      .map(([, bytes]) => {
        const h = parseWavHeader(bytes.buffer);
        return new Int16Array(bytes.buffer, h.dataOffset, h.dataSize / 2);
      });
    expect(wavs).toEqual([
      new Int16Array(256).fill(8192).fill(12288, 128),
      new Int16Array(128).fill(16384),
    ]);
    expect(tone).toHaveBeenCalledTimes(3);
    expect(tone).toHaveBeenLastCalledWith(resumed, 48000, 10303);
    expect(toneGap).not.toHaveBeenCalled();
  },
);

it("bounds an absent first worklet block by the subscription and the next block start", async () => {
  install(0);
  vi.setSystemTime(10000);
  const gap = vi.fn();
  const onPcm = vi.fn();
  const tap = await subscribeMicPcm(stream, onPcm, "keeper", gap);
  vi.setSystemTime(10303);
  const pcm = new Float32Array(128).fill(0.25);
  emit(nodes[0], pcm, 10303);
  expect(gap).toHaveBeenCalledExactlyOnceWith(10000, 10303 - 128 / 48);
  expect(onPcm).toHaveBeenCalledWith(pcm, 48000, 10303 - 128 / 48);
  tap.stop();
});
