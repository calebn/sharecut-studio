import { act, renderHook } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { rememberFrozenReview } from "../api/project";
import { playbackPositionSec } from "../audio/playbackClock";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { at } from "../test/at";
import { minimalProject, sampleTrack } from "../test/fixtures";
import type { ProjectView } from "../types/project";
import { useAudioTransport } from "./useAudioTransport";

const reviewVersionMock = vi.hoisted(() => ({
  current: null as { versionId: string } | null,
}));
vi.mock("./useReviewVersion", () => ({
  useReviewVersion: () => reviewVersionMock.current,
}));

class FakeAudio extends EventTarget {
  static instances: FakeAudio[] = [];
  preload = "";
  src = "";
  defaultPlaybackRate = 1;
  playbackRate = 1;
  currentTime = 0;
  duration = 60;
  readyState = 1;
  volume = 1;
  paused = true;
  ended = false;

  constructor() {
    super();
    FakeAudio.instances.push(this);
  }

  pause(): void {
    this.paused = true;
  }

  load(): void {}

  removeAttribute(name: string): void {
    if (name === "src") this.src = "";
  }

  play(): Promise<void> {
    this.paused = false;
    return Promise.resolve();
  }
}

function trackProject(mediaPath?: string): ProjectView {
  return minimalProject({
    tracks: [
      sampleTrack({
        duration_sec: mediaPath ? 60 : null,
        media_path: mediaPath ?? null,
      }),
    ],
  });
}

describe("useAudioTransport live timeline non-fallback", () => {
  beforeEach(() => {
    FakeAudio.instances = [];
    vi.stubGlobal("Audio", FakeAudio);
    rememberFrozenReview("live-tok", false);
  });

  afterEach(() => {
    act(() => useDawStore.getState().setIsPlaying(false));
    vi.unstubAllGlobals();
  });

  it("mounts no HTMLAudio timeline players on live host or live share across mix, fx, and raw", () => {
    for (const projectPath of [
      "/tmp/host-live.json",
      shareProjectKey("live-tok"),
    ]) {
      useDawStore
        .getState()
        .hydrate(projectPath, trackProject("raw/primary.wav"));
      for (const mode of ["mix", "fx", "raw"] as const) {
        useDawStore.getState().setAuditionMode(mode);
        const { unmount } = renderHook(() => useAudioTransport());
        expect(FakeAudio.instances.filter((el) => el.src)).toEqual([]);
        expect(useDawStore.getState().audioError).toBeNull();
        unmount();
      }
    }
  });
});

describe("published copy whose project loads after the player mounts", () => {
  beforeEach(() => {
    FakeAudio.instances = [];
    vi.stubGlobal("Audio", FakeAudio);
    rememberFrozenReview("pinned-tok", true);
    reviewVersionMock.current = { versionId: "v1" };
  });
  afterEach(() => {
    act(() => useDawStore.getState().setIsPlaying(false));
    reviewVersionMock.current = null;
    rememberFrozenReview("pinned-tok", false);
    vi.unstubAllGlobals();
  });

  it("creates one player when the project arrives and plays it", async () => {
    const key = shareProjectKey("pinned-tok");
    useDawStore.getState().hydrate(key, null);
    renderHook(() => useAudioTransport());
    expect(FakeAudio.instances).toEqual([]);

    act(() => useDawStore.getState().hydrate(key, trackProject()));
    await act(async () => useDawStore.getState().setIsPlaying(true));

    expect(FakeAudio.instances).toHaveLength(1);
    expect(at(FakeAudio.instances, 0).paused).toBe(false);
    expect(useDawStore.getState().isPlaying).toBe(true);
  });
});

describe("exact raw source preview", () => {
  beforeEach(() => {
    FakeAudio.instances = [];
    vi.stubGlobal("Audio", FakeAudio);
    useDawStore
      .getState()
      .hydrate("/tmp/source-preview.json", trackProject("raw/primary.wav"));
    useDawStore.getState().setAuditionMode("raw");
  });
  afterEach(() => vi.unstubAllGlobals());

  it("reuses the source player for range updates without moving the timeline and clears on stop", async () => {
    const state = useDawStore.getState();
    state.setPlayheadSec(42);
    state.beginSourcePreview({
      ownerId: "word",
      media: {
        kind: "raw",
        trackId: "host",
        sourceId: "extra",
        cacheKey: "version",
      },
      startSec: 2,
      endSec: 3,
    });
    const { unmount } = renderHook(() => useAudioTransport());
    await act(async () => {});
    const player = at(FakeAudio.instances, 0);
    expect(player.src).toContain("source_id=extra");
    expect(player.currentTime).toBe(2);
    expect(player.volume).toBe(1);
    expect(player.playbackRate).toBe(1);
    act(() =>
      state.beginSourcePreview({
        ownerId: "word",
        media: {
          kind: "raw",
          trackId: "host",
          sourceId: "extra",
          cacheKey: "version",
        },
        startSec: 2.02,
        endSec: 3,
      }),
    );
    await act(async () => {});
    expect(FakeAudio.instances).toHaveLength(1);
    expect(player.currentTime).toBe(2.02);
    expect(useDawStore.getState().playheadSec).toBe(42);
    expect(playbackPositionSec() ?? 42).toBe(42);
    act(() => state.stopPlayback());
    expect(useDawStore.getState().sourcePreview).toBeNull();
    unmount();
  });

  it("pins a source preview to 1x even while playback speed changes", async () => {
    const state = useDawStore.getState();
    state.setPlaybackSpeed(2);
    state.beginSourcePreview({
      ownerId: "word",
      media: {
        kind: "raw",
        trackId: "host",
        sourceId: "extra",
        cacheKey: "version",
      },
      startSec: 1,
      endSec: 2,
    });
    const { unmount } = renderHook(() => useAudioTransport());
    await act(async () => {});
    const player = at(FakeAudio.instances, 0);
    expect(player.playbackRate).toBe(1);
    act(() => state.setPlaybackSpeed(1.5));
    expect(player.playbackRate).toBe(1);
    unmount();
  });
});

