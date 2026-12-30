import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { loadProxyManifest, NETWORK_ERROR_CODE } from "../api";
import { loadDocumentState, rememberFrozenReview } from "../api/project";
import { cachedFetchArrayBuffer, pruneLinkAudio } from "../audio/chunkCache";
import { playbackDelaySec, playbackPositionSec } from "../audio/playbackClock";
import { playbackMeterSource } from "../audio/playbackMeterSource";
import { leavePlaybackSession } from "../audio/playbackSession";
import { ProxyEngine } from "../audio/proxyEngine";
import type { ProxyManifest } from "../audio/proxyMath";
import { TransportUnavailableError } from "../audio/transport/transportNode";
import {
  applyDocumentResult,
  applyDocumentSnapshot,
  endPreview,
  showPreview,
} from "../document/applyDocumentUpdate";
import {
  documentAuthority,
  resetDocumentAuthority,
} from "../document/authorityState";
import {
  loadCommandQueue,
  loadOfflineSnapshot,
  mergeOfflineSnapshot,
  type QueuedCommand,
} from "../services/offlineQueue/offlineStore";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import {
  noteReviewAnswer,
  noteReviewTransportFailure,
} from "../state/hostReach";
import { noteGuestWsState, useLiveReviewSync } from "../state/liveReviewSync";
import {
  playbackSpeedAvailable,
  resetProxyPitchStretchForTests,
} from "../state/playbackSpeed";
import { resetFeedbackRepeatForTests } from "../state/uiSlice";
import { first, recordAt } from "../test/at";
import { minimalProject, sampleComment, sampleTrack } from "../test/fixtures";
import { hostProxyManifest } from "../test/proxyManifest";
import { ApiError } from "../utils/apiError";
import {
  AUDIO_ENGINE_LOAD_FAILED,
  AUDIO_ENGINE_STOPPED,
  AUDIO_ENGINE_UNSUPPORTED,
  AUDIO_WAITING_BUSY,
  AUDIO_WAITING_HOST,
  AUDIO_WAITING_PAUSED,
  AUDIO_WAITING_SERVER,
  PLAYBACK_AUDIO_UNAVAILABLE,
  PLAYBACK_TRACK_MISMATCH,
  RECONNECT_FOR_SAVED_AUDIO,
} from "../utils/audioErrorLabel";
import { useAudioTransport } from "./useAudioTransport";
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

async function ready(): Promise<void> {
  await vi.waitFor(() => expect(engine.setSnapshot).toHaveBeenCalled());
}

