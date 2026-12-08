import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { loadProxyManifest } from "../api";
import { ProxyEngine } from "../audio/proxyEngine";
import type { ProxyManifest } from "../audio/proxyMath";
import { TransportUnavailableError } from "../audio/transport/transportNode";
import { resetDocumentAuthority } from "../document/authorityState";
import {
  loadCommandQueue,
  loadOfflineSnapshot,
} from "../services/offlineQueue/offlineStore";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { hostProxyManifest } from "../test/proxyManifest";
import { AUDIO_ENGINE_STOPPED } from "../utils/audioErrorLabel";
import { useProxyTransport } from "./useProxyTransport";

const engine = vi.hoisted(() => ({
  setSnapshot: vi.fn(),
  setPlaybackRate: vi.fn(),
  setSolo: vi.fn(),
  setListenMute: vi.fn(),
  play: vi.fn(),
  pause: vi.fn(() => 26),
  seek: vi.fn(),
  currentTimeSec: vi.fn(() => 30),
  dispose: vi.fn(),
  readTrackFrame: vi.fn(() => new Float32Array([0.5])),
}));
const audioContexts = vi.hoisted(() => {
  class MockAudioContext {
    state: string = "running";
    resume = vi.fn(async () => undefined);
    suspend = vi.fn(async () => undefined);
    close = vi.fn(async () => {
      this.state = "closed";
    });
    constructor() {
      audioContexts.instances.push(this);
    }
  }
  const instances: MockAudioContext[] = [];
  return { MockAudioContext, instances };
});
vi.mock("../audio/playbackSession", () => ({
  enterPlaybackSession: vi.fn(),
  leavePlaybackSession: vi.fn(),
}));
vi.mock("../audio/proxyEngine", () => ({
  ProxyEngine: vi.fn(function ProxyEngine() {
    return engine;
  }),
}));
vi.mock("../utils/audio", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../utils/audio")>()),
  audioContextCtor: () => audioContexts.MockAudioContext,
}));
vi.mock("../services/offlineQueue/offlineStore", () => ({
  loadOfflineSnapshot: vi.fn(async () => null),
  loadCommandQueue: vi.fn(async () => []),
  mergeOfflineSnapshot: vi.fn(async () => true),
}));
vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  loadProxyManifest: vi.fn(async () => manifestFor()),
}));

vi.mock("../api/project", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/project")>()),
  loadDocumentState: vi.fn(),
}));
vi.mock("../audio/chunkCache", () => ({
  cachedFetchArrayBuffer: vi.fn(),
  pruneLinkAudio: vi.fn(async () => undefined),
}));

function manifestFor(project = useDawStore.getState().project!): ProxyManifest {
  return hostProxyManifest(project);
}

describe("useProxyTransport engine faults", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    audioContexts.instances.length = 0;
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    resetDocumentAuthority(shareProjectKey("tok"));
    vi.mocked(loadProxyManifest).mockImplementation(async () => manifestFor());
    vi.mocked(loadOfflineSnapshot).mockResolvedValue(undefined);
    vi.mocked(loadCommandQueue).mockResolvedValue([]);
    engine.pause.mockReturnValue(26);
    engine.currentTimeSec.mockReturnValue(30);
    vi.stubGlobal("requestAnimationFrame", () => 1);
    vi.stubGlobal("cancelAnimationFrame", () => {});
    useDawStore
      .getState()
      .hydrate(
        shareProjectKey("tok"),
        minimalProject({ tracks: [sampleTrack({ id: "host" })] }),
      );
    useDawStore.getState().setAudioError(null);
  });

  afterEach(() => {
    useDawStore.setState({ stage: "edit" });
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  function raise(error: unknown) {
    const failure = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onFailure;
    act(() => failure?.(error, null));
  }

  it("keeps the stopped message when a manifest is accepted during the fault", async () => {
    let release: (manifest: ProxyManifest) => void = () => {};
    vi.mocked(loadProxyManifest).mockImplementationOnce(
      () =>
        new Promise<ProxyManifest>((resolve) => {
          release = resolve;
        }),
    );
    renderHook(() => useProxyTransport());
    await vi.waitFor(() => expect(ProxyEngine).toHaveBeenCalled());
    act(() => useDawStore.getState().setIsPlaying(true));
    raise(new TransportUnavailableError("processor-fault"));
    expect(useDawStore.getState().audioError).toBe(AUDIO_ENGINE_STOPPED);
    await act(async () => {
      release(manifestFor());
    });
    await vi.waitFor(() => expect(engine.setSnapshot).toHaveBeenCalled());
    expect(useDawStore.getState().audioError).toBe(AUDIO_ENGINE_STOPPED);
  });

  it("builds a new context instead of reusing one that was closed", async () => {
    renderHook(() => useProxyTransport());
    await vi.waitFor(() => expect(engine.setSnapshot).toHaveBeenCalled());
    act(() => useDawStore.getState().setIsPlaying(true));
    raise(new TransportUnavailableError("processor-fault"));
    const [held] = audioContexts.instances;
    if (!held) throw new Error("no context was created");
    held.state = "closed";
    act(() => useDawStore.getState().setIsPlaying(true));
    await vi.waitFor(() => expect(audioContexts.instances).toHaveLength(2));
    const calls = vi.mocked(ProxyEngine).mock.calls;
    expect(calls.at(-1)?.[0]).toBe(audioContexts.instances[1]);
  });

  it("reuses a context that is still open", async () => {
    renderHook(() => useProxyTransport());
    await vi.waitFor(() => expect(engine.setSnapshot).toHaveBeenCalled());
    act(() => useDawStore.getState().setIsPlaying(true));
    raise(new TransportUnavailableError("processor-fault"));
    act(() => useDawStore.getState().setIsPlaying(true));
    await vi.waitFor(() => expect(ProxyEngine).toHaveBeenCalledTimes(2));
    expect(audioContexts.instances).toHaveLength(1);
  });
});
