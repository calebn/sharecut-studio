import { act, fireEvent, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { focusLaneJump } from "../commands/itemStops";
import { useDawStore } from "../state/dawStore";
import { selectedClipIdsOf } from "../state/selection";
import {
  appliedEditRecord,
  clipRow,
  editBoundaries,
  minimalProject,
  pendingEditView,
  sampleTrack,
} from "../test/fixtures";
import type { Selection } from "../types/project";
import * as joinPairsModule from "./joinPairs";
import * as laneEntriesModule from "./laneEntries";
import {
  drawnLaneEntries,
  laneEntries,
  pendingLaneEntries,
} from "./laneEntries";
import * as lanePropsModule from "./laneProps";
import * as lodLaneItemsModule from "./lodLaneItems";
import * as pendingLabelModule from "./pendingOverlayLabel";
import { TrackLane } from "./TrackLane";

vi.mock("../waveform/statusStore", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../waveform/statusStore")>()),
  useWaveformStatus: () => null,
  useLaneWaveformStatus: () => "ready",
}));

const CLIP_COUNT = 120;
const CLIP_SEC = 10;
const ZOOM_PX_PER_SEC = 50; // 500px per clip, 60,000px total lane width

function makeLongLane() {
  const track = sampleTrack({ id: "host", label: "Host", speaker: "Host" });
  const clips = Array.from({ length: CLIP_COUNT }, (_, i) =>
    clipRow({
      id: `c${i}`,
      track_id: "host",
      source_start: i * CLIP_SEC,
      source_end: (i + 1) * CLIP_SEC,
      timeline_start: i * CLIP_SEC,
      timeline_end: (i + 1) * CLIP_SEC,
      source_duration_sec: CLIP_COUNT * CLIP_SEC,
      join_left_clip_id: i > 0 ? `c${i - 1}` : null,
      join_in_mode: "crossfade",
      join_crossfade_ms: 200,
    }),
  );
  return { track, clips };
}

function mountedClipIds(container: HTMLElement): string[] {
  return [...container.querySelectorAll<HTMLElement>("[data-clip-id]")].map(
    (el) => el.dataset.clipId!,
  );
}