describe("useProxyTransport", () => {
  const frames: FrameRequestCallback[] = [];
  const players: HTMLAudioElement[] = [];

  beforeEach(() => {
    vi.clearAllMocks();
    useDawStore.setState(useDawStore.getInitialState(), true);
    audioContexts.instances.length = 0;
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    resetDocumentAuthority(shareProjectKey("tok"));
    vi.mocked(loadProxyManifest).mockImplementation(async () => manifestFor());
    vi.mocked(loadOfflineSnapshot).mockResolvedValue(undefined);
    vi.mocked(loadCommandQueue).mockResolvedValue([]);
    engine.pause.mockReturnValue(26);
    engine.currentTimeSec.mockReturnValue(30);
    frames.length = 0;
    players.length = 0;
    vi.stubGlobal("Audio", function Audio() {
      const player = document.createElement("audio");
      Object.defineProperties(player, {
        readyState: { value: 2 },
        duration: { value: 60 },
        paused: { value: true, configurable: true },
      });
      player.play = async () => {
        Object.defineProperty(player, "paused", { value: false });
      };
      player.pause = () => {
        Object.defineProperty(player, "paused", { value: true });
      };
      player.load = () => {};
      players.push(player);
      return player;
    });
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      frames.push(cb);
      return frames.length;
    });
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

  it("a frozen review owns no timeline: no engine and no manifest request", async () => {
    rememberFrozenReview("tok", true);
    try {
      const { result } = renderHook(() => useProxyTransport());
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(result.current).toBe(false);
      expect(ProxyEngine).not.toHaveBeenCalled();
      expect(loadProxyManifest).not.toHaveBeenCalled();
    } finally {
      rememberFrozenReview("tok", false);
    }
  });

  it("Stop rewinds the store and seeks the paused engine to the play start", async () => {
    const { result } = renderHook(() => useProxyTransport());
    await ready();
    expect(result.current).toBe(true);

    act(() => {
      useDawStore.getState().setPlayheadSec(10);
      useDawStore.getState().setIsPlaying(true);
    });
    expect(engine.play).toHaveBeenCalledWith(10);
    expect(playbackPositionSec()).toBe(30);
    expect(playbackDelaySec()).toBe(0.2);

    act(() => useDawStore.getState().setPlayheadSec(25));
    act(() => {
      useDawStore.getState().stopPlayback();
      for (const cb of frames.splice(0)) cb(0);
    });

    expect(useDawStore.getState().playheadSec).toBe(10);
    expect(engine.pause).toHaveBeenCalled();
    expect(engine.seek).toHaveBeenLastCalledWith(10);
    expect(playbackPositionSec()).toBeNull();
  });

  it("Pause keeps the store playhead, not the engine's pause time", async () => {
    const { result } = renderHook(() => useProxyTransport());
    await ready();
    expect(result.current).toBe(true);

    act(() => {
      useDawStore.getState().setPlayheadSec(10);
      useDawStore.getState().setIsPlaying(true);
    });
    act(() => useDawStore.getState().setPlayheadSec(25));
    act(() => useDawStore.getState().setIsPlaying(false));

    expect(useDawStore.getState().playheadSec).toBe(25);
    expect(engine.seek).toHaveBeenLastCalledWith(25);
  });

  it("a tick that lands after Stop keeps the rewound playhead", async () => {
    const { result } = renderHook(() => useProxyTransport());
    await ready();
    expect(result.current).toBe(true);

    act(() => {
      useDawStore.getState().setPlayheadSec(0);
      useDawStore.getState().setIsPlaying(true);
    });
    await vi.waitFor(() => expect(frames.length).toBeGreaterThan(0));

    act(() => {
      useDawStore.getState().stopPlayback();
      for (const cb of frames.splice(0)) cb(0);
    });

    expect(useDawStore.getState().playheadSec).toBe(0);
  });
  it("applies the follower playback rate to cached audio", async () => {
    useDawStore.setState({ playbackRate: 1.5 });
    renderHook(() => useProxyTransport());
    await ready();
    expect(engine.setPlaybackRate).toHaveBeenCalledWith(1.5);
    act(() => useDawStore.getState().setPlaybackRate(1.545));
    expect(engine.setPlaybackRate).toHaveBeenLastCalledWith(1.545);
  });
  it("does not count natural ticks as seeks", async () => {
    const { result } = renderHook(() => useProxyTransport());
    await ready();
    expect(result.current).toBe(true);
    act(() => useDawStore.getState().setIsPlaying(true));
    const before = useDawStore.getState().playheadSeekRevision;
    act(() => {
      frames.shift()?.(0);
    });
    expect(useDawStore.getState().playheadSeekRevision).toBe(before);
  });
  it("applies follow correction seeks while playing and ignores natural ticks", async () => {
    const { result } = renderHook(() => useProxyTransport());
    await ready();
    expect(result.current).toBe(true);
    act(() => useDawStore.getState().setIsPlaying(true));
    engine.seek.mockClear();
    act(() => useDawStore.getState().setPlayheadSec(10, "playback"));
    expect(engine.seek).not.toHaveBeenCalled();
    act(() => useDawStore.getState().setPlayheadSec(10.3));
    expect(engine.seek).toHaveBeenCalledExactlyOnceWith(10.3);
  });

  it("the OS stopping the sound pauses the store at the engine's place", async () => {
    renderHook(() => useProxyTransport());
    await ready();
    act(() => {
      useDawStore.getState().setPlayheadSec(10);
      useDawStore.getState().setIsPlaying(true);
    });
    const revision = useDawStore.getState().playheadSeekRevision;
    act(() => vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onSinkStopped());
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().playheadSec).toBe(26);
    expect(useDawStore.getState().playheadSeekRevision).toBe(revision);
    expect(engine.seek).toHaveBeenLastCalledWith(26);
  });

  it("the OS resuming the sound after the app left plays again", async () => {
    renderHook(() => useProxyTransport());
    await ready();
    const onSystemPlay = vi
      .mocked(ProxyEngine)
      .mock.calls.at(-1)?.[2].onSystemPlay;
    act(() => onSystemPlay?.());
    expect(useDawStore.getState().isPlaying).toBe(true);
    act(() => onSystemPlay?.());
    expect(useDawStore.getState().isPlaying).toBe(true);
  });

  it("declines a system resume on Record and leaves the playback session", async () => {
    useDawStore.setState({ isPlaying: false, stage: "record" });
    renderHook(() => useProxyTransport());
    await ready();
    const onSystemPlay = vi
      .mocked(ProxyEngine)
      .mock.calls.at(-1)?.[2].onSystemPlay;
    vi.mocked(leavePlaybackSession).mockClear();
    act(() => onSystemPlay?.());
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(leavePlaybackSession).toHaveBeenCalledTimes(1);
  });

  it.each(["path", "epoch"] as const)(
    "declines a system resume when the project %s changes before React commits",
    async (changed) => {
      useDawStore.setState({ isPlaying: false });
      renderHook(() => useProxyTransport());
      await ready();
      const onSystemPlay = vi
        .mocked(ProxyEngine)
        .mock.calls.at(-1)?.[2].onSystemPlay;
      expect(onSystemPlay).toBeDefined();
      expect(useDawStore.getState().isPlaying).toBe(false);
      vi.mocked(leavePlaybackSession).mockClear();

      act(() => {
        const { projectEpoch } = useDawStore.getState();
        useDawStore.setState(
          changed === "path"
            ? { projectPath: shareProjectKey("other") }
            : { projectEpoch: projectEpoch + 1 },
        );
        onSystemPlay?.();
        expect(useDawStore.getState().isPlaying).toBe(false);
        expect(leavePlaybackSession).toHaveBeenCalledOnce();
      });
    },
  );

  it("declines a system resume while a source preview plays and re-pauses the element", async () => {
    useDawStore.setState({ isPlaying: false });
    renderHook(() => useProxyTransport());
    await ready();
    const onSystemPlay = vi
      .mocked(ProxyEngine)
      .mock.calls.at(-1)?.[2].onSystemPlay;
    act(() =>
      useDawStore.getState().beginSourcePreview({
        ownerId: "word",
        startSec: 1,
        endSec: 3,
        media: { kind: "rendered", url: "u" },
      }),
    );
    vi.mocked(leavePlaybackSession).mockClear();
    act(() => onSystemPlay?.());
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(leavePlaybackSession).toHaveBeenCalledTimes(1);
  });

  it("a followed leader's pause position wins over the engine's", async () => {
    renderHook(() => useProxyTransport());
    await ready();
    act(() => {
      useDawStore.getState().setPlayheadSec(10);
      useDawStore.getState().setIsPlaying(true);
    });
    act(() => {
      useDawStore.getState().setIsPlaying(false);
      useDawStore.getState().setPlayheadSec(44);
    });
    expect(useDawStore.getState().playheadSec).toBe(44);
    expect(engine.seek).toHaveBeenLastCalledWith(44);
  });

  it("the episode ending parks the playhead at the duration and stops without an error", async () => {
    useDawStore.getState().hydrate(
      shareProjectKey("tok"),
      minimalProject({
        tracks: [sampleTrack({ id: "host" })],
        timeline_duration_sec: 120,
      }),
    );
    useDawStore.getState().setAudioError(null);
    renderHook(() => useProxyTransport());
    await ready();
    act(() => {
      useDawStore.getState().setPlayheadSec(10);
      useDawStore.getState().setIsPlaying(true);
    });
    const onEnded = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onEnded;
    expect(onEnded).toBeTypeOf("function");
    act(() => onEnded?.(120, "end"));
    expect(useDawStore.getState().playheadSec).toBe(120);
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().audioError).toBeNull();
    expect(engine.seek).toHaveBeenLastCalledWith(120);
  });

  async function playingEpisode(durationSec: number) {
    useDawStore.getState().hydrate(
      shareProjectKey("tok"),
      minimalProject({
        tracks: [sampleTrack({ id: "host" })],
        timeline_duration_sec: durationSec,
      }),
    );
    useDawStore.getState().setAudioError(null);
    renderHook(() => useProxyTransport());
    await ready();
    return () => vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onEnded;
  }

  it("passes the live audition bound to the audio engine and restores unbounded playback", async () => {
    const onEnded = await playingEpisode(120);
    act(() =>
      useDawStore.getState().beginAudition({ playheadSec: 10, untilSec: 20 }),
    );
    expect(engine.setSnapshot.mock.calls.at(-1)?.[0]).toMatchObject({
      playUntilSec: 20,
      durationSec: 120,
    });
    act(() => onEnded()?.(20, "end"));
    expect(useDawStore.getState().playheadSec).toBe(20);
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(engine.setSnapshot.mock.calls.at(-1)?.[0]).toMatchObject({
      playUntilSec: null,
      durationSec: 120,
    });
  });

  it("keeps an audition playing near its bound until the audio engine ends it", async () => {
    const onEnded = await playingEpisode(120);
    act(() => {
      useDawStore.getState().beginAudition({ playheadSec: 10, untilSec: 20 });
      useDawStore.setState({ sessionRegion: { start_sec: 10, end_sec: 20 } });
    });
    engine.currentTimeSec.mockReturnValue(19.99);
    engine.pause.mockClear();
    expect(frames.length).toBeGreaterThan(0);
    act(() => {
      for (const frame of frames.splice(0)) frame(0);
    });
    expect(useDawStore.getState().playheadSec).toBe(19.99);
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(useDawStore.getState().playUntilSec).toBe(20);
    expect(useDawStore.getState().sessionRegion).toEqual({
      start_sec: 10,
      end_sec: 20,
    });
    expect(engine.pause).not.toHaveBeenCalled();

    act(() => onEnded()?.(20, "end"));
    expect(useDawStore.getState().playheadSec).toBe(20);
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().playUntilSec).toBeNull();
    expect(useDawStore.getState().sessionRegion).toBeNull();
  });

  it("seeks each replacement audition including an equal-valued start revision", async () => {
    await playingEpisode(120);
    act(() =>
      useDawStore.getState().beginAudition({ playheadSec: 30, untilSec: 40 }),
    );
    act(() => useDawStore.getState().setPlayheadSec(35, "playback"));
    act(() =>
      useDawStore.getState().beginAudition({ playheadSec: 10, untilSec: 20 }),
    );
    expect(engine.setSnapshot.mock.calls.at(-1)?.[0]).toMatchObject({
      playUntilSec: 20,
    });
    expect(engine.seek).toHaveBeenLastCalledWith(10);
    const seeks = engine.seek.mock.calls.length;
    act(() =>
      useDawStore.getState().beginAudition({ playheadSec: 10, untilSec: 15 }),
    );
    expect(engine.seek).toHaveBeenCalledTimes(seeks + 1);
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(useDawStore.getState().playUntilSec).toBe(15);
  });

  it("ending an audition that reaches the episode end clears its session region", async () => {
    const onEnded = await playingEpisode(120);
    act(() => {
      useDawStore.setState({
        sessionRegion: { start_sec: 100, end_sec: 125 },
        lastAgentQuery: "play the outro",
      });
      useDawStore.getState().beginAudition({ playheadSec: 100, untilSec: 125 });
    });
    act(() => onEnded()?.(120, "end"));
    const state = useDawStore.getState();
    expect(state.playheadSec).toBe(120);
    expect(state.isPlaying).toBe(false);
    expect(state.playUntilSec).toBeNull();
    expect(state.sessionRegion).toBeNull();
    expect(state.lastAgentQuery).toBeNull();
  });

  it("an end report after the store was paused keeps the paused playhead", async () => {
    const onEnded = await playingEpisode(120);
    act(() => {
      useDawStore.getState().setPlayheadSec(25);
      useDawStore.getState().setIsPlaying(true);
    });
    act(() => {
      useDawStore.getState().setIsPlaying(false);
      onEnded()?.(120, "end");
    });
    expect(useDawStore.getState().playheadSec).toBe(25);
    expect(useDawStore.getState().isPlaying).toBe(false);
  });

  it("Play after the episode ended starts the engine again", async () => {
    const onEnded = await playingEpisode(120);
    act(() => {
      useDawStore.getState().setPlayheadSec(10);
      useDawStore.getState().setIsPlaying(true);
    });
    act(() => onEnded()?.(120, "end"));
    engine.play.mockClear();
    act(() => useDawStore.getState().setIsPlaying(true));
    expect(engine.play).toHaveBeenCalledExactlyOnceWith(120);
    expect(useDawStore.getState().isPlaying).toBe(true);
  });

  it("hands the engine the timeline duration of the project", async () => {
    await playingEpisode(120);
    expect(engine.setSnapshot).toHaveBeenLastCalledWith(
      expect.objectContaining({ durationSec: 120 }),
    );
  });

  it("ignores the engine's end of episode while a source preview owns the timeline", async () => {
    renderHook(() => {
      const ownsTimeline = useProxyTransport();
      useAudioTransport(!ownsTimeline);
      return ownsTimeline;
    });
    await ready();
    act(() => {
      useDawStore.getState().setPlayheadSec(10);
      useDawStore.getState().setIsPlaying(true);
    });
    const onEnded = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onEnded;
    expect(onEnded).toBeTypeOf("function");
    act(() =>
      useDawStore.getState().beginSourcePreview({
        ownerId: "pending:edit",
        media: { kind: "rendered", url: "blob:pending-preview" },
        startSec: 0,
        endSec: 2,
      }),
    );
    await act(async () => {});
    act(() => onEnded?.(120, "end"));
    expect(useDawStore.getState().playheadSec).toBe(10);
    expect(useDawStore.getState().isPlaying).toBe(true);
    act(() => useDawStore.getState().releaseSourcePreview("pending:edit"));
  });

  it("yields a playing proxy to an owned preview until release", async () => {
    const { result } = renderHook(() => {
      const ownsTimeline = useProxyTransport();
      useAudioTransport(!ownsTimeline);
      return ownsTimeline;
    });
    await ready();
    expect(result.current).toBe(true);
    act(() => {
      useDawStore.getState().setPlayheadSec(10);
      useDawStore.getState().setIsPlaying(true);
    });
    expect(playbackPositionSec()).toBe(30);
    expect(playbackMeterSource()?.read("host")).toEqual(
      new Float32Array([0.5]),
    );
    const staleProxyTick = frames.at(-1);
    engine.pause.mockClear();
    engine.play.mockClear();
    act(() =>
      useDawStore.getState().beginSourcePreview({
        ownerId: "pending:edit",
        media: { kind: "rendered", url: "blob:pending-preview" },
        startSec: 0,
        endSec: 2,
      }),
    );
    await act(async () => {});
    expect(result.current).toBe(false);
    const previewPlayer = players.find((player) =>
      player.src.startsWith("blob:"),
    );
    expect(previewPlayer?.src).toBe("blob:pending-preview");
    expect(previewPlayer?.paused).toBe(false);
    expect(engine.pause).toHaveBeenCalledTimes(1);
    expect(engine.play).not.toHaveBeenCalled();
    act(() => staleProxyTick?.(0));
    expect(useDawStore.getState().playheadSec).toBe(10);
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(playbackPositionSec()).toBeNull();
    expect(playbackMeterSource()).toBeNull();
    if (!previewPlayer) throw new Error("Preview player missing");
    act(() => {
      previewPlayer.currentTime = 2;
      frames.at(-1)?.(0);
    });
    expect(useDawStore.getState().sourcePreview?.playing).toBe(false);
    expect(previewPlayer.paused).toBe(true);
    expect(result.current).toBe(false);
    expect(useDawStore.getState().playheadSec).toBe(10);
    act(() => useDawStore.getState().releaseSourcePreview("pending:edit"));
    expect(result.current).toBe(true);
    expect(engine.play).toHaveBeenLastCalledWith(10);
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(previewPlayer.src).toBe("");
    expect(playbackPositionSec()).toBe(30);
  });

  it("disposes the suspended proxy and preview when the project changes", async () => {
    const { result } = renderHook(() => {
      const ownsTimeline = useProxyTransport();
      useAudioTransport(!ownsTimeline);
      return ownsTimeline;
    });
    await ready();
    expect(result.current).toBe(true);
    act(() =>
      useDawStore.getState().beginSourcePreview({
        ownerId: "pending:edit",
        media: { kind: "rendered", url: "blob:pending-preview" },
        startSec: 0,
        endSec: 2,
      }),
    );
    await act(async () => {});
    const previewPlayer = players.find((player) =>
      player.src.startsWith("blob:"),
    );
    expect(previewPlayer?.paused).toBe(false);
    act(() =>
      useDawStore.getState().hydrate("/tmp/new-project", minimalProject()),
    );
    expect(result.current).toBe(false);
    expect(useDawStore.getState().sourcePreview).toBeNull();
    expect(previewPlayer?.paused).toBe(true);
    expect(previewPlayer?.src).toBe("");
    expect(engine.dispose).toHaveBeenCalled();
    expect(useDawStore.getState().playheadSec).toBe(0);
  });

  it("owns the share while loading and never starts a stale HTML premix on failure", async () => {
    let release!: (value: ProxyManifest | null) => void;
    vi.mocked(loadProxyManifest).mockImplementation(
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    );
    const { result } = renderHook(() => {
      const owns = useProxyTransport();
      useAudioTransport(!owns);
      return owns;
    });
    expect(result.current).toBe(true);
    act(() => {
      useDawStore.getState().setPlayheadSec(10);
      useDawStore.getState().setIsPlaying(true);
    });
    expect(engine.play).not.toHaveBeenCalled();
    await act(async () => release(null));
    await vi.waitFor(() =>
      expect(useDawStore.getState().audioError).toBeTruthy(),
    );
    expect(result.current).toBe(true);
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(engine.setSnapshot).not.toHaveBeenCalled();
    expect(useDawStore.getState().playheadSec).toBe(10);
    expect(players.every((player) => player.paused)).toBe(true);
  });

  it.each(["track", "artifact"] as const)(
    "retains generation ownership when a %s chunk fails with CORS",
    async (kind) => {
      const fixture = moveFixture();
      useDawStore.getState().setProject(fixture.base);
      const id = "b".repeat(64);
      const manifest =
        kind === "artifact"
          ? {
              ...fixture.manifest,
              artifacts: {
                [id]: {
                  ...recordAt(fixture.manifest.tracks, "host"),
                  hash: id,
                },
              },
              occurrences: {
                c: { artifactId: id, outputTrackId: "host", bakesMutes: true },
              },
            }
          : fixture.manifest;
      vi.mocked(loadProxyManifest).mockResolvedValue(manifest);
      const { result } = renderHook(() => {
        const owns = useProxyTransport();
        useAudioTransport(!owns);
        return owns;
      });
      await ready();
      act(() => useDawStore.getState().setIsPlaying(true));
      const failure = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onFailure;
      act(() =>
        failure?.(new TypeError("Failed to fetch"), {
          kind,
          artifactId: kind === "artifact" ? id : "host",
          hash: kind === "artifact" ? id : "a".repeat(16),
          index: 0,
          url: "chunk-url",
        }),
      );
      expect(result.current).toBe(true);
      expect(useDawStore.getState().isPlaying).toBe(false);
      expect(useDawStore.getState().audioError).toBe("Failed to fetch");
      expect(players).toHaveLength(0);
    },
  );

  it("retries a blocked proxy on the next Play and stops again if it still fails", async () => {
    const { result } = renderHook(() => {
      const owns = useProxyTransport();
      useAudioTransport(!owns);
      return owns;
    });
    await ready();
    act(() => useDawStore.getState().setIsPlaying(true));
    const failure = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onFailure;
    act(() =>
      failure?.(new ApiError("Failed to load audio", null, 500), {
        kind: "track",
        artifactId: "host",
        hash: "a".repeat(16),
        index: 0,
        url: "chunk-url",
      }),
    );
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().audioError).toBe("Failed to load audio");
    const loads = vi.mocked(loadProxyManifest).mock.calls.length;
    vi.mocked(loadProxyManifest).mockRejectedValue(
      new TypeError("Failed to fetch"),
    );

    act(() => useDawStore.getState().setIsPlaying(true));
    await vi.waitFor(() =>
      expect(vi.mocked(loadProxyManifest).mock.calls.length).toBeGreaterThan(
        loads,
      ),
    );
    await vi.waitFor(() =>
      expect(useDawStore.getState().isPlaying).toBe(false),
    );
    expect(useDawStore.getState().audioError).toBe("Failed to fetch");
    expect(result.current).toBe(true);
  });

  it("plays again on the next Play once the proxy recovers", async () => {
    renderHook(() => {
      const owns = useProxyTransport();
      useAudioTransport(!owns);
      return owns;
    });
    await ready();
    act(() => useDawStore.getState().setIsPlaying(true));
    const failure = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onFailure;
    act(() =>
      failure?.(new TypeError("Failed to fetch"), {
        kind: "track",
        artifactId: "host",
        hash: "a".repeat(16),
        index: 0,
        url: "chunk-url",
      }),
    );
    engine.play.mockClear();

    act(() => useDawStore.getState().setIsPlaying(true));
    await vi.waitFor(() => expect(engine.play).toHaveBeenCalled());
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(useDawStore.getState().audioError).toBeNull();
  });

  it.each([
    {
      code: "proxy_artifact_damaged",
      expected: "Shared audio unavailable. Ask the host to check the link.",
    },
    {
      code: "proxy_inputs_changed",
      expected: PLAYBACK_AUDIO_UNAVAILABLE,
    },
  ])(
    "reports $code when there is no saved audio",
    async ({ code, expected }) => {
      const api = await vi.importActual<typeof import("../api")>("../api");
      vi.mocked(loadProxyManifest).mockImplementationOnce(
        api.loadProxyManifest,
      );
      vi.stubGlobal(
        "fetch",
        vi.fn(async () =>
          Response.json(
            { detail: "Proxy artifact is incomplete or damaged" },
            { status: 400, headers: { "X-Sharecut-Error-Code": code } },
          ),
        ),
      );
      renderHook(() => useProxyTransport());

      await vi.waitFor(() =>
        expect(useDawStore.getState().audioError).toBe(expected),
      );
      expect(engine.play).not.toHaveBeenCalled();
      expect(loadProxyManifest).toHaveBeenCalledTimes(1);

      act(() => useDawStore.getState().setIsPlaying(true));
      await vi.waitFor(() => expect(engine.play).toHaveBeenCalled());
      expect(useDawStore.getState().audioError).toBeNull();
    },
  );

  it("can still play a matching saved manifest when the host audio is damaged", async () => {
    vi.mocked(loadProxyManifest).mockRejectedValueOnce(
      new ApiError(
        "Proxy artifact is incomplete or damaged",
        "proxy_artifact_damaged",
      ),
    );
    vi.mocked(loadOfflineSnapshot).mockResolvedValue({
      manifest: manifestFor(),
      saved_at: Date.now(),
    });
    renderHook(() => useProxyTransport());
    await ready();

    act(() => useDawStore.getState().setIsPlaying(true));
    await vi.waitFor(() => expect(engine.play).toHaveBeenCalled());
    expect(useDawStore.getState().audioError).toBeNull();
  });

  it.each([
    ["freed", new ApiError("freed", "source_released", 404)],
    ["cancelled here", new ApiError("cancelled here", "source_cancelled", 404)],
    ["stopped", Object.assign(new Error("stopped"), { name: "AbortError" })],
  ])(
    "a guest keeps the %s answer over a saved copy and asks to fetch on Play",
    async (message, failure) => {
      vi.mocked(loadProxyManifest).mockRejectedValueOnce(failure);
      vi.mocked(loadOfflineSnapshot).mockResolvedValue({
        manifest: manifestFor(),
        saved_at: Date.now(),
      });
      renderHook(() => useProxyTransport());
      await vi.waitFor(() =>
        expect(useDawStore.getState().audioError).toBe(message),
      );
      expect(engine.setSnapshot).not.toHaveBeenCalled();
      expect(loadProxyManifest).toHaveBeenCalledTimes(1);
      expect(loadProxyManifest).toHaveBeenLastCalledWith(
        shareProjectKey("tok"),
        "edited",
        false,
      );

      act(() => useDawStore.getState().setIsPlaying(true));

      await ready();
      expect(loadProxyManifest).toHaveBeenLastCalledWith(
        shareProjectKey("tok"),
        "edited",
        true,
        expect.stringMatching(/^[A-Za-z0-9_-]{8,64}$/),
      );
      expect(useDawStore.getState().audioError).toBeNull();
    },
  );

  it("does not play even a matching cached manifest after seven days", async () => {
    vi.mocked(loadProxyManifest).mockRejectedValue(new Error("offline"));
    vi.mocked(loadOfflineSnapshot).mockResolvedValue({
      manifest: manifestFor(),
      saved_at: Date.now() - 7 * 24 * 60 * 60 * 1000,
    });
    renderHook(() => useProxyTransport());
    await vi.waitFor(() =>
      expect(useDawStore.getState().audioError).toBe("offline"),
    );
    expect(engine.setSnapshot).not.toHaveBeenCalled();
  });

  it("reports a plain mismatch error when a manifest occurrence targets a missing track", async () => {
    const fixture = moveFixture();
    useDawStore.getState().setProject(fixture.base);
    const id = "b".repeat(64);
    vi.mocked(loadProxyManifest).mockResolvedValueOnce({
      ...fixture.manifest,
      artifacts: {
        [id]: {
          ...recordAt(fixture.manifest.tracks, "host"),
          hash: id,
        },
      },
      occurrences: {
        c: { artifactId: id, outputTrackId: "missing-track", bakesMutes: true },
      },
    });
    renderHook(() => useProxyTransport());
    await vi.waitFor(() =>
      expect(useDawStore.getState().audioError).toBe(PLAYBACK_TRACK_MISMATCH),
    );
    expect(useDawStore.getState().audioError?.toLowerCase()).not.toContain(
      "proxy",
    );
  });

  it.each([
    { from: "saved copy", flag: {}, expected: RECONNECT_FOR_SAVED_AUDIO },
    {
      from: "saved copy",
      flag: { bakesMutes: null },
      expected: "Invalid proxy manifest flag",
    },
    { from: "host", flag: {}, expected: "Invalid proxy manifest flag" },
  ])(
    "reports $expected for an occurrence from $from",
    async ({ from, flag, expected }) => {
      const base = manifestFor();
      const artifactId = "b".repeat(64);
      const manifest = {
        ...base,
        project_basis: {
          ...base.project_basis,
          clips: {
            c1: {
              track_id: "host",
              origin_track_id: "host",
              source_id: null,
              source_start: 0,
              source_end: 1,
              timeline_start: 0,
              timeline_end: 1,
            },
          },
        },
        artifacts: { [artifactId]: { ...base.tracks.host, hash: artifactId } },
        occurrences: { c1: { artifactId, outputTrackId: "host", ...flag } },
      };
      if (from === "host") {
        const api = await vi.importActual<typeof import("../api")>("../api");
        vi.mocked(loadProxyManifest).mockImplementation(api.loadProxyManifest);
        vi.stubGlobal(
          "fetch",
          vi.fn(async () => Response.json(manifest)),
        );
      } else {
        vi.mocked(loadProxyManifest).mockRejectedValue(new Error("offline"));
        vi.mocked(loadOfflineSnapshot).mockResolvedValue({
          manifest,
          saved_at: Date.now(),
        });
      }

      renderHook(() => useProxyTransport());

      await vi.waitFor(() =>
        expect(useDawStore.getState().audioError).toBe(expected),
      );
      expect(engine.setSnapshot).not.toHaveBeenCalled();
      expect(engine.play).not.toHaveBeenCalled();
    },
  );

  it("never matches a cached manifest whose render hashes are stem hashes", async () => {
    const current = structuredClone(useDawStore.getState().project!);
    current.render_status.tracks = { host: { render_hash: "stem-host" } };
    current.render_status.proxy_hashes = {
      host: "proxy-host",
      music: "proxy-music",
    };
    useDawStore.getState().setProject(current);
    const fresh = manifestFor(current);
    const cached = {
      ...fresh,
      project_basis: {
        ...fresh.project_basis,
        render_hashes: { host: "stem-host" },
      },
    };
    vi.mocked(loadProxyManifest).mockRejectedValue(new Error("offline"));
    vi.mocked(loadOfflineSnapshot).mockResolvedValue({
      manifest: cached,
      saved_at: Date.now(),
    });
    renderHook(() => useProxyTransport());
    await vi.waitFor(() =>
      expect(useDawStore.getState().audioError).toBeTruthy(),
    );
    expect(engine.setSnapshot).not.toHaveBeenCalled();
  });

  it("refuses an older generation after the displayed project audio advances", async () => {
    const cached = manifestFor();
    const current = structuredClone(useDawStore.getState().project!);
    current.render_status.proxy_hashes = { host: "after-restore" };
    useDawStore.getState().setProject(current);
    vi.mocked(loadProxyManifest).mockRejectedValue(new Error("offline"));
    vi.mocked(loadOfflineSnapshot).mockResolvedValue({
      manifest: cached,
      saved_at: Date.now(),
    });
    const { result } = renderHook(() => {
      const owns = useProxyTransport();
      useAudioTransport(!owns);
      return owns;
    });
    await vi.waitFor(() =>
      expect(useDawStore.getState().audioError).toBeTruthy(),
    );
    expect(result.current).toBe(true);
    expect(engine.setSnapshot).not.toHaveBeenCalled();
    expect(players).toHaveLength(0);
  });

  it("uses the immutable copied URL through the permanent engine fetch callback", async () => {
    renderHook(() => useProxyTransport());
    await ready();
    const fetch = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[1];
    const chunk = {
      kind: "artifact",
      artifactId: "b".repeat(64),
      hash: "b".repeat(64),
      index: 2,
      url: "copied-url",
    } as const;
    const progress = vi.fn();
    const signal = new AbortController().signal;
    await fetch?.(chunk, { signal, progress });
    expect(cachedFetchArrayBuffer).toHaveBeenCalledExactlyOnceWith(
      useDawStore.getState().projectPath,
      chunk,
      { signal, onProgress: progress },
    );
  });

  it("does not prune cached audio after a stale manifest is refused by storage", async () => {
    vi.mocked(mergeOfflineSnapshot).mockResolvedValueOnce(false);
    renderHook(() => useProxyTransport());
    await ready();
    await vi.waitFor(() => expect(mergeOfflineSnapshot).toHaveBeenCalledOnce());
    expect(pruneLinkAudio).not.toHaveBeenCalled();
  });

  it("prunes the link's audio to the chunks a live manifest names", async () => {
    renderHook(() => useProxyTransport());
    await ready();
    await vi.waitFor(() => expect(pruneLinkAudio).toHaveBeenCalledOnce());
    expect(pruneLinkAudio).toHaveBeenCalledWith("tok", [
      {
        kind: "track",
        artifactId: "host",
        hash: "a".repeat(16),
        index: 0,
        url: "u0",
      },
    ]);
  });

  it("does not prune the link's audio for a manifest read from the saved copy", async () => {
    vi.mocked(loadProxyManifest).mockRejectedValue(new Error("offline"));
    vi.mocked(loadOfflineSnapshot).mockResolvedValue({
      manifest: manifestFor(),
      saved_at: Date.now(),
    });
    renderHook(() => useProxyTransport());
    await ready();
    await act(async () => {});
    expect(pruneLinkAudio).not.toHaveBeenCalled();
  });

  it("keeps an unchanged basis through object refreshes without a manifest or engine loop", async () => {
    renderHook(() => useProxyTransport());
    await ready();
    const calls = vi.mocked(ProxyEngine).mock.calls.length;
    act(() =>
      useDawStore
        .getState()
        .setProject(structuredClone(useDawStore.getState().project!)),
    );
    await act(async () => {});
    expect(loadProxyManifest).toHaveBeenCalledOnce();
    expect(ProxyEngine).toHaveBeenCalledTimes(calls);
    expect(engine.setSnapshot.mock.calls.at(-1)?.[0].tracks).toEqual(
      useDawStore.getState().project?.tracks,
    );
  });

  it("keeps playing when a refresh only moves history.head_id", async () => {
    renderHook(() => useProxyTransport());
    await ready();
    act(() => useDawStore.getState().setIsPlaying(true));
    expect(engine.play).toHaveBeenCalled();
    const statusSeq = useDawStore.getState().statusAnnouncementSeq;
    engine.pause.mockClear();
    const project = structuredClone(useDawStore.getState().project!);
    project.history.head_id = "after-comment" as typeof project.history.head_id;
    act(() => useDawStore.getState().setProject(project));
    await act(async () => {});
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(engine.pause).not.toHaveBeenCalled();
    expect(loadProxyManifest).toHaveBeenCalledOnce();
    expect(useDawStore.getState().audioError).toBeNull();
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(statusSeq);
  });

  it.each([true, false])(
    "swaps in the new manifest after an audible render hash change while playing is %s",
    async (playing) => {
      const fixture = moveFixture();
      useDawStore.getState().setProject(fixture.base);
      renderHook(() => useProxyTransport());
      await ready();
      if (playing) act(() => useDawStore.getState().setIsPlaying(true));
      const statusSeq = useDawStore.getState().statusAnnouncementSeq;
      engine.pause.mockClear();
      const project = structuredClone(fixture.base);
      project.history.head_id = "after-edit" as typeof project.history.head_id;
      project.render_status.proxy_hashes = { host: "new-render" };
      act(() => useDawStore.getState().setProject(project));
      await vi.waitFor(() =>
        expect(loadProxyManifest).toHaveBeenCalledTimes(2),
      );
      await act(async () => {});
      expect(engine.pause).not.toHaveBeenCalled();
      const state = useDawStore.getState();
      expect(state.isPlaying).toBe(playing);
      expect(state.audioError).toBeNull();
      expect(state.statusAnnouncementSeq).toBe(statusSeq);
    },
  );

  it.each([true, false])(
    "reschedules at once and refetches the mask without a pause after a clip change while playing is %s",
    async (playing) => {
      const fixture = moveFixture();
      useDawStore.getState().setProject(fixture.base);
      renderHook(() => useProxyTransport());
      await ready();
      if (playing) act(() => useDawStore.getState().setIsPlaying(true));
      const statusSeq = useDawStore.getState().statusAnnouncementSeq;
      engine.pause.mockClear();
      const project = structuredClone(fixture.base);
      project.clips.tracks = fixture.moved.clips.tracks;
      act(() => useDawStore.getState().setProject(project));
      await act(async () => {});
      expect(loadProxyManifest).toHaveBeenCalledTimes(2);
      expect(engine.pause).not.toHaveBeenCalled();
      expect(engine.setSnapshot.mock.lastCall?.[0].clipsByTrack).toEqual(
        fixture.moved.clips.tracks,
      );
      const state = useDawStore.getState();
      expect(state.isPlaying).toBe(playing);
      expect(state.audioError).toBeNull();
      expect(state.statusAnnouncementSeq).toBe(statusSeq + Number(playing));
      if (playing) expect(state.statusAnnouncement).toBe("Episode updated.");
    },
  );

  it("refuses an authored render hash advance behind an empty cached manifest", async () => {
    const fixture = moveFixture();
    useDawStore.getState().setProject(fixture.base);
    const cached = manifestFor(fixture.base);
    renderHook(() => useProxyTransport());
    await ready();
    act(() => useDawStore.getState().setIsPlaying(true));
    vi.mocked(loadProxyManifest).mockRejectedValue(new Error("offline"));
    vi.mocked(loadOfflineSnapshot).mockResolvedValue({
      manifest: cached,
      saved_at: Date.now(),
    });
    const project = structuredClone(fixture.base);
    project.render_status.proxy_hashes = { host: "new-render" };
    engine.setSnapshot.mockClear();
    const { projectPath } = useDawStore.getState();
    act(() => useDawStore.getState().setProject(project));
    await vi.waitFor(() =>
      expect(useDawStore.getState().audioError).toBeTruthy(),
    );
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().playheadSec).toBe(26);
    expect(engine.setSnapshot).not.toHaveBeenCalled();
    expect(useDawStore.getState().projectPath).toBe(projectPath);
  });

  it("keeps playing for a head-only advance behind a cached manifest", async () => {
    const cached = manifestFor();
    renderHook(() => useProxyTransport());
    await ready();
    act(() => useDawStore.getState().setIsPlaying(true));
    vi.mocked(loadProxyManifest).mockRejectedValue(new Error("offline"));
    vi.mocked(loadOfflineSnapshot).mockResolvedValue({
      manifest: cached,
      saved_at: Date.now(),
    });
    const project = structuredClone(useDawStore.getState().project!);
    project.history.head_id = "after-comment" as typeof project.history.head_id;
    engine.pause.mockClear();
    act(() => useDawStore.getState().setProject(project));
    await act(async () => {});
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(useDawStore.getState().audioError).toBeNull();
    expect(engine.pause).not.toHaveBeenCalled();
  });

  it("plays a matching offline pair without a document authority token", async () => {
    const cached = manifestFor();
    vi.mocked(loadProxyManifest).mockRejectedValue(new Error("offline"));
    vi.mocked(loadOfflineSnapshot).mockResolvedValue({
      manifest: cached,
      saved_at: Date.now(),
    });
    renderHook(() => useProxyTransport());
    await ready();
    expect(documentAuthority.token).toBeNull();
    expect(loadCommandQueue).not.toHaveBeenCalled();
    expect(mergeOfflineSnapshot).not.toHaveBeenCalled();
    act(() => useDawStore.getState().setIsPlaying(true));
    expect(engine.play).toHaveBeenCalled();
  });

  function moveFixture() {
    const base = minimalProject({
      tracks: [sampleTrack({ id: "host" }), sampleTrack({ id: "guest" })],
      clips: {
        clip_count: 1,
        tracks: {
          host: [
            {
              id: "c",
              track_id: "host",
              source_start: 0,
              source_end: 5,
              timeline_start: 0,
              timeline_end: 5,
              fade_in_ms: 0,
              fade_out_ms: 0,
              join_in_mode: "fade",
              source_id: null,
              source_duration_sec: null,
              recording_key: null,
            },
          ],
        },
      },
    });
    const moved = structuredClone(base);
    moved.clips.tracks = {
      guest: [
        {
          ...first(recordAt(base.clips.tracks, "host")),
          track_id: "guest",
          origin_track_id: "host",
          timeline_start: 10,
          timeline_end: 15,
        },
      ],
    };
    const queue: QueuedCommand[] = [
      {
        client_id: "client",
        command_id: "move",
        client_seq: 1,
        created_at: 1,
        type: "MoveClips",
        payload: {
          clips: [{ clip_id: "c", track_id: "guest", timeline_start: 10 }],
        },
      },
    ];
    return { base, moved, queue, manifest: manifestFor(base) };
  }

  it("pauses at zero on a start edge and returns a scan to the chosen speed", async () => {
    const onEnded = await playingEpisode(120);
    act(() => {
      useDawStore.getState().setPlayheadSec(10);
      useDawStore.getState().setIsPlaying(true);
      useDawStore.setState({ playbackRate: -2 });
    });
    act(() => onEnded()?.(0, "start"));
    expect(useDawStore.getState().playheadSec).toBe(0);
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().playbackRate).toBe(1);
  });

  it("finishes an audition on a start edge", async () => {
    const onEnded = await playingEpisode(120);
    act(() =>
      useDawStore.getState().beginAudition({ playheadSec: 10, untilSec: 20 }),
    );
    act(() => onEnded()?.(0, "start"));
    expect(useDawStore.getState().playheadSec).toBe(0);
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().playUntilSec).toBeNull();
  });

  it.each([
    ["unsupported", AUDIO_ENGINE_UNSUPPORTED],
    ["node-construct-failed", AUDIO_ENGINE_UNSUPPORTED],
    ["module-load-failed", AUDIO_ENGINE_LOAD_FAILED],
    ["processor-error", AUDIO_ENGINE_STOPPED],
    ["processor-fault", AUDIO_ENGINE_STOPPED],
  ] as const)(
    "says what to do when the transport is unavailable: %s",
    async (reason, copy) => {
      renderHook(() => useProxyTransport());
      await ready();
      act(() => useDawStore.getState().setIsPlaying(true));
      const failure = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onFailure;
      act(() => failure?.(new TransportUnavailableError(reason), null));
      expect(useDawStore.getState().isPlaying).toBe(false);
      expect(useDawStore.getState().audioError).toBe(copy);
    },
  );

  it.each([
    ["module-load-failed", 1],
    ["processor-error", 1],
    ["processor-fault", 1],
    ["unsupported", 0],
    ["node-construct-failed", 0],
  ] as const)(
    "on Play after %s builds %i fresh engine(s)",
    async (reason, rebuilt) => {
      renderHook(() => useProxyTransport());
      await ready();
      act(() => useDawStore.getState().setIsPlaying(true));
      const failure = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onFailure;
      act(() => failure?.(new TransportUnavailableError(reason), null));
      const built = vi.mocked(ProxyEngine).mock.calls.length;
      engine.dispose.mockClear();
      engine.play.mockClear();
      act(() => useDawStore.getState().setIsPlaying(true));
      await act(async () => {});
      expect(vi.mocked(ProxyEngine).mock.calls.length).toBe(built + rebuilt);
      expect(engine.dispose).toHaveBeenCalledTimes(rebuilt);
      if (rebuilt === 1) {
        await vi.waitFor(() => expect(engine.play).toHaveBeenCalled());
        expect(useDawStore.getState().audioError).toBeNull();
      }
    },
  );

  it("rebuilds after a non-transport error was normalised to a processor fault", async () => {
    renderHook(() => useProxyTransport());
    await ready();
    act(() => useDawStore.getState().setIsPlaying(true));
    const failure = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onFailure;
    act(() =>
      failure?.(
        new TransportUnavailableError("processor-fault", {
          cause: new RangeError("invalid layout"),
        }),
        null,
      ),
    );
    const built = vi.mocked(ProxyEngine).mock.calls.length;
    act(() => useDawStore.getState().setIsPlaying(true));
    await act(async () => {});
    expect(vi.mocked(ProxyEngine).mock.calls.length).toBe(built + 1);
  });

  describe("the audio context", () => {
    async function faulted() {
      const view = renderHook(() => useProxyTransport());
      await ready();
      act(() => useDawStore.getState().setIsPlaying(true));
      const failure = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onFailure;
      act(() =>
        failure?.(new TransportUnavailableError("processor-fault"), null),
      );
      return view;
    }

    it("is created once and handed to every rebuilt engine", async () => {
      await faulted();
      engine.play.mockClear();
      act(() => useDawStore.getState().setIsPlaying(true));
      await vi.waitFor(() => expect(engine.play).toHaveBeenCalled());
      expect(audioContexts.instances).toHaveLength(1);
      const calls = vi.mocked(ProxyEngine).mock.calls;
      expect(calls).toHaveLength(2);
      expect(calls[1]?.[0]).toBe(calls[0]?.[0]);
      expect(audioContexts.instances[0]?.close).not.toHaveBeenCalled();
    });

    it("resumes inside the Play that follows a fault, before any await", async () => {
      await faulted();
      const [ctx] = audioContexts.instances;
      ctx?.resume.mockClear();
      act(() => useDawStore.getState().setIsPlaying(true));
      expect(ctx?.resume).toHaveBeenCalled();
    });

    it("rebuilds from the last accepted manifest without asking the network", async () => {
      await faulted();
      const loads = vi.mocked(loadProxyManifest).mock.calls.length;
      engine.play.mockClear();
      act(() => useDawStore.getState().setIsPlaying(true));
      await vi.waitFor(() => expect(engine.play).toHaveBeenCalled());
      expect(vi.mocked(loadProxyManifest).mock.calls.length).toBe(loads);
    });

    it("is closed once on unmount", async () => {
      const view = await faulted();
      view.unmount();
      expect(audioContexts.instances).toHaveLength(1);
      expect(audioContexts.instances[0]?.close).toHaveBeenCalledTimes(1);
    });

    it("is replaced when the project epoch changes", async () => {
      renderHook(() => useProxyTransport());
      await ready();
      act(() =>
        useDawStore.setState({
          projectEpoch: useDawStore.getState().projectEpoch + 1,
        }),
      );
      await vi.waitFor(() => expect(audioContexts.instances).toHaveLength(2));
      expect(audioContexts.instances[0]?.close).toHaveBeenCalledTimes(1);
      expect(audioContexts.instances[1]?.close).not.toHaveBeenCalled();
    });
  });

  it("recovers a coded unavailable reference once and never loops on ordinary failures", async () => {
    renderHook(() => useProxyTransport());
    await ready();
    const ref = {
      kind: "track" as const,
      artifactId: "host",
      hash: "a".repeat(16),
      index: 0,
      url: "u0",
    };
    const failure = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onFailure;
    act(() =>
      failure?.(
        new ApiError("unavailable", "proxy_generation_unavailable", 404),
        ref,
      ),
    );
    await vi.waitFor(() => expect(loadProxyManifest).toHaveBeenCalledTimes(2));
    await vi.waitFor(() =>
      expect(useDawStore.getState().audioError).toBeNull(),
    );
    act(() =>
      failure?.(
        new ApiError("unavailable", "proxy_generation_unavailable", 404),
        ref,
      ),
    );
    await act(async () => {});
    expect(loadProxyManifest).toHaveBeenCalledTimes(2);
    act(() => failure?.(new Error("network"), { ...ref, index: 1 }));
    await act(async () => {});
    expect(loadProxyManifest).toHaveBeenCalledTimes(2);
    expect(useDawStore.getState().audioError).toBe("network");
  });

  it("uses document recovery for a newer manifest and admits the recovered pair", async () => {
    const old = useDawStore.getState().project!;
    const newer = structuredClone(old);
    newer.render_status.proxy_hashes = { host: "new-render" };
    const manifest = manifestFor(newer);
    applyDocumentSnapshot({ project: old, server_seq: 1, state_token: "old" });
    vi.mocked(loadProxyManifest).mockResolvedValue(manifest);
    vi.mocked(loadDocumentState).mockResolvedValue({
      project: newer,
      server_seq: 2,
      state_token: "new",
    });
    renderHook(() => useProxyTransport());
    await ready();
    expect(documentAuthority.token).toBe("new");
    expect(loadDocumentState).toHaveBeenCalledOnce();
    expect(loadProxyManifest).toHaveBeenCalledOnce();
    expect(
      engine.setSnapshot.mock.calls.at(-1)?.[0].manifest.project_basis
        .render_hashes.host,
    ).toBe("new-render");
  });

  it("recovers the next document delta after a derived save without refetching the unchanged proxy basis", async () => {
    const original = useDawStore.getState().project!;
    applyDocumentSnapshot({
      project: original,
      server_seq: 1,
      state_token: "before-derived-save",
    });
    renderHook(() => useProxyTransport());
    await ready();
    const history = structuredClone(original.history);
    const recovered = {
      ...original,
      meta: { ...original.meta, name: "Next document snapshot" },
    };
    vi.mocked(loadDocumentState).mockResolvedValue({
      project: recovered,
      server_seq: 2,
      state_token: "after-delta",
    });
    act(() => {
      applyDocumentSnapshot({
        server_seq: 2,
        state_token: "after-delta",
        delta: {
          audience: "guest",
          projection: "shell",
          base_seq: 1,
          base_token: "after-derived-save",
          operations: [],
        },
      });
    });
    await vi.waitFor(() => expect(documentAuthority.token).toBe("after-delta"));
    expect(useDawStore.getState().project?.meta.name).toBe(
      "Next document snapshot",
    );
    expect(useDawStore.getState().project?.history).toEqual(history);
    expect(loadDocumentState).toHaveBeenCalledOnce();
    expect(loadProxyManifest).toHaveBeenCalledOnce();
    expect(mergeOfflineSnapshot).toHaveBeenCalledOnce();
  });

  it("discards a delayed network manifest after the displayed basis advances", async () => {
    const previous = manifestFor();
    let release!: (value: ProxyManifest) => void;
    vi.mocked(loadProxyManifest).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    );
    renderHook(() => useProxyTransport());
    const newer = structuredClone(useDawStore.getState().project!);
    newer.render_status.proxy_hashes = { host: "new-render" };
    act(() => useDawStore.getState().setProject(newer));
    await ready();
    expect(
      engine.setSnapshot.mock.calls.at(-1)?.[0].manifest.project_basis
        .render_hashes.host,
    ).toBe("new-render");
    engine.setSnapshot.mockClear();
    await act(async () => release(previous));
    expect(engine.setSnapshot).not.toHaveBeenCalled();
    expect(useDawStore.getState().audioError).toBeNull();
  });

  it("admits a matched cached occurrence artifact and preserves another transport's error", async () => {
    const fixture = moveFixture();
    useDawStore.getState().setProject(fixture.base);
    useDawStore.getState().setAudioError("Preview failed");
    const id = "b".repeat(64);
    const manifest = {
      ...fixture.manifest,
      artifacts: { [id]: { ...fixture.manifest.tracks.host, hash: id } },
      occurrences: {
        c: { artifactId: id, outputTrackId: "host", bakesMutes: true },
      },
    };
    vi.mocked(loadProxyManifest).mockRejectedValue(new Error("offline"));
    vi.mocked(loadOfflineSnapshot).mockResolvedValue({
      manifest,
      saved_at: Date.now(),
    });
    renderHook(() => useProxyTransport());
    await ready();
    expect(
      engine.setSnapshot.mock.calls.at(-1)?.[0].manifest.occurrences.c,
    ).toEqual({ artifactId: id, outputTrackId: "host", bakesMutes: true });
    expect(useDawStore.getState().audioError).toBe("Preview failed");
    expect(loadCommandQueue).not.toHaveBeenCalled();
  });
  it("keeps playing and refetches when an effect lands on a music track", async () => {
    const [BEFORE, AFTER] = ["a".repeat(64), "b".repeat(64)];
    const music = sampleTrack({ id: "music", role: "music" });
    const base = minimalProject({
      tracks: [sampleTrack({ id: "host" }), music],
      clips: {
        tracks: {
          music: [
            {
              id: "music1",
              track_id: "music",
              source_id: "music-src",
              source_start: 0,
              source_end: 5,
              timeline_start: 0,
              timeline_end: 5,
              fade_in_ms: 0,
              fade_out_ms: 0,
              join_in_mode: "fade",
              source_duration_sec: 10,
              recording_key: null,
            },
          ],
        },
        clip_count: 1,
      },
      effects_by_track: { host: [], music: [] },
      render_status: {
        needs_rerender: false,
        reconciliation: { stale: false },
        premix: { exists: false },
        tracks: { host: { render_hash: "stem-host" } },
        proxy_hashes: { host: "proxy-host", music: "proxy-music" },
      },
    });
    const snapshot = { project: base, server_seq: 1, state_token: BEFORE };
    applyDocumentSnapshot(snapshot);
    vi.mocked(loadDocumentState).mockResolvedValue(snapshot);
    renderHook(() => useProxyTransport());
    await ready();
    act(() => useDawStore.getState().setIsPlaying(true));
    engine.pause.mockClear();
    act(() => {
      applyDocumentSnapshot({
        server_seq: 2,
        state_token: AFTER,
        delta: {
          audience: "guest",
          projection: "fx",
          base_seq: 1,
          base_token: BEFORE,
          operations: [
            {
              type: "rows",
              section: "effect_rows",
              parent: "music",
              before_count: 0,
              splices: [
                {
                  index: 0,
                  delete: 0,
                  insert: [
                    { index: 0, effect: "highpass", params: {}, bypass: false },
                  ],
                },
              ],
              updates: [],
            },
            {
              type: "rows",
              section: "tracks",
              parent: null,
              before_count: 2,
              splices: [],
              updates: [{ index: 1, set: { fx_count: 1 }, unset: [] }],
            },
            {
              type: "replace",
              section: "render_status",
              parent: null,
              value: {
                needs_rerender: false,
                reconciliation: { stale: false },
                premix: { exists: false },
                proxy_hashes: { host: "proxy-host", music: "proxy-music-fx" },
              },
            },
            {
              type: "replace",
              section: "history",
              parent: null,
              value: {
                cursor: 1,
                head_id: "after-effect",
                can_undo: true,
                can_redo: false,
              },
            },
          ],
        },
      });
    });
    expect(documentAuthority.token).toBe(AFTER);
    expect(useDawStore.getState().project?.effects_by_track.music).toHaveLength(
      1,
    );
    await vi.waitFor(() => expect(loadProxyManifest).toHaveBeenCalledTimes(2));
    await act(async () => {});
    expect(engine.pause).not.toHaveBeenCalled();
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(useDawStore.getState().audioError).toBeNull();
  });

  const guestEdit = (() => {
    const row = (
      id: string,
      sourceStart: number,
      sourceEnd: number,
      timelineStart: number,
    ) => ({
      id,
      track_id: "host",
      source_start: sourceStart,
      source_end: sourceEnd,
      timeline_start: timelineStart,
      timeline_end: timelineStart + sourceEnd - sourceStart,
      fade_in_ms: 0,
      fade_out_ms: 0,
      join_in_mode: "fade" as const,
      source_id: "src-host",
      source_duration_sec: 60,
      recording_key: "rk-host",
    });
    const project = (
      clips: ReturnType<typeof row>[],
      duration: number,
      hashes: Record<string, string> = { host: "proxy-host" },
    ) =>
      minimalProject({
        tracks: [sampleTrack({ id: "host" })],
        timeline_duration_sec: duration,
        clips: { tracks: { host: clips }, clip_count: clips.length },
        render_status: {
          needs_rerender: false,
          reconciliation: { stale: false },
          premix: { exists: false },
          tracks: {},
          proxy_hashes: hashes,
        },
      });
    return {
      before: () => project([row("c1", 0, 60, 0)], 60),
      cut: () => project([row("c1-a", 0, 5, 0), row("c1-b", 10, 60, 5)], 55),
      moved: () => project([row("c1", 0, 60, 3)], 63),
      fx: () => project([row("c1", 0, 60, 0)], 60, { host: "proxy-host-fx" }),
      cutFx: () =>
        project([row("c1-a", 0, 5, 0), row("c1-b", 10, 60, 5)], 55, {
          host: "proxy-host-fx",
        }),
    };
  })();

  async function playGuestAt(sec: number): Promise<void> {
    useDawStore
      .getState()
      .hydrate(shareProjectKey("tok"), guestEdit.before(), "comment");
    useDawStore.getState().setAudioError(null);
    renderHook(() => useProxyTransport());
    await ready();
    act(() => {
      useDawStore.getState().setPlayheadSec(sec);
      useDawStore.getState().setIsPlaying(true);
    });
    engine.pause.mockClear();
    engine.seek.mockClear();
  }

  it("keeps playing and keeps the anchored playhead through a host cut", async () => {
    await playGuestAt(26);
    const fetches = vi.mocked(loadProxyManifest).mock.calls.length;
    const tick = frames.at(-1);
    act(() => {
      useDawStore.getState().setProject(guestEdit.cut());
      tick?.(0);
    });
    await act(async () => {});

    expect(useDawStore.getState().playheadSec).toBe(21);
    expect(engine.setSnapshot.mock.lastCall?.[1]).toEqual({ seekSec: 21 });
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(engine.pause).not.toHaveBeenCalled();
    expect(useDawStore.getState().audioError).toBeNull();
    expect(loadProxyManifest).toHaveBeenCalledTimes(fetches + 1);
    const snapshot = engine.setSnapshot.mock.lastCall?.[0];
    expect(snapshot.clipsByTrack.host.map((c: { id: string }) => c.id)).toEqual(
      ["c1-a", "c1-b"],
    );
  });

  it("keeps advancing the playhead when a frame lands between a seek and its effect", async () => {
    await playGuestAt(26);
    const tick = frames.at(-1);
    frames.length = 0;
    act(() => {
      useDawStore.getState().setProject(guestEdit.cut());
      tick?.(0);
    });
    await act(async () => {});

    expect(frames.length).toBeGreaterThan(0);
  });

  it.each([
    ["restore", () => guestEdit.cut(), () => guestEdit.before()],
    [
      "unmute",
      () => ({
        ...guestEdit.before(),
        tracks: [sampleTrack({ id: "host", muted: true })],
      }),
      () => guestEdit.before(),
    ],
  ])("fetches the guest's audio again after a %s", async (_, from, to) => {
    await playGuestAt(26);
    act(() => useDawStore.getState().setProject(from()));
    await act(async () => {});
    const fetches = vi.mocked(loadProxyManifest).mock.calls.length;
    const refreshed = { ...manifestFor(to()), revision: "unmasked" };
    vi.mocked(loadProxyManifest).mockResolvedValueOnce(refreshed);

    act(() => useDawStore.getState().setProject(to()));
    await act(async () => {});

    expect(loadProxyManifest).toHaveBeenCalledTimes(fetches + 1);
    expect(engine.setSnapshot.mock.lastCall?.[0].manifest.revision).toBe(
      "unmasked",
    );
    expect(engine.pause).not.toHaveBeenCalled();
  });

  it("keeps playing when the host moves a clip", async () => {
    await playGuestAt(26);
    act(() => useDawStore.getState().setProject(guestEdit.moved()));
    await act(async () => {});

    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(engine.pause).not.toHaveBeenCalled();
    expect(
      engine.setSnapshot.mock.lastCall?.[0].clipsByTrack.host[0].timeline_start,
    ).toBe(3);
  });

  it("keeps the old schedule playing while an artifact change fetches, then swaps", async () => {
    await playGuestAt(26);
    const next = guestEdit.fx();
    let resolve: (m: ProxyManifest) => void = () => {};
    vi.mocked(loadProxyManifest).mockImplementationOnce(
      () => new Promise((r) => (resolve = r as typeof resolve)),
    );
    const calls = engine.setSnapshot.mock.calls.length;
    act(() => useDawStore.getState().setProject(next));
    await act(async () => {});

    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(engine.pause).not.toHaveBeenCalled();
    expect(engine.setSnapshot).toHaveBeenCalledTimes(calls);

    await act(async () => resolve(manifestFor(next)));
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(engine.pause).not.toHaveBeenCalled();
    expect(
      engine.setSnapshot.mock.lastCall?.[0].manifest.project_basis,
    ).toEqual(manifestFor(next).project_basis);
  });

  async function pendArtifactChange(): Promise<(m: ProxyManifest) => void> {
    let resolve: (m: ProxyManifest) => void = () => {};
    vi.mocked(loadProxyManifest).mockImplementationOnce(
      () => new Promise((r) => (resolve = r as typeof resolve)),
    );
    act(() => useDawStore.getState().setProject(guestEdit.fx()));
    await act(async () => {});
    return (m) => resolve(m);
  }

  it("does not seek the old schedule for a host cut while an artifact change is pending, then anchors on accept", async () => {
    await playGuestAt(26);
    const resolve = await pendArtifactChange();
    const tick = frames.at(-1);
    act(() => {
      useDawStore.getState().setProject(guestEdit.cutFx());
      tick?.(0);
    });
    await act(async () => {});

    expect(useDawStore.getState().playheadSec).toBe(21);
    expect(engine.seek).not.toHaveBeenCalled();

    await act(async () => resolve(manifestFor(guestEdit.cutFx())));
    expect(engine.setSnapshot.mock.lastCall?.[1]).toEqual({ seekSec: 21 });
    expect(engine.seek).not.toHaveBeenCalled();
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(engine.pause).not.toHaveBeenCalled();
  });

  it("still seeks at once on a user seek while an artifact change is pending", async () => {
    await playGuestAt(26);
    await pendArtifactChange();
    act(() => useDawStore.getState().setPlayheadSec(10));

    expect(engine.seek).toHaveBeenLastCalledWith(10);
  });

  it("still stops with the error when the new artifact cannot be fetched", async () => {
    await playGuestAt(26);
    vi.mocked(loadProxyManifest).mockRejectedValueOnce(
      new Error("manifest gone"),
    );
    act(() => useDawStore.getState().setProject(guestEdit.fx()));
    await act(async () => {});

    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().audioError).toBe("manifest gone");
  });

  it("stops after ten seconds when the manifest never matches the project", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      await playGuestAt(26);
      vi.mocked(loadProxyManifest).mockResolvedValue(manifestFor());
      vi.mocked(loadDocumentState).mockReturnValue(new Promise(() => {}));
      act(() => useDawStore.getState().setProject(guestEdit.fx()));
      await act(async () => {});
      expect(useDawStore.getState().isPlaying).toBe(true);
      await act(async () => {
        vi.advanceTimersByTime(10_001);
      });
      expect(useDawStore.getState().isPlaying).toBe(false);
      expect(useDawStore.getState().audioError).not.toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("applies live same-basis edits and anchored seeks atomically without tearing down ProxyEngine", async () => {
    const before = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          host: [
            {
              id: "c1",
              track_id: "host",
              source_start: 0,
              source_end: 60,
              timeline_start: 0,
              timeline_end: 60,
              fade_in_ms: 0,
              fade_out_ms: 0,
              join_in_mode: "fade",
              source_id: "src-host",
              source_duration_sec: 60,
              recording_key: "rk-host",
              timing: { method: "step", micro_fade_ms: 5, steps: [] },
            },
          ],
        },
        clip_count: 1,
      },
    });
    const after = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          host: [
            {
              id: "c1",
              track_id: "host",
              source_start: 0,
              source_end: 60,
              timeline_start: 0,
              timeline_end: 60,
              fade_in_ms: 0,
              fade_out_ms: 0,
              join_in_mode: "fade",
              source_id: "src-host",
              source_duration_sec: 60,
              recording_key: "rk-host",
              timing: {
                method: "step",
                micro_fade_ms: 5,
                steps: [{ at: 10, delta_sec: -2 }],
              },
            },
          ],
        },
        clip_count: 1,
      },
    });
    useDawStore.getState().hydrate(shareProjectKey("tok"), before, "comment");
    useDawStore.getState().setAudioError(null);
    renderHook(() => useProxyTransport());
    await ready();
    const engineBuilds = vi.mocked(ProxyEngine).mock.calls.length;

    act(() => {
      useDawStore.getState().setPlayheadSec(26);
      useDawStore.getState().setIsPlaying(true);
    });
    engine.setSnapshot.mockClear();
    engine.seek.mockClear();
    engine.pause.mockClear();

    act(() => {
      useDawStore.getState().setProject(after);
    });
    await act(async () => {});

    expect(vi.mocked(ProxyEngine)).toHaveBeenCalledTimes(engineBuilds);
    expect(engine.dispose).not.toHaveBeenCalled();
    expect(engine.pause).not.toHaveBeenCalled();
    expect(useDawStore.getState().isPlaying).toBe(true);
    const anchored = useDawStore.getState().playheadSec;
    expect(anchored).not.toBe(26);
    expect(engine.setSnapshot).toHaveBeenCalledTimes(1);
    expect(engine.setSnapshot.mock.calls[0]?.[1]).toEqual({
      seekSec: anchored,
    });
    expect(engine.seek).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toBe("Episode updated.");
  });

  it("announces Episode updated on a live audible envelope edit for unpinned guests, never for comments or hosts", async () => {
    const base = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      timeline_duration_sec: 60,
    });
    useDawStore.getState().hydrate(shareProjectKey("tok"), base, "comment");
    useDawStore.getState().setAudioError(null);
    renderHook(() => useProxyTransport());
    await ready();
    act(() => useDawStore.getState().setIsPlaying(true));

    // Comment-only update must not announce Episode updated.
    const seqBefore = useDawStore.getState().statusAnnouncementSeq;
    const withComment = structuredClone(base);
    withComment.comments = [
      sampleComment({
        id: "cm1",
        author: "Host",
        body: "Nice take",
        timeline_start: 5,
      }),
    ];
    act(() => useDawStore.getState().setProject(withComment));
    await act(async () => {});
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(seqBefore);

    // Audible envelope edit while playing announces Episode updated without pausing.
    const withEnv = structuredClone(withComment);
    withEnv.envelopes = [
      {
        track_id: "host",
        parameter: "volume",
        points: [
          { id: "p1", time: 0, value: 0.6 },
          { id: "p2", time: 10, value: 0.6 },
        ],
      },
    ];
    act(() => useDawStore.getState().setProject(withEnv));
    await act(async () => {});
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(useDawStore.getState().statusAnnouncement).toBe("Episode updated.");
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(seqBefore + 1);
  });

  it("does not clobber an Editor guest's own Undo or drag-preview toasts with Episode updated", async () => {
    const base = minimalProject({
      tracks: [sampleTrack({ id: "host", fader_db: 0 })],
      timeline_duration_sec: 60,
    });
    useDawStore
      .getState()
      .hydrate(shareProjectKey("tok"), base, "edit", [
        "play",
        "comment",
        "suggest",
        "edit",
      ]);
    useDawStore.getState().setAudioError(null);
    applyDocumentSnapshot({
      server_seq: 1,
      state_token: "tok-1",
      project: base,
    });
    renderHook(() => useProxyTransport());
    await ready();
    act(() => useDawStore.getState().setIsPlaying(true));

    // 1. Live drag preview (showPreview / endPreview) must not emit Episode updated.
    const owner = Symbol("fader-drag");
    const dragSeq = useDawStore.getState().statusAnnouncementSeq;
    act(() => {
      useDawStore.getState().announceStatus("Host −3.0 dB", { gesture: true });
      showPreview(
        "fader:host",
        owner,
        (p) => ({
          ...p,
          tracks: p.tracks.map((t) => ({ ...t, fader_db: -3 })),
        }),
        (p) => ({
          ...p,
          tracks: p.tracks.map((t) => ({ ...t, fader_db: -3 })),
        }),
        () => true,
      );
    });
    await act(async () => {});
    expect(useDawStore.getState().feedbackToast?.gesture).toBe(true);
    expect(useDawStore.getState().statusAnnouncement).toBe("Host −3.0 dB");
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(dragSeq + 1);
    act(() => {
      endPreview("fader:host", owner, (p) => ({
        ...p,
        tracks: p.tracks.map((t) => ({ ...t, fader_db: 0 })),
      }));
      useDawStore.getState().endGestureFeedback();
    });
    await act(async () => {});
    expect(useDawStore.getState().statusAnnouncement).not.toBe(
      "Episode updated.",
    );

    // 2. Editor guest's own committed command result must preserve their Undo toast.
    const ownResult = structuredClone(base);
    ownResult.tracks[0]!.fader_db = -4;
    act(() => {
      applyDocumentResult({
        server_seq: 2,
        state_token: "tok-2",
        project: ownResult,
        command: { command_id: "cmd-own-1" },
      });
      useDawStore
        .getState()
        .announceStatus("Adjusted Host volume", { undo: "h-own-1" as never });
    });
    await act(async () => {});
    expect(useDawStore.getState().feedbackToast?.message).toBe(
      "Adjusted Host volume",
    );
    expect(useDawStore.getState().feedbackToast?.undo).toBe("h-own-1");

    // 3. Once the Undo toast is dismissed, a remote host update still announces Episode updated.
    act(() =>
      useDawStore
        .getState()
        .dismissFeedbackToast(useDawStore.getState().feedbackToast!.id),
    );
    const remoteUpdate = structuredClone(ownResult);
    remoteUpdate.tracks[0]!.fader_db = -6;
    act(() => {
      applyDocumentSnapshot({
        server_seq: 3,
        state_token: "tok-3",
        project: remoteUpdate,
      });
    });
    await act(async () => {});
    expect(useDawStore.getState().statusAnnouncement).toBe("Episode updated.");
  });

  it("tracks manifest updating state and automatically resyncs after an offline audio block when host returns", async () => {
    let resolveManifest: ((m: ProxyManifest) => void) | null = null;
    vi.mocked(loadProxyManifest).mockImplementationOnce(
      () =>
        new Promise<ProxyManifest>((resolve) => {
          resolveManifest = resolve;
        }),
    );
    const { result: sync } = renderHook(() => useLiveReviewSync("tok"));
    renderHook(() => useProxyTransport());
    await vi.waitFor(() => expect(sync.current.manifestUpdating).toBe(true));

    act(() => resolveManifest?.(manifestFor()));
    await ready();
    await vi.waitFor(() => expect(sync.current.manifestUpdating).toBe(false));

    // Simulate an offline chunk fetch failure -> blocks with audioError, engine stays alive.
    const engineBuilds = vi.mocked(ProxyEngine).mock.calls.length;
    const onFailure = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onFailure;
    act(() => {
      noteReviewTransportFailure("tok");
      noteReviewTransportFailure("tok");
      onFailure?.(new ApiError("Offline", NETWORK_ERROR_CODE), {
        kind: "track",
        artifactId: "host",
        hash: "a".repeat(16),
        index: 0,
        url: "/chunk/0",
      });
    });
    expect(useDawStore.getState().audioError).toBe("Failed to load audio");
    expect(engine.dispose).not.toHaveBeenCalled();

    // When host answers again, proxy resyncs automatically without tearing down ProxyEngine.
    vi.mocked(loadProxyManifest).mockClear();
    act(() => noteReviewAnswer("tok"));
    await vi.waitFor(() => expect(loadProxyManifest).toHaveBeenCalledTimes(1));
    await vi.waitFor(() =>
      expect(useDawStore.getState().audioError).toBeNull(),
    );
    expect(vi.mocked(ProxyEngine)).toHaveBeenCalledTimes(engineBuilds);

    // A single chunk failure (below AWAY_AFTER) still recovers when the guest WS reconnects.
    act(() => {
      noteGuestWsState("tok", false);
      onFailure?.(new ApiError("Offline", NETWORK_ERROR_CODE), {
        kind: "track",
        artifactId: "host",
        hash: "a".repeat(16),
        index: 0,
        url: "/chunk/0",
      });
    });
    expect(useDawStore.getState().audioError).toBe("Failed to load audio");
    vi.mocked(loadProxyManifest).mockClear();
    act(() => noteGuestWsState("tok", true));
    await vi.waitFor(() => expect(loadProxyManifest).toHaveBeenCalledTimes(1));
    await vi.waitFor(() =>
      expect(useDawStore.getState().audioError).toBeNull(),
    );
    expect(vi.mocked(ProxyEngine)).toHaveBeenCalledTimes(engineBuilds);
  });

  it("announces Playback paused once when an edit truncates past a playing guest, even if basisKey also changes", async () => {
    const before = minimalProject({
      tracks: [sampleTrack({ id: "host", duration_sec: 60 })],
      timeline_duration_sec: 60,
      clips: {
        tracks: {
          host: [
            {
              id: "c1",
              track_id: "host",
              source_start: 0,
              source_end: 60,
              timeline_start: 0,
              timeline_end: 60,
              fade_in_ms: 0,
              fade_out_ms: 0,
              join_in_mode: "fade",
              source_id: "src-host",
              source_duration_sec: 60,
              recording_key: "rk-host",
            },
          ],
        },
        clip_count: 1,
      },
    });
    const truncatedSameBasis = minimalProject({
      tracks: [sampleTrack({ id: "host", duration_sec: 60 })],
      timeline_duration_sec: 15,
      clips: {
        tracks: {
          host: [
            {
              id: "c1",
              track_id: "host",
              source_start: 0,
              source_end: 15,
              timeline_start: 0,
              timeline_end: 15,
              fade_in_ms: 0,
              fade_out_ms: 0,
              join_in_mode: "fade",
              source_id: "src-host",
              source_duration_sec: 60,
              recording_key: "rk-host",
            },
          ],
        },
        clip_count: 1,
      },
    });
    const truncatedNewBasis = structuredClone(truncatedSameBasis);
    truncatedNewBasis.render_status.proxy_hashes = { host: "new-proxy-hash" };

    useDawStore.getState().hydrate(shareProjectKey("tok"), before, "comment");
    useDawStore.getState().setAudioError(null);
    vi.mocked(loadProxyManifest).mockImplementation(async () =>
      manifestFor(useDawStore.getState().project!),
    );
    renderHook(() => useProxyTransport());
    await ready();

    // Case 1: basisKey unchanged.
    const realAnnounce = useDawStore.getState().announceStatus;
    const announceSpy = vi.fn(realAnnounce);
    useDawStore.setState({ announceStatus: announceSpy });
    try {
      resetFeedbackRepeatForTests();
      act(() => {
        useDawStore.getState().setPlayheadSec(40);
        useDawStore.getState().setIsPlaying(true);
      });
      act(() => useDawStore.getState().setProject(truncatedSameBasis));
      await act(async () => {});
      expect(useDawStore.getState().playheadSec).toBe(15);
      expect(useDawStore.getState().isPlaying).toBe(false);
      expect(announceSpy).toHaveBeenCalledTimes(1);
      expect(announceSpy).toHaveBeenCalledWith(
        "Playback paused because the episode changed.",
      );

      // Case 2: basisKey also changes — must still announce exactly once (no double toast).
      announceSpy.mockClear();
      resetFeedbackRepeatForTests();
      act(() => useDawStore.getState().setProject(before));
      await ready();
      act(() => {
        useDawStore.getState().setPlayheadSec(40);
        useDawStore.getState().setIsPlaying(true);
      });
      act(() => useDawStore.getState().setProject(truncatedNewBasis));
      await act(async () => {});
      expect(useDawStore.getState().playheadSec).toBe(15);
      expect(useDawStore.getState().isPlaying).toBe(false);
      expect(announceSpy).toHaveBeenCalledTimes(1);
      expect(announceSpy).toHaveBeenCalledWith(
        "Playback paused because the episode changed.",
      );
    } finally {
      useDawStore.setState({ announceStatus: realAnnounce });
    }
  });

  it("falls back to 1x and marks live speed unavailable if the pitch-stretch worklet fails", async () => {
    try {
      useDawStore.getState().setPlaybackSpeed(1.5);
      expect(useDawStore.getState().playbackRate).toBe(1.5);
      renderHook(() => useProxyTransport());
      await ready();
      expect(engine.setPlaybackRate).toHaveBeenCalledWith(1.5);

      const onAvail = vi
        .mocked(ProxyEngine)
        .mock.calls.at(-1)?.[2].onPitchStretchAvailability;
      expect(onAvail).toBeTypeOf("function");

      act(() => onAvail?.(false));
      expect(playbackSpeedAvailable(shareProjectKey("tok"))).toBe(false);
      expect(useDawStore.getState().playbackRate).toBe(1);
      expect(engine.setPlaybackRate).toHaveBeenLastCalledWith(1);

      act(() => onAvail?.(true));
      expect(playbackSpeedAvailable(shareProjectKey("tok"))).toBe(true);
      expect(useDawStore.getState().playbackRate).toBe(1.5);
      expect(engine.setPlaybackRate).toHaveBeenLastCalledWith(1.5);
    } finally {
      resetProxyPitchStretchForTests();
    }
  });

  describe("host timeline adoption", () => {
    const HOST_PATH = "/tmp/ep/episode.sharecut";

    function hostProject() {
      return minimalProject({
        project_path: HOST_PATH,
        tracks: [sampleTrack({ id: "host", duration_sec: 60 })],
      });
    }

    it("owns a host episode across mix, fx, and original without hitting share storage", async () => {
      const proj = hostProject();
      useDawStore.getState().hydrate(HOST_PATH, proj);
      vi.mocked(loadProxyManifest).mockImplementation(async (_path, mode) => ({
        ...manifestFor(proj),
        mode: mode ?? "edited",
      }));

      const { result } = renderHook(() => useProxyTransport());
      await ready();
      expect(result.current).toBe(true);
      expect(loadProxyManifest).toHaveBeenCalledWith(
        HOST_PATH,
        "edited",
        false,
      );
      expect(mergeOfflineSnapshot).not.toHaveBeenCalled();
      expect(pruneLinkAudio).not.toHaveBeenCalled();

      // Unclipped track with media gets a full-length implicit clip.
      expect(
        engine.setSnapshot.mock.calls.at(-1)?.[0].clipsByTrack.host,
      ).toEqual([
        expect.objectContaining({
          track_id: "host",
          source_start: 0,
          source_end: 60,
          timeline_start: 0,
          timeline_end: 60,
        }),
      ]);

      // Switching between mix and fx stays in edited mode without refetching.
      act(() => useDawStore.getState().setAuditionMode("fx"));
      await act(async () => {});
      expect(loadProxyManifest).toHaveBeenCalledTimes(1);

      // Switching to raw while playing fetches Original without pausing, and switching back uses cache.
      act(() => useDawStore.getState().setIsPlaying(true));
      act(() => useDawStore.getState().setAuditionMode("raw"));
      await vi.waitFor(() =>
        expect(loadProxyManifest).toHaveBeenCalledWith(
          HOST_PATH,
          "original",
          false,
        ),
      );
      await vi.waitFor(() =>
        expect(engine.setSnapshot.mock.calls.at(-1)?.[0].manifest.mode).toBe(
          "original",
        ),
      );
      expect(useDawStore.getState().isPlaying).toBe(true);

      act(() => useDawStore.getState().setAuditionMode("mix"));
      await vi.waitFor(() =>
        expect(engine.setSnapshot.mock.calls.at(-1)?.[0].manifest.mode).toBe(
          "edited",
        ),
      );
      expect(loadProxyManifest).toHaveBeenCalledTimes(2);
    });

    it("keeps the full basis key for a host so a layout change refetches and a stale manifest blocks", async () => {
      const before = guestEdit.before();
      useDawStore.getState().hydrate(HOST_PATH, before);
      const stale = manifestFor(before);
      vi.mocked(loadProxyManifest).mockImplementation(async () => stale);
      renderHook(() => useProxyTransport());
      await ready();
      act(() => useDawStore.getState().setIsPlaying(true));
      const fetches = vi.mocked(loadProxyManifest).mock.calls.length;
      engine.pause.mockClear();

      act(() => useDawStore.getState().setProject(guestEdit.moved()));

      await vi.waitFor(() =>
        expect(loadProxyManifest).toHaveBeenCalledTimes(fetches + 1),
      );
      await vi.waitFor(() =>
        expect(useDawStore.getState().audioError).not.toBeNull(),
      );
      expect(engine.pause).toHaveBeenCalled();
    });

    it("still blocks a host whose render hash changes behind a stale manifest", async () => {
      const before = guestEdit.before();
      useDawStore.getState().hydrate(HOST_PATH, before);
      const stale = manifestFor(before);
      vi.mocked(loadProxyManifest).mockImplementation(async () => stale);
      renderHook(() => useProxyTransport());
      await ready();
      act(() => useDawStore.getState().setIsPlaying(true));
      engine.pause.mockClear();

      act(() => useDawStore.getState().setProject(guestEdit.fx()));

      await vi.waitFor(() =>
        expect(useDawStore.getState().audioError).not.toBeNull(),
      );
      expect(engine.pause).toHaveBeenCalled();
    });

    it("keeps the host coded failure message and refetches Original after proxy_generation_unavailable", async () => {
      const proj = hostProject();
      useDawStore.getState().hydrate(HOST_PATH, proj);
      useDawStore.getState().setAuditionMode("raw");
      vi.mocked(loadProxyManifest).mockImplementation(async (_path, mode) => ({
        ...manifestFor(proj),
        mode: mode ?? "edited",
      }));

      renderHook(() => useProxyTransport());
      await ready();
      const ref = {
        kind: "track" as const,
        artifactId: "host",
        hash: "a".repeat(16),
        index: 0,
        url: "/api/proxy/original/host/" + "a".repeat(16) + "/0",
      };
      const failure = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onFailure;
      act(() =>
        failure?.(
          new ApiError("gone", "proxy_generation_unavailable", 404),
          ref,
        ),
      );
      await vi.waitFor(() =>
        expect(loadProxyManifest).toHaveBeenCalledTimes(2),
      );
      expect(loadProxyManifest).toHaveBeenLastCalledWith(
        HOST_PATH,
        "original",
        false,
      );
      await vi.waitFor(() =>
        expect(useDawStore.getState().audioError).toBeNull(),
      );

      vi.mocked(loadProxyManifest).mockRejectedValueOnce(
        new ApiError(
          "Source recording could not be decoded.",
          "proxy_artifact_damaged",
          409,
        ),
      );
      act(() => useDawStore.getState().setAuditionMode("mix"));
      await vi.waitFor(() =>
        expect(useDawStore.getState().audioError).toBe(
          "Source recording could not be decoded.",
        ),
      );
    });

    it("asks to fetch freed originals only once the person presses Play", async () => {
      const proj = hostProject();
      useDawStore.getState().hydrate(HOST_PATH, proj);
      vi.mocked(loadProxyManifest).mockRejectedValueOnce(
        new ApiError("freed", "source_released", 404),
      );
      vi.mocked(loadProxyManifest).mockRejectedValueOnce(
        new DOMException("stopped", "AbortError"),
      );
      vi.mocked(loadProxyManifest).mockImplementation(async (_path, mode) => ({
        ...manifestFor(proj),
        mode: mode ?? "edited",
      }));

      renderHook(() => useProxyTransport());
      await vi.waitFor(() =>
        expect(useDawStore.getState().audioError).toBe("freed"),
      );
      expect(loadProxyManifest).toHaveBeenLastCalledWith(
        HOST_PATH,
        "edited",
        false,
      );
      act(() => useDawStore.getState().setIsPlaying(true));

      await vi.waitFor(() =>
        expect(loadProxyManifest).toHaveBeenLastCalledWith(
          HOST_PATH,
          "edited",
          true,
          expect.any(String),
        ),
      );
      const firstPress = vi.mocked(loadProxyManifest).mock.lastCall?.[3];
      await vi.waitFor(() =>
        expect(useDawStore.getState().audioError).not.toBe("freed"),
      );
      act(() => useDawStore.getState().setIsPlaying(true));

      await vi.waitFor(() =>
        expect(loadProxyManifest).toHaveBeenCalledTimes(3),
      );
      expect(loadProxyManifest).toHaveBeenLastCalledWith(
        HOST_PATH,
        "edited",
        true,
        expect.any(String),
      );
      // Each Play press is its own: the server tells it from a resend of the last.
      const secondPress = vi.mocked(loadProxyManifest).mock.lastCall?.[3];
      expect(secondPress).not.toBe(firstPress);
    });

    it("keeps timeline_empty tracks silent and resets scope if source audio is removed and restored", async () => {
      const emptied = minimalProject({
        project_path: HOST_PATH,
        tracks: [
          sampleTrack({ id: "host", duration_sec: 60 }),
          sampleTrack({
            id: "cleared",
            duration_sec: 60,
            timeline_empty: true,
          }),
        ],
      });
      useDawStore.getState().hydrate(HOST_PATH, emptied);
      vi.mocked(loadProxyManifest).mockImplementation(async (_path, mode) => ({
        ...hostProxyManifest(emptied),
        tracks: {
          ...hostProxyManifest(emptied).tracks,
          cleared: {
            ...hostProxyManifest(emptied).tracks.host!,
            hash: "b".repeat(16),
          },
        },
        mode: mode ?? "edited",
      }));

      const { result } = renderHook(() => useProxyTransport());
      await ready();
      expect(result.current).toBe(true);
      const sentClips = engine.setSnapshot.mock.calls.at(-1)?.[0].clipsByTrack;
      expect(sentClips?.host).toHaveLength(1);
      expect(sentClips?.cleared).toBeUndefined();

      // Remove all source audio, then restore it on the same projectPath/epoch.
      act(() =>
        useDawStore
          .getState()
          .setProject(minimalProject({ project_path: HOST_PATH, tracks: [] })),
      );
      await act(async () => {});
      expect(result.current).toBe(false);

      vi.mocked(loadProxyManifest).mockClear();
      act(() => useDawStore.getState().setProject(emptied));
      await vi.waitFor(() =>
        expect(loadProxyManifest).toHaveBeenCalledWith(
          HOST_PATH,
          "edited",
          false,
        ),
      );
      await vi.waitFor(() => expect(result.current).toBe(true));
    });
  });
});

