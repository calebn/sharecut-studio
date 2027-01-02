import { act, fireEvent, render, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDevicePixelRatio } from "../hooks/useDevicePixelRatio";
import { useDawStore } from "../state/dawStore";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import {
  CLIP_FILL,
  readyEntry as ready,
  restoreWaveformLayerDom,
  stubWaveformLayerDom,
  WAVEFORM_LAYER_PROPS,
} from "../test/waveform";
import type { ClipRow } from "../types/project";
import { _resetCoachTipsForTests, coachTipOwner } from "../utils/coachTip";
import { replacePcmRequests } from "../waveform/pcmStore";
import { replaceTileRequests } from "../waveform/pyramidStore";
import type { MediaRef } from "../waveform/types";
import { ClipBlock } from "./ClipBlock";
import { ClipLaneEnvProvider, useClipLaneEnvBuilder } from "./clipLaneEnv";
import { timelineTestIds } from "./selectors";
import {
  buildClipTimeIndex,
  clipKeyMatches,
  combineClipKeys,
  findClipIdsAtTime,
  useLaneClipFocusNotifier,
  useLaneSnapFocus,
} from "./useLaneSnapFocus";
import { WaveformLayer } from "./WaveformLayer";
import {
  LaneWaveformEnvProvider,
  useLaneWaveformEnvBuilder,
} from "./waveformLaneEnv";

const state = vi.hoisted(() => ({
  entries: {} as Record<string, unknown>,
  listeners: new Set<() => void>(),
}));

vi.mock("../waveform/statusStore", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../waveform/statusStore")>();
  const { useSyncExternalStore } = await import("react");
  return {
    ...actual,
    useWaveformStatus: (_p: string, _k: string, ref: string) =>
      useSyncExternalStore(
        (fn: () => void) => {
          state.listeners.add(fn);
          return () => state.listeners.delete(fn);
        },
        () => state.entries[ref] ?? null,
      ),
    useLaneWaveformStatus: () => "ready",
  };
});

function makeClip(
  id: string,
  timelineStart: number,
  timelineEnd: number,
): ClipRow {
  return {
    id,
    track_id: "t1",
    source_id: "s1",
    source_start: timelineStart,
    source_end: timelineEnd,
    timeline_start: timelineStart,
    timeline_end: timelineEnd,
    fade_in_ms: 0,
    fade_out_ms: 0,
    join_in_mode: "fade",
    recording_key: null,
    source_duration_sec: 100,
  };
}

function naiveMatches(clips: readonly ClipRow[], timeSec: number): Set<string> {
  const eps = 1e-6;
  const out = new Set<string>();
  for (const c of clips) {
    if (timeSec >= c.timeline_start - eps && timeSec <= c.timeline_end + eps) {
      out.add(c.id);
    }
  }
  return out;
}