describe("TrackLane horizontal viewport virtualization", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    useDawStore.setState({
      project: null,
      projectPath: "",
      timelineViewportWidth: 0,
      scrollLeft: 0,
      selection: null,
      rippleTrim: null,
      joinDraft: null,
      pendingRetimeInFlight: null,
    });
  });

  it("culls off-screen clips, joins, and seams while retaining endpoints, selected, focused, and visible neighbors", () => {
    const { track, clips } = makeLongLane();
    const width = CLIP_COUNT * CLIP_SEC * ZOOM_PX_PER_SEC;
    useDawStore.setState({
      projectPath: "/tmp/p.json",
      project: minimalProject({
        tracks: [track],
        clips: { tracks: { host: clips }, clip_count: clips.length },
        edit_boundaries: editBoundaries(clips),
      }),
      timelineViewportWidth: 1000,
      scrollLeft: 0,
    });

    const { container, rerender } = render(
      <TrackLane
        track={track}
        trackIndex={0}
        clips={clips}
        width={width}
        laneHeight={104}
        zoomPxPerSec={ZOOM_PX_PER_SEC}
        projectPath="/tmp/p.json"
        selection={{ kind: "clip", id: "c60", trackId: "host" }}
        showLevels={false}
        envelopes={[]}
        appliedRecords={[]}
        pendingEdits={[]}
        onSeek={vi.fn()}
        onSelectClip={vi.fn()}
        onSelectPending={vi.fn()}
        onSelectSeam={vi.fn()}
      />,
    );

    // Chunk 0 at view=1000, chunkPx=500, overscan=1000 -> window [0, 2500] px -> clips 0..5.
    // Plus selected c60 and last clip c119.
    const ids = mountedClipIds(container);
    expect(ids).toContain("c0");
    expect(ids).toContain("c4");
    expect(ids).toContain("c60");
    expect(ids).toContain("c119");
    expect(ids).not.toContain("c30");
    expect(ids).not.toContain("c90");
    expect(ids.length).toBeLessThan(20);

    // Joins and seams are also culled well below the 119 total boundaries.
    expect(container.querySelectorAll(".join-blend").length).toBeLessThan(20);
    expect(container.querySelectorAll(".seam-mark").length).toBeLessThan(20);

    // Mounted clips keep exact neighbor props (c0's nextClip is c1, c1's neighbor trim still knows c0).
    expect(
      container.querySelector('[data-clip-id="c0"] .trim-handle.out'),
    ).toBeTruthy();

    // Focus an in-window clip (c3) and verify it stays mounted even when scrolling far away.
    const c3Hit = container.querySelector(
      '[data-clip-id="c3"] .clip-hit',
    ) as HTMLElement;
    fireEvent.focus(c3Hit);
    act(() => {
      useDawStore.setState({ scrollLeft: 20000 });
    });
    rerender(
      <TrackLane
        track={track}
        trackIndex={0}
        clips={clips}
        width={width}
        laneHeight={104}
        zoomPxPerSec={ZOOM_PX_PER_SEC}
        projectPath="/tmp/p.json"
        selection={{ kind: "clip", id: "c60", trackId: "host" }}
        showLevels={false}
        envelopes={[]}
        appliedRecords={[]}
        pendingEdits={[]}
        onSeek={vi.fn()}
        onSelectClip={vi.fn()}
        onSelectPending={vi.fn()}
        onSelectSeam={vi.fn()}
      />,
    );

    const afterFocusScroll = mountedClipIds(container);
    expect(afterFocusScroll).toContain("c0");
    expect(afterFocusScroll).toContain("c3");
    expect(afterFocusScroll).toContain("c40");
    expect(afterFocusScroll).toContain("c60");
    expect(afterFocusScroll).toContain("c119");
  });

  it("does not re-render TrackLaneView when scrolling within a chunk, and updates when crossing into a new chunk", () => {
    const { track, clips } = makeLongLane();
    const width = CLIP_COUNT * CLIP_SEC * ZOOM_PX_PER_SEC;
    useDawStore.setState({
      projectPath: "/tmp/p.json",
      project: minimalProject({
        tracks: [track],
        clips: { tracks: { host: clips }, clip_count: clips.length },
        edit_boundaries: editBoundaries(clips),
      }),
      timelineViewportWidth: 1000,
      scrollLeft: 0,
    });

    const lanePropsSpy = vi.spyOn(lanePropsModule, "laneProps");
    const { container } = render(
      <TrackLane
        track={track}
        trackIndex={0}
        clips={clips}
        width={width}
        laneHeight={104}
        zoomPxPerSec={ZOOM_PX_PER_SEC}
        projectPath="/tmp/p.json"
        selection={null}
        showLevels={false}
        envelopes={[]}
        appliedRecords={[]}
        pendingEdits={[]}
        onSeek={vi.fn()}
        onSelectClip={vi.fn()}
        onSelectPending={vi.fn()}
        onSelectSeam={vi.fn()}
      />,
    );

    lanePropsSpy.mockClear();

    // view=1000 -> chunkPx=500 -> scrolling inside [0, 499] stays in chunk 0.
    act(() => {
      useDawStore.setState({ scrollLeft: 120 });
    });
    act(() => {
      useDawStore.setState({ scrollLeft: 450 });
    });
    expect(lanePropsSpy).not.toHaveBeenCalled();

    // Crossing into a later chunk mounts newly visible clips and unmounts stale ones.
    act(() => {
      useDawStore.setState({ scrollLeft: 25000 });
    });
    expect(lanePropsSpy).toHaveBeenCalledTimes(1);
    const ids = mountedClipIds(container);
    expect(ids).toContain("c0");
    expect(ids).toContain("c50");
    expect(ids).toContain("c119");
    expect(ids).not.toContain("c4");
  });

  describe("suggestions", () => {
    /** One suggestion every 10 s, 500 px apart, 100 of them, on a lane with one long clip. */
    function renderSuggestions() {
      const track = sampleTrack({ id: "host", label: "Host", speaker: "Host" });
      const clip = clipRow({
        id: "only",
        track_id: "host",
        source_start: 0,
        source_end: 1200,
        timeline_start: 0,
        timeline_end: 1200,
      });
      const pendingEdits = Array.from({ length: 100 }, (_, i) =>
        pendingEditView({
          id: `p${i}`,
          track_id: "host",
          track_ids: ["host"],
          source_start: i * 10 + 5,
          source_end: i * 10 + 6,
          timeline_spans: [{ start: i * 10 + 5, end: i * 10 + 6 }],
        }),
      );
      useDawStore.setState({
        projectPath: "/tmp/p.json",
        project: minimalProject({
          tracks: [track],
          clips: { tracks: { host: [clip] }, clip_count: 1 },
          pending_edits: pendingEdits,
        }),
        timelineViewportWidth: 1000,
        scrollLeft: 0,
      });
      const clips = [clip];
      const onSelect = vi.fn();
      const lane = (selection: Selection) => (
        <TrackLane
          track={track}
          trackIndex={0}
          clips={clips}
          width={1200 * ZOOM_PX_PER_SEC}
          laneHeight={104}
          zoomPxPerSec={ZOOM_PX_PER_SEC}
          projectPath="/tmp/p.json"
          selection={selection}
          selectedClipIds={selectedClipIdsOf(selection)}
          showLevels={false}
          envelopes={[]}
          appliedRecords={[]}
          pendingEdits={pendingEdits}
          onSeek={onSelect}
          onSelectClip={onSelect}
          onSelectPending={onSelect}
          onSelectSeam={onSelect}
        />
      );
      const { container, rerender } = render(
        lane({ kind: "pending", id: "p60", trackId: "host" }),
      );
      const select = (selection: Selection) => rerender(lane(selection));
      const drawn = () =>
        [...container.querySelectorAll<HTMLElement>("[data-pending-id]")].map(
          (element) => element.dataset.pendingId,
        );
      const hit = (id: string) => {
        const found = container.querySelector<HTMLElement>(
          `[data-pending-id="${id}"] .pending-hit, [data-clip-id="${id}"] .clip-hit`,
        );
        expect(found, id).not.toBeNull();
        return found as HTMLElement;
      };
      return { drawn, hit, select };
    }
    const scrollTo = (scrollLeft: number) =>
      act(() => useDawStore.setState({ scrollLeft }));
    const jump = (direction: 1 | -1) =>
      act(() => {
        focusLaneJump(direction);
      });

    it("draws the ones near the view, the next one after it, the selected one and the last", () => {
      const { drawn } = renderSuggestions();
      // The window is [0, 2500] px.
      expect(drawn()).toEqual([
        "p0",
        "p1",
        "p2",
        "p3",
        "p4",
        "p5",
        "p60",
        "p99",
      ]);
    });

    it("draws none of them again when a clip or a word is selected", () => {
      const { drawn, select } = renderSuggestions();
      select(null);
      const before = drawn();
      const redrawn = vi.spyOn(pendingLabelModule, "pendingOverlayLabel");
      select({ kind: "clip", id: "only", trackId: "host" });
      select({
        kind: "transcriptRange",
        trackId: "host",
        startWordIndex: 1,
        endWordIndex: 9,
      });
      expect(drawn()).toEqual(before);
      expect(redrawn).not.toHaveBeenCalled();
      select({ kind: "pending", id: "p1", trackId: "host" });
      expect(redrawn).toHaveBeenCalled();
    });

    it("lets PageDown and PageUp land where they would with all of them drawn", () => {
      const { drawn, hit } = renderSuggestions();
      act(() => hit("p4").focus());
      jump(1);
      expect(document.activeElement).toBe(hit("p14"));
      scrollTo(40_000);
      expect(drawn()).toEqual(
        expect.arrayContaining(["p14", "p60", "p80", "p99"]),
      );
      expect(drawn()).not.toContain("p30");
      jump(-1);
      expect(document.activeElement).toBe(hit("p4"));

      act(() => hit("only").focus());
      jump(1);
      expect(document.activeElement).toBe(hit("p9"));
    });

    it("keeps focus on a scrolled-away one when the browser window loses focus", () => {
      const { hit } = renderSuggestions();
      act(() => hit("p2").focus());
      scrollTo(40_000);
      const focused = hit("p2");
      // The browser blurs the element but leaves it active.
      fireEvent.focusOut(focused, { relatedTarget: null });
      expect(document.activeElement).toBe(focused);
      expect(hit("p2")).toBe(focused);
    });

    it("keeps one drawn while its new length is being saved", () => {
      const { drawn } = renderSuggestions();
      expect(drawn()).not.toContain("p70");
      act(() => useDawStore.setState({ pendingRetimeInFlight: "p70" }));
      expect(drawn()).toContain("p70");
    });

    it("draws one that starts before the view and ends after it, and the nearest on each side of an empty view", () => {
      const at = (id: string, start: number, end: number) =>
        pendingEditView({ id, timeline_spans: [{ start, end }] });
      const drawn = (edits: ReturnType<typeof at>[]) =>
        drawnLaneEntries({
          entries: laneEntries([], [], pendingLaneEntries(edits, "mira-voice")),
          zoomPxPerSec: 1,
          window: { leftPx: 1000, rightPx: 2000 },
          retainEditIds: new Set(),
          focusedId: null,
        }).map((entry) => entry.id);
      const around = [
        at("first", 0, 1),
        at("far", 300, 301),
        at("near", 900, 901),
        at("next", 2100, 2101),
        at("later", 2500, 2501),
        at("last", 9000, 9001),
      ];
      expect(drawn(around)).toEqual(["first:0", "near:0", "next:0", "last:0"]);
      expect(drawn([...around, at("long", 500, 3000)])).toContain("long:0");
    });
  });

  it("coalesces dense narrow clips and culls occluded seams at fit-to-window while keeping retained items", () => {
    const track = sampleTrack({ id: "host", label: "Host", speaker: "Host" });
    const clips = Array.from({ length: CLIP_COUNT }, (_, i) =>
      clipRow({
        id: `c${i}`,
        track_id: "host",
        source_start: i * 12,
        source_end: (i + 1) * 12,
        timeline_start: i * 12,
        timeline_end: (i + 1) * 12,
        source_duration_sec: CLIP_COUNT * 12,
        join_left_clip_id: i > 0 ? `c${i - 1}` : null,
      }),
    );
    const zoomPxPerSec = 0.11;
    const width = CLIP_COUNT * 12 * zoomPxPerSec;

    useDawStore.setState({
      projectPath: "/tmp/p.json",
      project: minimalProject({
        tracks: [track],
        clips: { tracks: { host: clips }, clip_count: clips.length },
        edit_boundaries: editBoundaries(clips),
      }),
      timelineViewportWidth: 1000,
      scrollLeft: 0,
    });

    const onSeek = vi.fn();
    const { container } = render(
      <TrackLane
        track={track}
        trackIndex={0}
        clips={clips}
        width={width}
        laneHeight={104}
        zoomPxPerSec={zoomPxPerSec}
        projectPath="/tmp/p.json"
        selection={{ kind: "clip", id: "c60", trackId: "host" }}
        showLevels={false}
        envelopes={[]}
        appliedRecords={[]}
        pendingEdits={[]}
        onSeek={onSeek}
        onSelectClip={vi.fn()}
        onSelectPending={vi.fn()}
        onSelectSeam={vi.fn()}
      />,
    );

    // Only endpoints (c0, c119) and selected c60 mount as interactive <ClipBlock>s.
    expect(mountedClipIds(container)).toEqual(["c0", "c60", "c119"]);

    // Narrow non-retained clips render as two aria-hidden coalesced LOD bars.
    const lodRuns = container.querySelectorAll<HTMLElement>(
      ".clip-block.clip-lod-run",
    );
    expect(lodRuns).toHaveLength(2);
    expect(lodRuns[0]?.getAttribute("aria-hidden")).toBe("true");
    expect(lodRuns[0]?.style.backgroundColor).toBe(
      "var(--color-clip-dialogue-0)",
    );

    // Seams are 1.32px apart (< 12px); only the two seams adjacent to retained c60 stay mounted.
    const seams = container.querySelectorAll<HTMLElement>(".seam-mark");
    expect(
      [...seams].map((el) => el.getAttribute("data-lane-seam-id")),
    ).toEqual(["eb:c59:c60", "eb:c60:c61"]);
  });

  it("bounds mounted .applied-tick DOM nodes to viewWindow + overscan for 1,500 clips and 1,000 applied edits", () => {
    const count = 1500;
    const recordCount = 1000;
    const clipSec = 6;
    const zoom = 20;
    const track = sampleTrack({ id: "host", label: "Host", speaker: "Host" });
    const clips = Array.from({ length: count }, (_, i) =>
      clipRow({
        id: `c${i}`,
        track_id: "host",
        source_start: i * clipSec,
        source_end: (i + 1) * clipSec,
        timeline_start: i * clipSec,
        timeline_end: (i + 1) * clipSec,
        source_duration_sec: count * clipSec,
      }),
    );
    const appliedRecords = Array.from({ length: recordCount }, (_, i) =>
      appliedEditRecord({
        id: `m-${i}`,
        operation: "approve_edits",
        track_ids: ["host"],
        timeline_start: i * clipSec + 1,
        timeline_end: i * clipSec + 2,
        source_start: i * clipSec + 1,
        source_end: i * clipSec + 2,
        params: { mute: true },
      }),
    );
    const width = count * clipSec * zoom;

    useDawStore.setState({
      projectPath: "/tmp/p.json",
      project: minimalProject({
        tracks: [track],
        clips: { tracks: { host: clips }, clip_count: clips.length },
      }),
      timelineViewportWidth: 1000,
      scrollLeft: 0,
    });

    const { container } = render(
      <TrackLane
        track={track}
        trackIndex={0}
        clips={clips}
        width={width}
        laneHeight={104}
        zoomPxPerSec={zoom}
        projectPath="/tmp/p.json"
        selection={null}
        showLevels={false}
        envelopes={[]}
        appliedRecords={appliedRecords}
        pendingEdits={[]}
        onSeek={vi.fn()}
        onSelectClip={vi.fn()}
        onSelectPending={vi.fn()}
        onSelectSeam={vi.fn()}
      />,
    );

    const mountedAtOrigin =
      container.querySelectorAll<HTMLElement>(".applied-tick");
    // Viewport 0..1000px + chunk 500px + overscan 1000px = 2500px -> ~20s / 6s => <= 60 ticks (vs 2,000 total).
    expect(mountedAtOrigin.length).toBeGreaterThan(0);
    expect(mountedAtOrigin.length).toBeLessThan(80);
    for (const tick of mountedAtOrigin) {
      expect(Number.parseFloat(tick.style.left)).toBeLessThanOrEqual(2500);
    }

    act(() => {
      useDawStore.setState({ scrollLeft: 60000 });
    });
    const mountedAfterPan =
      container.querySelectorAll<HTMLElement>(".applied-tick");
    expect(mountedAfterPan.length).toBeGreaterThan(0);
    expect(mountedAfterPan.length).toBeLessThan(80);
    for (const tick of mountedAfterPan) {
      const leftPx = Number.parseFloat(tick.style.left);
      expect(leftPx).toBeGreaterThanOrEqual(59000);
      expect(leftPx).toBeLessThanOrEqual(62500);
    }
  });

  it("keeps joinPairs, lodClipPlan, visibleJoinPairs, and laneEntries cached across clip-drag preview coordinate updates", () => {
    const { track, clips } = makeLongLane();
    const width = CLIP_COUNT * CLIP_SEC * ZOOM_PX_PER_SEC;
    useDawStore.setState({
      projectPath: "/tmp/p.json",
      project: minimalProject({
        tracks: [track],
        clips: { tracks: { host: clips }, clip_count: clips.length },
        edit_boundaries: editBoundaries(clips),
      }),
      timelineViewportWidth: 1000,
      scrollLeft: 0,
    });

    const joinPairsSpy = vi.spyOn(joinPairsModule, "joinPairs");
    const lodPlanSpy = vi.spyOn(lodLaneItemsModule, "lodClipPlan");
    const visibleJoinsSpy = vi.spyOn(lodLaneItemsModule, "visibleJoinPairs");
    const laneEntriesSpy = vi.spyOn(laneEntriesModule, "laneEntries");
    const drawnEntriesSpy = vi.spyOn(laneEntriesModule, "drawnLaneEntries");

    const envelopes = [] as const;
    const appliedRecords = [] as const;
    const pendingEdits = [] as const;
    const onSeek = vi.fn();
    const onSelectClip = vi.fn();
    const onSelectPending = vi.fn();
    const onSelectSeam = vi.fn();

    const renderLane = (previewStartById: Record<string, number>) => (
      <TrackLane
        track={track}
        trackIndex={0}
        clips={clips}
        width={width}
        laneHeight={104}
        zoomPxPerSec={ZOOM_PX_PER_SEC}
        projectPath="/tmp/p.json"
        selection={null}
        showLevels={false}
        envelopes={envelopes}
        appliedRecords={appliedRecords}
        pendingEdits={pendingEdits}
        previewStartById={previewStartById}
        onSeek={onSeek}
        onSelectClip={onSelectClip}
        onSelectPending={onSelectPending}
        onSelectSeam={onSelectSeam}
      />
    );

    const { container, rerender } = render(renderLane({ c1: 10 }));
    joinPairsSpy.mockClear();
    lodPlanSpy.mockClear();
    visibleJoinsSpy.mockClear();
    laneEntriesSpy.mockClear();
    drawnEntriesSpy.mockClear();

    for (const startSec of [10.25, 10.5, 10.75]) {
      rerender(renderLane({ c1: startSec }));
      const movedClip = container.querySelector<HTMLElement>(
        '[data-clip-id="c1"]',
      );
      expect(movedClip?.style.left).toBe(`${startSec * ZOOM_PX_PER_SEC}px`);
    }

    expect(joinPairsSpy).not.toHaveBeenCalled();
    expect(lodPlanSpy).not.toHaveBeenCalled();
    expect(visibleJoinsSpy).not.toHaveBeenCalled();
    expect(laneEntriesSpy).not.toHaveBeenCalled();
    expect(drawnEntriesSpy).not.toHaveBeenCalled();

    // Changing which clip ID is moving must invalidate and recompute.
    rerender(renderLane({ c2: 20.5 }));
    expect(joinPairsSpy).toHaveBeenCalledTimes(1);
    expect(lodPlanSpy).toHaveBeenCalledTimes(1);
    expect(visibleJoinsSpy).toHaveBeenCalledTimes(1);
    expect(laneEntriesSpy).toHaveBeenCalledTimes(1);
    expect(drawnEntriesSpy).toHaveBeenCalledTimes(1);
  });
});