describe("useProxyTransport: audio that cannot be fetched for now", () => {
  const ref = {
    kind: "track",
    artifactId: "host",
    hash: "a".repeat(16),
    index: 1,
    url: "chunk-url",
  } as const;
  const offline = () =>
    new ApiError("host offline", null, 503, null, { detail: "host offline" });
  const paused = () =>
    new ApiError(
      "sharing paused",
      null,
      503,
      null,
      { detail: "sharing paused" },
      3600,
    );

  beforeEach(() => {
    vi.clearAllMocks();
    useDawStore.setState(useDawStore.getInitialState(), true);
    audioContexts.instances.length = 0;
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
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  async function playing() {
    const hook = renderHook(() => useProxyTransport());
    await ready();
    act(() => useDawStore.getState().setIsPlaying(true));
    vi.useFakeTimers();
    engine.play.mockClear();
    const failure = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onFailure;
    const fail = (error: unknown) => act(() => failure?.(error, ref));
    const wait = (ms: number) =>
      act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });
    return { hook, fail, wait };
  }

  it("says the host is away, keeps the play intent and resumes when a chunk arrives", async () => {
    const { fail, wait } = await playing();
    vi.mocked(cachedFetchArrayBuffer).mockRejectedValue(offline());
    fail(offline());
    expect(useDawStore.getState().audioError).toBe(AUDIO_WAITING_HOST);
    expect(useDawStore.getState().isPlaying).toBe(true);
    await wait(120_000);
    const tries = vi.mocked(cachedFetchArrayBuffer).mock.calls.length;
    expect(tries).toBeGreaterThan(1);
    expect(tries).toBeLessThan(10);
    expect(engine.play).not.toHaveBeenCalled();
    vi.mocked(cachedFetchArrayBuffer).mockResolvedValue(new ArrayBuffer(1));
    await wait(60_000);
    expect(engine.play).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().audioError).toBeNull();
    expect(useDawStore.getState().isPlaying).toBe(true);
  });

  it("says the link is paused and waits as long as Retry-After asks", async () => {
    const { fail, wait } = await playing();
    fail(paused());
    expect(useDawStore.getState().audioError).toBe(AUDIO_WAITING_PAUSED);
    await wait(3_500_000);
    expect(cachedFetchArrayBuffer).not.toHaveBeenCalled();
    vi.mocked(cachedFetchArrayBuffer).mockResolvedValue(new ArrayBuffer(1));
    await wait(2_000_000);
    expect(engine.play).toHaveBeenCalledTimes(1);
  });

  it("asks at once when the host answers again", async () => {
    const { fail, wait } = await playing();
    vi.mocked(cachedFetchArrayBuffer).mockResolvedValue(new ArrayBuffer(1));
    fail(paused());
    act(() => {
      noteReviewTransportFailure("tok");
      noteReviewTransportFailure("tok");
    });
    act(() => noteReviewAnswer("tok"));
    await wait(0);
    expect(engine.play).toHaveBeenCalledTimes(1);
  });

  it("stays quiet through a short rate limit", async () => {
    const { fail, wait } = await playing();
    vi.mocked(cachedFetchArrayBuffer).mockResolvedValue(new ArrayBuffer(1));
    fail(new ApiError("slow down", "rate_limited", 429, null, null, 1));
    expect(useDawStore.getState().audioError).toBeNull();
    expect(useDawStore.getState().isPlaying).toBe(true);
    await wait(2_000);
    expect(engine.play).toHaveBeenCalledTimes(1);
  });

  it("Pause ends the wait: nothing resumes later", async () => {
    const { fail, wait } = await playing();
    vi.mocked(cachedFetchArrayBuffer).mockResolvedValue(new ArrayBuffer(1));
    fail(offline());
    act(() => useDawStore.getState().setIsPlaying(false));
    expect(useDawStore.getState().audioError).toBeNull();
    await wait(60_000);
    expect(cachedFetchArrayBuffer).not.toHaveBeenCalled();
    expect(engine.play).not.toHaveBeenCalled();
  });

  it("a seek while waiting tries the new place at once", async () => {
    const { fail, wait } = await playing();
    fail(offline());
    act(() => useDawStore.getState().setPlayheadSec(1));
    await wait(0);
    expect(engine.play).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().audioError).toBeNull();
  });

  it("clearing the error (the Retry button) tries at once", async () => {
    const { fail, wait } = await playing();
    fail(offline());
    act(() => useDawStore.getState().setAudioError(null));
    await wait(0);
    expect(engine.play).toHaveBeenCalledTimes(1);
  });

  const hangs = () => new Promise<ArrayBuffer>(() => {});
  const askSignal = () =>
    vi.mocked(cachedFetchArrayBuffer).mock.calls.at(-1)?.[2]?.signal;

  it("gives up on a request that never answers and asks again", async () => {
    const { fail, wait } = await playing();
    vi.mocked(cachedFetchArrayBuffer).mockImplementation(hangs);
    fail(offline());
    await wait(3_000);
    expect(cachedFetchArrayBuffer).toHaveBeenCalledTimes(1);
    const first = askSignal();
    await wait(30_000);
    expect(first?.aborted).toBe(true);
    expect(vi.mocked(cachedFetchArrayBuffer).mock.calls.length).toBeGreaterThan(
      1,
    );
    expect(useDawStore.getState().audioError).toBe(AUDIO_WAITING_SERVER);
  });

  it("says the host is busy when a held request stalls but the host answers", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("{}")),
    );
    const { fail, wait } = await playing();
    vi.mocked(cachedFetchArrayBuffer).mockImplementation(hangs);
    fail(offline());
    await wait(30_000);
    expect(useDawStore.getState().audioError).toBe(
      "The host's computer is busy. Playback resumes by itself when it answers.",
    );
    expect(useDawStore.getState().isPlaying).toBe(true);
  });

  it("gives the engine a way to ask this link's host", async () => {
    const fetch = vi.fn(async (_url: string) => new Response("{}"));
    vi.stubGlobal("fetch", fetch);
    await playing();
    const options = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[3];
    await expect(options?.hostAnswers?.()).resolves.toBe(true);
    expect(fetch.mock.calls.at(-1)?.[0]).toBe("/api/review/tok/daw/meta");
  });

  it("keeps a slow request that is still receiving", async () => {
    const { fail, wait } = await playing();
    let progress: (() => void) | undefined;
    vi.mocked(cachedFetchArrayBuffer).mockImplementation((_key, _ref, io) => {
      progress = io?.onProgress;
      return hangs();
    });
    fail(offline());
    await wait(3_000);
    for (let i = 0; i < 6; i++) {
      await wait(10_000);
      progress?.();
    }
    expect(cachedFetchArrayBuffer).toHaveBeenCalledTimes(1);
    expect(askSignal()?.aborted).toBe(false);
  });

  it("asks at once when the device comes online", async () => {
    const { fail, wait } = await playing();
    vi.mocked(cachedFetchArrayBuffer).mockResolvedValue(new ArrayBuffer(1));
    fail(paused());
    act(() => void window.dispatchEvent(new Event("online")));
    await wait(0);
    expect(engine.play).toHaveBeenCalledTimes(1);
  });

  it("says the link is busy once quiet tries have not helped", async () => {
    const { fail, wait } = await playing();
    const busy = new ApiError("slow down", "rate_limited", 429);
    vi.mocked(cachedFetchArrayBuffer).mockRejectedValue(busy);
    fail(busy);
    expect(useDawStore.getState().audioError).toBeNull();
    await wait(30_000);
    expect(useDawStore.getState().audioError).toBe(AUDIO_WAITING_BUSY);
  });

  it.each([
    ["the player is closed", (hook: { unmount(): void }) => hook.unmount()],
    [
      "playback is blocked",
      () => {
        const failure = vi.mocked(ProxyEngine).mock.calls.at(-1)?.[2].onFailure;
        failure?.(new ApiError("broken", null, 500), ref);
      },
    ],
    [
      "a source preview takes over",
      () =>
        useDawStore.setState({
          sourcePreview: { playing: true } as NonNullable<
            ReturnType<typeof useDawStore.getState>["sourcePreview"]
          >,
        }),
    ],
  ])("stops asking when %s", async (_name, leave) => {
    const { hook, fail, wait } = await playing();
    fail(offline());
    act(() => {
      leave(hook);
    });
    await wait(600_000);
    expect(cachedFetchArrayBuffer).not.toHaveBeenCalled();
    expect(engine.play).not.toHaveBeenCalled();
  });

  it("Pause aborts the request in flight", async () => {
    const { fail, wait } = await playing();
    vi.mocked(cachedFetchArrayBuffer).mockImplementation(hangs);
    fail(offline());
    await wait(3_000);
    const inFlight = askSignal();
    act(() => useDawStore.getState().setIsPlaying(false));
    expect(inFlight?.aborted).toBe(true);
  });

  it("stops asking once the host says the link is gone", async () => {
    const { fail, wait } = await playing();
    vi.mocked(cachedFetchArrayBuffer).mockRejectedValue(
      new ApiError("This link isn't available", "share_not_found", 404),
    );
    fail(offline());
    await wait(600_000);
    expect(cachedFetchArrayBuffer).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(engine.play).not.toHaveBeenCalled();
  });
});