describe("findClipIdsAtTime and useLaneSnapFocus parity", () => {
  afterEach(() => {
    useDawStore.setState({
      splitHoverSec: null,
      isPlaying: false,
      playheadSec: 0,
    });
  });

  it("matches naive boundary and overlap predicate across abutting, overlapping, and unsorted clips", () => {
    const abutting = [
      makeClip("c1", 0, 10),
      makeClip("c2", 10, 20),
      makeClip("c3", 25, 40),
    ];
    const overlapping = [
      makeClip("long", 0, 50),
      makeClip("mid", 10, 20),
      makeClip("short", 12, 14),
      makeClip("tail", 45, 60),
    ];
    const unsorted = [makeClip("u2", 20, 30), makeClip("u1", 0, 15)];

    for (const list of [[], abutting, overlapping, unsorted]) {
      const idx = buildClipTimeIndex(list);
      for (const probe of [
        -1,
        0,
        5,
        10,
        10 + 5e-7,
        13,
        20,
        22,
        25,
        45,
        55,
        70,
      ]) {
        const key = findClipIdsAtTime(idx, probe);
        const expected = naiveMatches(list, probe);
        for (const c of list) {
          expect(clipKeyMatches(key, c.id)).toBe(expected.has(c.id));
        }
      }
    }
  });

  it("tracks splitHoverSec and paused playhead separately when hovering a different clip", () => {
    const clips = [
      makeClip("a", 0, 10),
      makeClip("b", 10, 20),
      makeClip("c", 20, 30),
    ];
    useDawStore.setState({
      splitHoverSec: 25,
      isPlaying: false,
      playheadSec: 5,
    });
    const { result, rerender } = renderHook(() => useLaneSnapFocus(clips));
    expect(clipKeyMatches(result.current.splitClipKey, "c")).toBe(true);
    expect(clipKeyMatches(result.current.splitClipKey, "a")).toBe(false);
    expect(clipKeyMatches(result.current.snapClipKey, "c")).toBe(true);
    expect(clipKeyMatches(result.current.snapClipKey, "a")).toBe(true);
    expect(clipKeyMatches(result.current.snapClipKey, "b")).toBe(false);

    act(() => {
      useDawStore.setState({
        splitHoverSec: null,
        isPlaying: true,
        playheadSec: 5,
      });
    });
    rerender();
    expect(result.current.splitClipKey).toBe("");
    expect(result.current.snapClipKey).toBe("");
  });

  it("combines single and multi-clip keys cleanly", () => {
    const k = combineClipKeys("\0a\0b\0", "c");
    expect(clipKeyMatches(k, "a")).toBe(true);
    expect(clipKeyMatches(k, "b")).toBe(true);
    expect(clipKeyMatches(k, "c")).toBe(true);
    expect(clipKeyMatches(k, "d")).toBe(false);
  });

  it("useLaneClipFocusNotifier notifies only clip ids whose focus mask changes", () => {
    const clips = [
      makeClip("a", 0, 10),
      makeClip("b", 10, 20),
      makeClip("c", 20, 30),
    ];
    useDawStore.setState({
      splitHoverSec: null,
      isPlaying: false,
      playheadSec: 5,
    });
    const { result } = renderHook(() => useLaneClipFocusNotifier(clips));
    expect(result.current.getMask("a")).toBe(2);
    expect(result.current.getMask("b")).toBe(0);
    expect(result.current.getMask("c")).toBe(0);

    const aSpy = vi.fn();
    const bSpy = vi.fn();
    const cSpy = vi.fn();
    const unsubA = result.current.subscribe("a", aSpy);
    const unsubB = result.current.subscribe("b", bSpy);
    const unsubC = result.current.subscribe("c", cSpy);

    act(() => {
      useDawStore.setState({ playheadSec: 7 });
    });
    expect(aSpy).not.toHaveBeenCalled();
    expect(bSpy).not.toHaveBeenCalled();
    expect(cSpy).not.toHaveBeenCalled();

    act(() => {
      useDawStore.setState({ playheadSec: 15, splitHoverSec: 25 });
    });
    expect(aSpy).toHaveBeenCalledTimes(1);
    expect(bSpy).toHaveBeenCalledTimes(1);
    expect(cSpy).toHaveBeenCalledTimes(1);
    expect(result.current.getMask("a")).toBe(0);
    expect(result.current.getMask("b")).toBe(2);
    expect(result.current.getMask("c")).toBe(3);

    unsubA();
    unsubB();
    unsubC();
  });
});

