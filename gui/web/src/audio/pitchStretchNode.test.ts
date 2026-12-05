import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProxyPitchStretch } from "./pitchStretchNode";

interface FakeWorkletNode {
  name: string;
  options: AudioWorkletNodeOptions | undefined;
  port: { postMessage: ReturnType<typeof vi.fn> };
  connect: ReturnType<typeof vi.fn>;
  disconnect: ReturnType<typeof vi.fn>;
}

function makeFakeGraph(opts: { addModule?: ReturnType<typeof vi.fn> } = {}) {
  const destination = { id: "destination" } as unknown as AudioDestinationNode;
  const sourceNode = {
    connect: vi.fn(),
    disconnect: vi.fn(),
  } as unknown as AudioNode;
  const ctx = {
    destination,
    audioWorklet: opts.addModule ? { addModule: opts.addModule } : undefined,
  } as unknown as AudioContext;
  return { ctx, sourceNode, destination };
}

async function flushMicrotasks(): Promise<void> {
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
}

describe("ProxyPitchStretch", () => {
  const createdNodes: FakeWorkletNode[] = [];

  beforeEach(() => {
    createdNodes.length = 0;
    vi.stubGlobal(
      "AudioWorkletNode",
      vi.fn(function FakeAudioWorkletNode(
        this: FakeWorkletNode,
        _ctx: AudioContext,
        name: string,
        options?: AudioWorkletNodeOptions,
      ) {
        this.name = name;
        this.options = options;
        this.port = { postMessage: vi.fn() };
        this.connect = vi.fn();
        this.disconnect = vi.fn();
        createdNodes.push(this);
      }),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("starts connected directly, upgrades to worklet on addModule success, and forwards rate/reset/stop", async () => {
    let resolveLoad!: () => void;
    const addModule = vi.fn(
      (_url: string) =>
        new Promise<void>((resolve) => {
          resolveLoad = resolve;
        }),
    );
    const { ctx, sourceNode, destination } = makeFakeGraph({ addModule });
    const onAvailability = vi.fn();

    const stretch = new ProxyPitchStretch(ctx, sourceNode, onAvailability);
    expect(sourceNode.connect).toHaveBeenCalledExactlyOnceWith(destination);

    stretch.setRate(1.5);
    stretch.prepare();
    expect(addModule).toHaveBeenCalledOnce();
    expect(addModule.mock.calls[0]?.[0]).toContain("pitchStretchProcessor");

    resolveLoad();
    await flushMicrotasks();

    expect(createdNodes).toHaveLength(1);
    const node = createdNodes[0]!;
    expect(node.name).toBe("sharecut-pitch-stretch");
    expect(node.options).toEqual({
      numberOfInputs: 1,
      numberOfOutputs: 1,
      outputChannelCount: [2],
    });
    expect(node.port.postMessage).toHaveBeenCalledWith({
      type: "rate",
      rate: 1.5,
    });
    expect(sourceNode.disconnect).toHaveBeenCalledWith(destination);
    expect(sourceNode.connect).toHaveBeenLastCalledWith(node);
    expect(node.connect).toHaveBeenCalledExactlyOnceWith(destination);
    expect(onAvailability).toHaveBeenCalledExactlyOnceWith(true);

    stretch.setRate(2);
    expect(node.port.postMessage).toHaveBeenLastCalledWith({
      type: "rate",
      rate: 2,
    });

    stretch.reset();
    expect(node.port.postMessage).toHaveBeenLastCalledWith({ type: "reset" });

    stretch.dispose();
    expect(node.port.postMessage).toHaveBeenLastCalledWith({ type: "stop" });
    expect(sourceNode.disconnect).toHaveBeenCalledWith(node);
    expect(node.disconnect).toHaveBeenCalledOnce();

    // Post-dispose calls are no-ops.
    const countBefore = node.port.postMessage.mock.calls.length;
    stretch.setRate(1.25);
    stretch.reset();
    expect(node.port.postMessage).toHaveBeenCalledTimes(countBefore);
  });

  it("caches addModule per AudioContext and clears cache on rejection so retries succeed", async () => {
    const addModule = vi.fn(async () => undefined);
    const { ctx, sourceNode } = makeFakeGraph({ addModule });

    const a = new ProxyPitchStretch(ctx, sourceNode);
    const b = new ProxyPitchStretch(ctx, sourceNode);
    a.prepare();
    b.prepare();
    await flushMicrotasks();
    expect(addModule).toHaveBeenCalledOnce();
    a.dispose();
    b.dispose();

    // On rejection, the cache entry must be cleared so a later retry tries again.
    const failingAdd = vi
      .fn<() => Promise<void>>()
      .mockRejectedValueOnce(new Error("CSP blocked"))
      .mockResolvedValueOnce(undefined);
    const failGraph = makeFakeGraph({ addModule: failingAdd });
    const onAvail1 = vi.fn();
    const first = new ProxyPitchStretch(
      failGraph.ctx,
      failGraph.sourceNode,
      onAvail1,
    );
    first.prepare();
    await flushMicrotasks();

    expect(onAvail1).toHaveBeenCalledExactlyOnceWith(false);
    expect(failGraph.sourceNode.disconnect).not.toHaveBeenCalled();

    const onAvail2 = vi.fn();
    const second = new ProxyPitchStretch(
      failGraph.ctx,
      failGraph.sourceNode,
      onAvail2,
    );
    second.prepare();
    await flushMicrotasks();
    expect(failingAdd).toHaveBeenCalledTimes(2);
    expect(onAvail2).toHaveBeenCalledExactlyOnceWith(true);
    first.dispose();
    second.dispose();
  });

  it("stays directly connected and reports unavailable when AudioWorklet is absent", () => {
    const { ctx, sourceNode, destination } = makeFakeGraph();
    const onAvailability = vi.fn();

    const stretch = new ProxyPitchStretch(ctx, sourceNode, onAvailability);
    stretch.prepare();

    expect(onAvailability).toHaveBeenCalledExactlyOnceWith(false);
    expect(sourceNode.connect).toHaveBeenCalledExactlyOnceWith(destination);
    expect(createdNodes).toHaveLength(0);
    stretch.dispose();
    expect(sourceNode.disconnect).toHaveBeenCalledWith(destination);
  });

  it("ignores late addModule resolution after dispose()", async () => {
    let resolveLoad!: () => void;
    const addModule = vi.fn(
      (_url: string) =>
        new Promise<void>((resolve) => {
          resolveLoad = resolve;
        }),
    );
    const { ctx, sourceNode } = makeFakeGraph({ addModule });
    const onAvailability = vi.fn();

    const stretch = new ProxyPitchStretch(ctx, sourceNode, onAvailability);
    stretch.prepare();
    stretch.dispose();

    resolveLoad();
    await flushMicrotasks();

    expect(createdNodes).toHaveLength(0);
    expect(onAvailability).not.toHaveBeenCalled();
  });
});
