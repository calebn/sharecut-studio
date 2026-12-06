import { act, fireEvent, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import {
  clipRow,
  editBoundaries,
  minimalProject,
  sampleTrack,
} from "../test/fixtures";
import * as lanePropsModule from "./laneProps";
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
});
