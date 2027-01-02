import { act, fireEvent, render, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDevicePixelRatio } from "../hooks/useDevicePixelRatio";
import { useDawStore } from "../state/dawStore";
import {
  editBoundaries,
  minimalProject,
  pendingEditView,
  sampleTrack,
} from "../test/fixtures";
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
import { PendingEditOverlay } from "./PendingEditOverlay";
import {
  PendingLaneEnvProvider,
  useTrackPendingLayout,
} from "./pendingLaneEnv";
import { PENDING_EDGE_HINT } from "./pendingOverlayLabel";
import { SeamLayer } from "./SeamLayer";
import { timelineTestIds } from "./selectors";
import { TrackLane } from "./TrackLane";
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
    useWaveformStatus: (_p: string, k: string, ref: string) =>
      useSyncExternalStore(
        (fn: () => void) => {
          state.listeners.add(fn);
          return () => state.listeners.delete(fn);
        },
        () => state.entries[`${k}:${ref}`] ?? state.entries[ref] ?? null,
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
    const firstTarget = FakeResizeObserver.all[0]!.targets[0];
    expect(firstTarget).toBeDefined();
    expect(FakeResizeObserver.all[0]!.targets.length).toBe(1);
    expect(
      container.querySelectorAll(
        `[data-testid="${timelineTestIds.waveformTile}"]`,
      ).length,
    ).toBe(3);

    rerender(<LaneHarness showFirst={false} />);
    const survivingTargets = FakeResizeObserver.all.at(-1)!.targets;
    expect(survivingTargets.length).toBe(1);
    expect(survivingTargets[0]!.isConnected).toBe(true);
    expect(survivingTargets[0]).not.toBe(firstTarget);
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

  it("mounts ClipEdgeHandlesLive across the 16px threshold without remounting the clip block or waveform", () => {
    const TRACK_ROLE = "dialogue";
    const mediaRef: MediaRef = "track:m1";
    const clip = makeClip("c-edge-threshold", 0, 10);
    const clips = [clip];

    function ThresholdHarness({ zoom }: { zoom: number }) {
      const env = useClipLaneEnvBuilder(clips, zoom);
      return (
        <ClipLaneEnvProvider value={env}>
          <ClipBlock
            clip={clip}
            trackId="t1"
            role={TRACK_ROLE}
            zoomPxPerSec={zoom}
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
        </ClipLaneEnvProvider>
      );
    }

    const view = render(<ThresholdHarness zoom={1} />);
    const blockBefore = view.container.querySelector(".clip-block");
    const waveBefore = view.container.querySelector(".clip-waveform");
    expect(blockBefore).not.toBeNull();
    expect(waveBefore).not.toBeNull();
    expect(view.container.querySelectorAll(".trim-handle")).toHaveLength(0);

    view.rerender(<ThresholdHarness zoom={2} />);
    expect(view.container.querySelector(".clip-block")).toBe(blockBefore);
    expect(view.container.querySelector(".clip-waveform")).toBe(waveBefore);
    expect(view.container.querySelectorAll(".trim-handle")).toHaveLength(2);
  });

  it("renders a single shared pending-edge hint element across multiple pending overlays in a lane", () => {
    const clips = [makeClip("c1", 0, 60)];
    const pendingEdits = [
      pendingEditView({
        id: "p1",
        track_id: "t1",
        track_ids: ["t1"],
        timeline_start: 5,
        timeline_end: 8,
        timeline_spans: [{ start: 5, end: 8 }],
      }),
      pendingEditView({
        id: "p2",
        track_id: "t1",
        track_ids: ["t1"],
        timeline_start: 20,
        timeline_end: 23,
        timeline_spans: [{ start: 20, end: 23 }],
      }),
    ];

    function PendingHarness() {
      const { pendingEnv, entries } = useTrackPendingLayout({
        projectPath: "/tmp/p.json",
        trackId: "t1",
        clips,
        clipIndices: [0],
        pendingEdits,
        selection: null,
        zoomPxPerSec: 10,
        width: 600,
        focusedId: null,
      });
      return (
        <PendingLaneEnvProvider value={pendingEnv}>
          <span id={pendingEnv.edgeHintId} className="sr-only">
            {PENDING_EDGE_HINT}
          </span>
          {entries.map((entry) =>
            entry.kind === "pending" ? (
              <PendingEditOverlay
                key={entry.id}
                edits={entry.edits}
                onlySpan={entry.span}
                trackId="t1"
                zoomPxPerSec={10}
                selected={false}
                timelineWidthPx={600}
                onSelect={() => {}}
              />
            ) : null,
          )}
        </PendingLaneEnvProvider>
      );
    }

    const { container } = render(<PendingHarness />);
    const srHints = container.querySelectorAll("span.sr-only");
    expect(srHints).toHaveLength(1);
    expect(srHints[0]).toHaveTextContent(PENDING_EDGE_HINT);
    expect(container.querySelectorAll(".pending-overlay")).toHaveLength(2);
  });

  it("shares waveform fallback style lookup and null-meta layer parity inside LaneWaveformEnvProvider", () => {
    const styleSpy = vi.spyOn(window, "getComputedStyle");

    function DualWaveformHarness() {
      const env = useLaneWaveformEnvBuilder(80, { bridgedStatus: true });
      return (
        <LaneWaveformEnvProvider value={env}>
          <WaveformLayer {...WAVEFORM_LAYER_PROPS} />
          <WaveformLayer {...WAVEFORM_LAYER_PROPS} clipLeftCss={200} />
        </LaneWaveformEnvProvider>
      );
    }

    const { container } = render(<DualWaveformHarness />);
    const layers = container.querySelectorAll(
      `[data-testid="${timelineTestIds.waveform}"]`,
    );
    expect(layers).toHaveLength(2);
    expect(styleSpy.mock.calls.length).toBeLessThanOrEqual(3);
    styleSpy.mockRestore();
  });

  it("keeps SeamLayer zoom-invariant while computing roll px/sec at the live zoom", () => {
    const left = { ...makeClip("seam-l", 0, 10), source_duration_sec: 60 };
    const right = {
      ...makeClip("seam-r", 10, 20),
      source_start: 10,
      source_end: 20,
      source_duration_sec: 60,
    };
    act(() => {
      useDawStore.getState().hydrate(
        "/tmp/p.json",
        minimalProject({
          project_path: "/tmp/p.json",
          timeline_duration_sec: 30,
          tracks: [sampleTrack({ id: "t1" })],
          clips: { tracks: { t1: [left, right] }, clip_count: 2 },
          edit_boundaries: editBoundaries([left, right]),
        }),
      );
    });

    const view = render(
      <SeamLayer
        trackId="t1"
        zoomPxPerSec={10}
        rollPreview={null}
        onRollPreview={() => {}}
        isMoving={() => false}
        onSelectSeam={() => {}}
        viewWindow={null}
        retainClipIds={new Set()}
      />,
    );
    const mark = view.container.querySelector(".seam-mark") as HTMLElement;
    expect(mark.style.left).toBe("100px");

    view.rerender(
      <SeamLayer
        trackId="t1"
        zoomPxPerSec={20}
        rollPreview={null}
        onRollPreview={() => {}}
        isMoving={() => false}
        onSelectSeam={() => {}}
        viewWindow={null}
        retainClipIds={new Set()}
      />,
    );
    expect(
      (view.container.querySelector(".seam-mark") as HTMLElement).style.left,
    ).toBe("200px");
  });

  it("bridges FX stale-stem fallback refs and moveGhosts raw refs in TrackLane", () => {
    stubWaveformLayerDom(vi.fn());
    stubResizeObserver({ reportOnObserve: true });
    const hostTrack = {
      ...sampleTrack({ id: "host", label: "Host" }),
      fx_count: 1,
      stem_is_fresh: false,
    };
    const guestTrack = sampleTrack({ id: "guest", label: "Guest" });
    const hostClip = {
      ...makeClip("c-host", 0, 10),
      track_id: "host",
      source_id: "src-host",
    };
    const ghostClip = {
      ...makeClip("c-ghost", 12, 22),
      track_id: "guest",
      source_id: "src-guest",
    };
    state.entries["raw:source:src-host"] = ready();
    state.entries["raw:source:src-guest"] = ready();
    act(() => {
      useDawStore.setState({
        auditionMode: "fx",
        scrollLeft: 0,
        timelineViewportWidth: 1000,
      });
      useDawStore.getState().hydrate(
        "/tmp/p.json",
        minimalProject({
          project_path: "/tmp/p.json",
          timeline_duration_sec: 30,
          tracks: [hostTrack, guestTrack],
          clips: {
            tracks: { host: [hostClip], guest: [ghostClip] },
            clip_count: 2,
          },
        }),
      );
    });

    const { container } = render(
      <TrackLane
        track={hostTrack}
        trackIndex={0}
        clips={[hostClip]}
        width={1000}
        laneHeight={104}
        zoomPxPerSec={20}
        projectPath="/tmp/p.json"
        selection={null}
        moveGhosts={[
          { clip: ghostClip, originTrackId: "guest", trackIndex: 1 },
        ]}
        showLevels={false}
        envelopes={[]}
        appliedRecords={[]}
        pendingEdits={[]}
        onSeek={() => {}}
        onSelectClip={() => {}}
        onSelectPending={() => {}}
        onSelectSeam={() => {}}
      />,
    );
    const hostWave = container.querySelector(
      `[data-clip-id="c-host"] [data-testid="${timelineTestIds.waveform}"]`,
    );
    const ghostWave = container.querySelector(
      `[data-clip-id="c-ghost"].clip-move-ghost [data-testid="${timelineTestIds.waveform}"]`,
    );
    expect(
      hostWave?.querySelectorAll(
        `[data-testid="${timelineTestIds.waveformTile}"]`,
      ).length,
    ).toBeGreaterThan(0);
    expect(
      ghostWave?.querySelectorAll(
        `[data-testid="${timelineTestIds.waveformTile}"]`,
      ).length,
    ).toBeGreaterThan(0);
  });

  it("clears bridged TrackLane waveforms on unavailable while holding across unready switches", () => {
    stubWaveformLayerDom(vi.fn());
    stubResizeObserver({ reportOnObserve: true });
    const hostTrack = sampleTrack({ id: "host", label: "Host" });
    const clipA = {
      ...makeClip("c-avail", 0, 10),
      track_id: "host",
      source_id: "src-a",
    };
    const clipB = {
      ...clipA,
      source_id: "src-b",
    };
    const notifyEntries = () => {
      act(() => {
        for (const fn of state.listeners) fn();
      });
    };
    state.entries["raw:source:src-a"] = ready();
    act(() => {
      useDawStore.setState({
        auditionMode: "raw",
        scrollLeft: 0,
        timelineViewportWidth: 1000,
      });
      useDawStore.getState().hydrate(
        "/tmp/p.json",
        minimalProject({
          project_path: "/tmp/p.json",
          timeline_duration_sec: 30,
          tracks: [hostTrack],
          clips: { tracks: { host: [clipA] }, clip_count: 1 },
        }),
      );
    });

    const view = render(
      <TrackLane
        track={hostTrack}
        trackIndex={0}
        clips={[clipA]}
        width={1000}
        laneHeight={104}
        zoomPxPerSec={20}
        projectPath="/tmp/p.json"
        selection={null}
        showLevels={false}
        envelopes={[]}
        appliedRecords={[]}
        pendingEdits={[]}
        onSeek={() => {}}
        onSelectClip={() => {}}
        onSelectPending={() => {}}
        onSelectSeam={() => {}}
      />,
    );
    const tileCount = () =>
      view.container.querySelectorAll(
        `[data-clip-id="c-avail"] [data-testid="${timelineTestIds.waveformTile}"]`,
      ).length;

    expect(tileCount()).toBeGreaterThan(0);

    // Same ref becoming generating keeps old pyramid tiles.
    state.entries["raw:source:src-a"] = { status: "generating" };
    notifyEntries();
    expect(tileCount()).toBeGreaterThan(0);

    // Switching to an unready ref holds previous tiles until unavailable arrives.
    state.entries["raw:source:src-b"] = { status: "generating" };
    view.rerender(
      <TrackLane
        track={hostTrack}
        trackIndex={0}
        clips={[clipB]}
        width={1000}
        laneHeight={104}
        zoomPxPerSec={20}
        projectPath="/tmp/p.json"
        selection={null}
        showLevels={false}
        envelopes={[]}
        appliedRecords={[]}
        pendingEdits={[]}
        onSeek={() => {}}
        onSelectClip={() => {}}
        onSelectPending={() => {}}
        onSelectSeam={() => {}}
      />,
    );
    expect(tileCount()).toBeGreaterThan(0);

    // Unavailable clears bridged tiles immediately.
    state.entries["raw:source:src-b"] = { status: "unavailable" };
    notifyEntries();
    expect(tileCount()).toBe(0);
  });

  it("re-attaches imperative ResizeObserver to replacement element when first unregisters and disconnects on unmount", () => {
    stubResizeObserver();
    const { result, unmount } = renderHook(() =>
      useLaneWaveformEnvBuilder(104),
    );
    const elA = document.createElement("div");
    const elB = document.createElement("div");
    Object.defineProperty(elA, "clientHeight", {
      configurable: true,
      get: () => 80,
    });
    Object.defineProperty(elB, "clientHeight", {
      configurable: true,
      get: () => 96,
    });

    act(() => {
      result.current.registerLayerEl(elA);
      result.current.registerLayerEl(elB);
    });
    expect(result.current.heightCss).toBe(80);
    expect(FakeResizeObserver.all.at(-1)?.targets).toEqual([elA]);

    act(() => {
      result.current.unregisterLayerEl(elA);
    });
    expect(result.current.heightCss).toBe(96);
    expect(FakeResizeObserver.all.at(-1)?.targets).toEqual([elB]);

    unmount();
    expect(FakeResizeObserver.all.at(-1)?.targets).toEqual([]);
  });
});