describe("LaneWaveformEnv and DPR sharing", () => {
  const restore = new Set<() => void>();

  afterEach(() => {
    for (const fn of restore) fn();
    restore.clear();
    restoreWaveformLayerDom();
    state.entries = {};
    state.listeners.clear();
  });

  it("shares a single ResizeObserver across sibling WaveformLayers and re-observes on unmount of the first", () => {
    const drawImage = vi.fn();
    stubWaveformLayerDom(drawImage);
    const entry = ready();
    const mediaRef: MediaRef = "track:src1";
    state.entries[mediaRef] = entry;
    useDawStore.setState({
      projectPath: "/tmp/p",
      scrollLeft: 0,
      timelineViewportWidth: 1200,
    });

    function LaneHarness({ showFirst }: { showFirst: boolean }) {
      const env = useLaneWaveformEnvBuilder(72);
      return (
        <LaneWaveformEnvProvider value={env}>
          <div className="clip-block" style={{ backgroundColor: CLIP_FILL }}>
            {showFirst ? (
              <WaveformLayer
                {...WAVEFORM_LAYER_PROPS}
                mediaRef={mediaRef}
                clipLeftCss={0}
                clipWidthCss={200}
              />
            ) : null}
          </div>
          <div className="clip-block" style={{ backgroundColor: CLIP_FILL }}>
            <WaveformLayer
              {...WAVEFORM_LAYER_PROPS}
              mediaRef={mediaRef}
              clipLeftCss={220}
              clipWidthCss={200}
            />
          </div>
          <div className="clip-block" style={{ backgroundColor: CLIP_FILL }}>
            <WaveformLayer
              {...WAVEFORM_LAYER_PROPS}
              mediaRef={mediaRef}
              clipLeftCss={440}
              clipWidthCss={200}
            />
          </div>
        </LaneWaveformEnvProvider>
      );
    }

    const { rerender, container } = render(<LaneHarness showFirst />);
    expect(FakeResizeObserver.all.length).toBe(1);
    expect(FakeResizeObserver.all[0]!.targets.length).toBe(1);
    expect(
      container.querySelectorAll(
        `[data-testid="${timelineTestIds.waveformTile}"]`,
      ).length,
    ).toBe(3);

    rerender(<LaneHarness showFirst={false} />);
    expect(FakeResizeObserver.all.at(-1)!.targets.length).toBe(1);
    expect(
      container.querySelectorAll(
        `[data-testid="${timelineTestIds.waveformTile}"]`,
      ).length,
    ).toBe(2);
  });

  it("attaches one shared window resize listener for many useDevicePixelRatio callers", () => {
    const addSpy = vi.spyOn(window, "addEventListener");
    const removeSpy = vi.spyOn(window, "removeEventListener");
    restore.add(() => {
      addSpy.mockRestore();
      removeSpy.mockRestore();
    });

    const hooks = Array.from({ length: 12 }, () =>
      renderHook(() => useDevicePixelRatio()),
    );
    const resizeAdds = addSpy.mock.calls.filter(([type]) => type === "resize");
    expect(resizeAdds.length).toBe(1);

    for (const h of hooks) h.unmount();
    const resizeRemoves = removeSpy.mock.calls.filter(
      ([type]) => type === "resize",
    );
    expect(resizeRemoves.length).toBe(1);
  });

  it("skips tile/pcm request churn for empty unqueued owners", () => {
    expect(() => {
      replaceTileRequests("never-queued", []);
      replacePcmRequests("never-queued", []);
    }).not.toThrow();
  });

  it("raises and cleans up trim coach tip lazily inside ClipLaneEnvProvider", () => {
    localStorage.clear();
    _resetCoachTipsForTests();
    HTMLElement.prototype.setPointerCapture = vi.fn();
    stubWaveformLayerDom(vi.fn());
    stubResizeObserver({ reportOnObserve: true });
    useDawStore.setState({ projectPath: "/tmp/p", pointerKind: "coarse" });

    const TRACK_ROLE = "dialogue";
    const mediaRef: MediaRef = "track:src1";
    const clips = [makeClip("c1", 0, 10), makeClip("c2", 12, 20)];
    function LaneClipsHarness() {
      const clipEnv = useClipLaneEnvBuilder(clips);
      return (
        <ClipLaneEnvProvider value={clipEnv}>
          {clips.map((c) => (
            <ClipBlock
              key={c.id}
              clip={c}
              trackId="t1"
              role={TRACK_ROLE}
              zoomPxPerSec={20}
              color="var(--color-clip-dialogue-0)"
              selected={false}
              mediaRef={mediaRef}
              nextClip={null}
              neighborSourceLo={0}
              neighborSourceHi={100}
              rollPreview={null}
              onSelect={() => {}}
              onSelectClip={() => {}}
              canMove
            />
          ))}
        </ClipLaneEnvProvider>
      );
    }

    const { container, unmount } = render(<LaneClipsHarness />);
    expect(coachTipOwner()).toBeNull();
    const firstHit = container.querySelector('[data-clip-id="c1"] .clip-hit');
    expect(firstHit).not.toBeNull();
    fireEvent.pointerDown(firstHit!, {
      pointerType: "touch",
      isPrimary: true,
      pointerId: 4,
    });
    expect(coachTipOwner()).not.toBeNull();
    unmount();
    expect(coachTipOwner()).toBeNull();
  });
});