describe("rendered boundary source preview", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("uses a single player for the server-issued audition window", async () => {
    FakeAudio.instances = [];
    vi.stubGlobal("Audio", FakeAudio);
    const state = useDawStore.getState();
    state.hydrate(
      "/tmp/boundary-preview.json",
      trackProject("raw/primary.wav"),
    );
    state.beginSourcePreview({
      ownerId: "boundary-editor",
      media: { kind: "rendered", url: "/api/boundary/audio/opaque?token=host" },
      startSec: 0,
      endSec: 2,
    });
    const { unmount } = renderHook(() => useAudioTransport());
    await act(async () => {});
    expect(FakeAudio.instances).toHaveLength(1);
    expect(FakeAudio.instances[0]?.src).toContain(
      "/api/boundary/audio/opaque?token=host",
    );
    expect(FakeAudio.instances[0]?.currentTime).toBe(0);
    act(() => state.releaseSourcePreview("boundary-editor"));
    expect(useDawStore.getState().sourcePreview).toBeNull();
    unmount();
  });
});

describe("source preview asset error ownership", () => {
  afterEach(() => vi.unstubAllGlobals());

  it.each([
    ["source-a", "source-b"],
    ["source-a", null],
    [null, "source-b"],
  ])(
    "ignores %s errors after %s takes over before passive cleanup",
    async (before, after) => {
      FakeAudio.instances = [];
      vi.stubGlobal("Audio", FakeAudio);
      const state = useDawStore.getState();
      state.hydrate("/tmp/asset-ownership", trackProject("raw/primary.wav"));
      state.setIsPlaying(false);
      state.setAuditionMode("raw");
      const begin = (sourceId: string) =>
        state.beginSourcePreview({
          ownerId: "editor",
          media: { kind: "raw", trackId: "host", sourceId, cacheKey: sourceId },
          startSec: 0,
          endSec: 1,
        });
      if (before) begin(before);
      let injectOldError = false;
      const view = renderHook(() => {
        useAudioTransport();
        const sourceId = useDawStore((s) =>
          s.sourcePreview?.media.kind === "raw"
            ? s.sourcePreview.media.sourceId
            : null,
        );
        useLayoutEffect(() => {
          if (injectOldError && FakeAudio.instances[0]) {
            FakeAudio.instances[0].dispatchEvent(new Event("error"));
          }
        }, [sourceId]);
      });
      await act(async () => {});
      act(() => {
        injectOldError = true;
        if (after) begin(after);
        else state.setIsPlaying(true);
      });
      expect(useDawStore.getState().audioError).toBeNull();
      expect(useDawStore.getState().sourcePreviewError).toBeNull();
      if (after) {
        expect(useDawStore.getState().sourcePreview?.playing).toBe(true);
      }
      view.unmount();
    },
  );
});

describe("useAudioTransport frozen review (#3605)", () => {
  beforeEach(() => {
    FakeAudio.instances = [];
    vi.stubGlobal("Audio", FakeAudio);
    rememberFrozenReview("frozen", true);
    useDawStore.getState().hydrate(
      shareProjectKey("frozen"),
      minimalProject({
        tracks: [sampleTrack({ id: "host" }), sampleTrack({ id: "guest" })],
      }),
    );
    useDawStore.getState().setAuditionMode("mix");
  });

  afterEach(() => {
    act(() => useDawStore.getState().setIsPlaying(false));
    rememberFrozenReview("frozen", false);
    vi.unstubAllGlobals();
  });

  it("plays the published mix even with a listen-only mute or a raw audition", () => {
    act(() => {
      useDawStore.getState().setViewerMuteMap({ host: true });
      useDawStore.getState().setAuditionMode("raw");
    });
    renderHook(() => useAudioTransport());
    const live = FakeAudio.instances.filter((el) => el.src);
    expect(live).toHaveLength(1);
    expect(new URL(live[0]!.src, "http://x").searchParams.get("kind")).toBe(
      "premix",
    );
  });

  it("seeks the published mix to the playhead and applies forward speed", () => {
    renderHook(() => useAudioTransport());
    const player = FakeAudio.instances.find((el) => el.src)!;
    act(() => useDawStore.getState().setPlayheadSec(42, "seek"));
    expect(player.currentTime).toBe(42);
    act(() => useDawStore.getState().setPlaybackSpeed(1.5));
    expect(player.playbackRate).toBe(1.5);
  });

  it("keys the published mix by version and rebuilds it when a following link changes version", () => {
    reviewVersionMock.current = { versionId: "v1" };
    const { rerender } = renderHook(() => useAudioTransport());
    const first = FakeAudio.instances.find((el) => el.src)!;
    expect(new URL(first.src, "http://x").searchParams.get("v")).toBe("v1");
    reviewVersionMock.current = { versionId: "v2" };
    rerender();
    const rebuilt = FakeAudio.instances.filter((el) => el.src && el !== first);
    expect(rebuilt).toHaveLength(1);
    expect(new URL(rebuilt[0]!.src, "http://x").searchParams.get("v")).toBe(
      "v2",
    );
    reviewVersionMock.current = null;
  });
});
