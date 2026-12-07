import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { encodeRoomToneWav } from "../encodeRoomTone";
import { subscribeMicPcm } from "./graph";

type FakeWorklet = { port: { onmessage: unknown } };
const nodes: FakeWorklet[] = [];
let contexts = 0;
const closeSpy = vi.fn(async (): Promise<void> => undefined);

function install(rejects: number) {
  let left = rejects;
  class Ctx {
    constructor() {
      contexts += 1;
    }
    state = "suspended";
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
    port = { onmessage: null as unknown };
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
  vi.unstubAllGlobals();
  nodes.length = 0;
  contexts = 0;
  closeSpy.mockReset();
  closeSpy.mockImplementation(async () => undefined);
});

let stream = {} as MediaStream;
beforeEach(() => {
  stream = {} as MediaStream;
});
const emit = (node: FakeWorklet | undefined, data: Float32Array) => {
  if (!node) throw new Error("No worklet node");
  (node.port.onmessage as (e: { data: Float32Array }) => void)({ data });
};

describe("subscribeMicPcm", () => {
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
    (node.port.onmessage as (e: { data: Float32Array }) => void)({ data });
    expect(onPcm).toHaveBeenCalledWith(data, 48000);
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
      expect(a).toHaveBeenCalledWith(data, 48000);
      expect(b).toHaveBeenCalledWith(data, 48000);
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
      expect(later).toHaveBeenCalledWith(data, 48000);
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
    expect(keeper).toHaveBeenCalledWith(data, 48000);
    expect(closeSpy).not.toHaveBeenCalled();
    expect(contexts).toBe(1);
  });
});
