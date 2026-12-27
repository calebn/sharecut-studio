import { afterEach, describe, expect, it, vi } from "vitest";
import { openSyncSound, setRecordedMic } from "./syncSound";

/** An AudioContext that knows what is connected to its destination node. */
function installAudio(options: { blocked?: boolean } = {}) {
  const contexts: FakeContext[] = [];
  class FakeContext {
    state = "suspended";
    onstatechange: (() => void) | null = null;
    readonly heard = new Set<unknown>();
    readonly track = { enabled: true };
    constructor() {
      contexts.push(this);
    }
    private node(from: unknown) {
      return {
        mediaStream: from,
        connect: () => this.heard.add(from),
        disconnect: () => this.heard.delete(from),
      };
    }
    createMediaStreamDestination() {
      return { stream: { getAudioTracks: () => [this.track] } };
    }
    createConstantSource() {
      return {
        ...this.node("silence"),
        offset: { value: 1 },
        start: () => undefined,
      };
    }
    createMediaStreamSource(mic: unknown) {
      return this.node(mic);
    }
    async resume() {
      if (options.blocked) return new Promise<void>(() => undefined);
      this.state = "running";
    }
    close = vi.fn(async () => {
      this.state = "closed";
    });
    mics() {
      return [...this.heard].filter((from) => from !== "silence");
    }
  }
  vi.stubGlobal("AudioContext", FakeContext);
  return contexts;
}

const mic = (id: string) => ({ id }) as unknown as MediaStream;

afterEach(() => {
  setRecordedMic(null);
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("openSyncSound", () => {
  it("is one track that holds the microphone only while that is recorded", async () => {
    const [first, other] = [mic("a"), mic("b")];
    setRecordedMic(first);
    const contexts = installAudio();
    const sound = await openSyncSound();
    const [ctx] = contexts;
    if (!ctx || !sound) throw new Error("no sound");
    expect(ctx.mics()).toEqual([first]);
    setRecordedMic(null);
    expect(ctx.mics()).toEqual([]);
    expect(ctx.heard).toEqual(new Set(["silence"]));
    setRecordedMic(first);
    expect(ctx.mics()).toEqual([first]);
    setRecordedMic(other);
    expect(ctx.mics()).toEqual([other]);
    expect(sound.track).toBe(ctx.track);
    expect(contexts).toHaveLength(1);

    sound.close();
    expect(ctx.mics()).toEqual([]);
    expect(ctx.close).toHaveBeenCalled();
    setRecordedMic(first);
    expect(ctx.mics()).toEqual([]);
  });

  it("lets the picture go on alone while the browser holds the sound up", async () => {
    const contexts = installAudio();
    const sound = await openSyncSound();
    const ctx = contexts[0]!;
    expect(sound?.isRunning()).toBe(true);
    ctx.state = "interrupted";
    expect(sound?.isRunning()).toBe(false);
    ctx.onstatechange?.();
    expect(ctx.track.enabled).toBe(false);
    await Promise.resolve();
    ctx.onstatechange?.();
    expect(ctx.track.enabled).toBe(true);
  });

  it("gives up on a context that doesn't start, and on a browser without one", async () => {
    vi.useFakeTimers();
    const contexts = installAudio({ blocked: true });
    const opening = openSyncSound();
    await vi.advanceTimersByTimeAsync(1000);
    expect(await opening).toBeNull();
    expect(contexts[0]?.close).toHaveBeenCalled();
    vi.stubGlobal("AudioContext", undefined);
    expect(await openSyncSound()).toBeNull();
  });
});
