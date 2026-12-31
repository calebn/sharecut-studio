import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { loadProxyManifest } from "../api";
import * as proxyMath from "../audio/proxyMath";
import { resetDocumentAuthority } from "../document/authorityState";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import { hostProxyManifest } from "../test/proxyManifest";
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
    outputLatency = 0.2;
    state: string = "running";
    resume = vi.fn(async () => undefined);
    suspend = vi.fn(async () => undefined);
    close = vi.fn(async () => {
      this.state = "closed";
    });
  }
  return { MockAudioContext };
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
  loadProxyManifest: vi.fn(),
}));
vi.mock("../api/project", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/project")>()),
  loadDocumentState: vi.fn(),
}));
vi.mock("../audio/chunkCache", () => ({
  cachedFetchArrayBuffer: vi.fn(),
  pruneLinkAudio: vi.fn(async () => undefined),
}));

describe("useProxyTransport memoization and 60fps playhead stability", () => {
  const frames: FrameRequestCallback[] = [];

  beforeEach(() => {
    vi.clearAllMocks();
    useDawStore.setState(useDawStore.getInitialState(), true);
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    resetDocumentAuthority("/host/ep.json");
    vi.mocked(loadProxyManifest).mockImplementation(async () =>
      hostProxyManifest(useDawStore.getState().project!),
    );
    frames.length = 0;
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      frames.push(cb);
      return frames.length;
    });
    vi.stubGlobal("cancelAnimationFrame", () => {});
    useDawStore.getState().hydrate(
      "/host/ep.json",
      minimalProject({
        tracks: [sampleTrack({ id: "host" })],
        clips: {
          tracks: {
            host: [
              clipRow({
                id: "c1",
                track_id: "host",
                source_end: 60,
                timeline_end: 60,
              }),
            ],
          },
          clip_count: 1,
        },
      }),
    );
    useDawStore.getState().setAudioError(null);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("does not re-render or recompute proxyBasisKey on 60fps playback ticks", async () => {
    const basisKeySpy = vi.spyOn(proxyMath, "proxyBasisKey");
    const artifactKeySpy = vi.spyOn(proxyMath, "proxyArtifactKey");
    let renders = 0;
    renderHook(() => {
      renders += 1;
      return useProxyTransport();
    });
    await vi.waitFor(() => expect(engine.setSnapshot).toHaveBeenCalled());

    act(() => {
      useDawStore.getState().setPlayheadSec(5);
      useDawStore.getState().setIsPlaying(true);
    });
    expect(engine.play).toHaveBeenCalledWith(5);

    const rendersAfterPlay = renders;
    const basisCallsAfterPlay = basisKeySpy.mock.calls.length;

    // Simulate 120 60fps playback ticks (origin === "playback"): zero re-renders and zero basisKey recomputes.
    for (let i = 1; i <= 120; i++) {
      act(() => {
        useDawStore.getState().setPlayheadSec(5 + i * 0.016, "playback");
      });
    }
    expect(renders).toBe(rendersAfterPlay);
    expect(basisKeySpy).toHaveBeenCalledTimes(basisCallsAfterPlay);

    // Non-basis state changes (solo, mute, playbackRate) also do not recompute basisKey.
    act(() => {
      useDawStore.getState().setSoloMap({ host: true });
      useDawStore.getState().setViewerMuteMap({ host: true });
      useDawStore.getState().setPlaybackRate(1.25);
    });
    expect(basisKeySpy).toHaveBeenCalledTimes(basisCallsAfterPlay);

    // Changing project clips updates basisKey immediately.
    const current = useDawStore.getState().project!;
    act(() => {
      useDawStore.getState().setProject({
        ...current,
        clips: {
          tracks: {
            host: [
              clipRow({
                id: "c1",
                track_id: "host",
                source_end: 50,
                timeline_end: 50,
              }),
            ],
          },
          clip_count: 1,
        },
      });
    });
    expect(basisKeySpy.mock.calls.length).toBeGreaterThan(basisCallsAfterPlay);

    // Switching to guest mode updates keyOf immediately to proxyArtifactKey.
    const artifactCallsBeforeGuest = artifactKeySpy.mock.calls.length;
    act(() => {
      useDawStore.getState().hydrate(shareProjectKey("tok"), current);
    });
    expect(artifactKeySpy.mock.calls.length).toBeGreaterThan(
      artifactCallsBeforeGuest,
    );
  });

  it("still seeks immediately on explicit playing seeks and paused playhead changes", async () => {
    renderHook(() => useProxyTransport());
    await vi.waitFor(() => expect(engine.setSnapshot).toHaveBeenCalled());

    act(() => {
      useDawStore.getState().setPlayheadSec(12);
    });
    expect(engine.seek).toHaveBeenLastCalledWith(12);

    act(() => {
      useDawStore.getState().setIsPlaying(true);
    });
    expect(engine.play).toHaveBeenCalledWith(12);
    engine.seek.mockClear();

    act(() => {
      useDawStore.getState().setPlayheadSec(12.5, "playback");
    });
    expect(engine.seek).not.toHaveBeenCalled();

    act(() => {
      useDawStore.getState().setPlayheadSec(22);
    });
    expect(engine.seek).toHaveBeenLastCalledWith(22);

    act(() => {
      useDawStore.getState().setIsPlaying(false);
    });
    expect(engine.seek).toHaveBeenLastCalledWith(22);
  });
});
