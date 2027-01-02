import { act, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import {
  clipRow,
  minimalProject,
  pendingEditView,
  sampleTrack,
} from "../test/fixtures";
import type { Selection } from "../types/project";
import * as pendingLabelModule from "./pendingOverlayLabel";
import { TrackLane } from "./TrackLane";

vi.mock("../waveform/statusStore", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../waveform/statusStore")>()),
  useWaveformStatus: () => null,
  useLaneWaveformStatus: () => "ready",
}));

describe("TrackLane pending LOD & memoization", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    useDawStore.setState({
      projectPath: "",
      project: null,
      timelineViewportWidth: 0,
      scrollLeft: 0,
      pointerKind: "fine",
      frozenReview: false,
    });
  });

  it("coalesces dense fit-to-window pending suggestions into LOD bars while keeping endpoints, selected, and wide overlays interactive", () => {
    const count = 120;
    const zoomFit = 0.11;
    const totalSec = count * 12;
    const track = sampleTrack({ id: "host", label: "Host", speaker: "Host" });
    const clip = clipRow({
      id: "only",
      track_id: "host",
      source_start: 0,
      source_end: totalSec,
      timeline_start: 0,
      timeline_end: totalSec,
      source_duration_sec: totalSec,
    });
    const pendingEdits = Array.from({ length: count }, (_, i) =>
      pendingEditView({
        id: `p${i}`,
        track_id: "host",
        track_ids: ["host"],
        source_start: i * 12 + 1,
        source_end: i * 12 + (i === 50 ? 51 : 4),
        timeline_spans: [
          { start: i * 12 + 1, end: i * 12 + (i === 50 ? 51 : 4) },
        ],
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

    const onSeek = vi.fn();
    const onSelectClip = vi.fn();
    const onSelectPending = vi.fn();
    const onSelectSeam = vi.fn();
    const renderAt = (zoom: number) => (
      <TrackLane
        track={track}
        trackIndex={0}
        clips={[clip]}
        width={totalSec * zoom}
        laneHeight={104}
        zoomPxPerSec={zoom}
        projectPath="/tmp/p.json"
        selection={{ kind: "pending", id: "p80", trackId: "host" }}
        showLevels={false}
        envelopes={[]}
        appliedRecords={[]}
        pendingEdits={pendingEdits}
        onSeek={onSeek}
        onSelectClip={onSelectClip}
        onSelectPending={onSelectPending}
        onSelectSeam={onSelectSeam}
      />
    );

    const { container, rerender } = render(renderAt(zoomFit));
    const mountedPending = [
      ...container.querySelectorAll<HTMLElement>("[data-pending-id]"),
    ].map((el) => el.dataset.pendingId);
    // Endpoints (p0, p119), wide (p50), and selected (p80) mount interactively.
    expect(mountedPending).toEqual(["p0", "p50", "p80", "p119"]);

    const pendingRuns = container.querySelectorAll<HTMLElement>(
      ".pending-overlay.pending-lod-run",
    );
    expect(pendingRuns).toHaveLength(3);
    expect(pendingRuns[0]?.getAttribute("aria-hidden")).toBe("true");
    expect(pendingRuns[0]?.classList.contains("remove")).toBe(true);

    rerender(renderAt(50));
    expect(
      container.querySelectorAll(".pending-overlay.pending-lod-run"),
    ).toHaveLength(0);
    const zoomedIds = [
      ...container.querySelectorAll<HTMLElement>("[data-pending-id]"),
    ].map((el) => el.dataset.pendingId);
    expect(zoomedIds.length).toBeGreaterThan(3);
    expect(zoomedIds).toContain("p1");
  });

  it("keeps unchanged PendingEditOverlay components memoized across selection updates and single pending edit removal", () => {
    const zoomFit = 0.11;
    const totalSec = 10_800;
    const track = sampleTrack({ id: "host", label: "Host", speaker: "Host" });
    const clip = clipRow({
      id: "only",
      track_id: "host",
      source_start: 0,
      source_end: totalSec,
      timeline_start: 0,
      timeline_end: totalSec,
      source_duration_sec: totalSec,
    });
    const pendingEdits = Array.from({ length: 150 }, (_, i) =>
      pendingEditView({
        id: `p${i}`,
        track_id: "host",
        track_ids: ["host"],
        source_start: i * 70 + 1,
        source_end: i * 70 + (i % 25 === 0 ? 45 : 3),
        timeline_spans: [
          { start: i * 70 + 1, end: i * 70 + (i % 25 === 0 ? 45 : 3) },
        ],
      }),
    );

    useDawStore.setState({
      projectPath: "/tmp/p.json",
      project: minimalProject({
        tracks: [track],
        clips: { tracks: { host: [clip] }, clip_count: 1 },
        pending_edits: pendingEdits,
      }),
      timelineViewportWidth: 1200,
      scrollLeft: 0,
    });

    const onSeek = vi.fn();
    const onSelectClip = vi.fn();
    const onSelectPending = vi.fn();
    const onSelectSeam = vi.fn();
    const propsFor = (
      edits: typeof pendingEdits,
      selection: Selection = null,
    ) => (
      <TrackLane
        track={track}
        trackIndex={0}
        clips={[clip]}
        width={totalSec * zoomFit}
        laneHeight={104}
        zoomPxPerSec={zoomFit}
        projectPath="/tmp/p.json"
        selection={selection}
        showLevels={false}
        envelopes={[]}
        appliedRecords={[]}
        pendingEdits={edits}
        onSeek={onSeek}
        onSelectClip={onSelectClip}
        onSelectPending={onSelectPending}
        onSelectSeam={onSelectSeam}
      />
    );

    const { rerender } = render(propsFor(pendingEdits));
    const redrawn = vi.spyOn(pendingLabelModule, "pendingOverlayLabel");

    rerender(
      propsFor(pendingEdits, { kind: "clip", id: "only", trackId: "host" }),
    );
    expect(redrawn).not.toHaveBeenCalled();

    rerender(
      propsFor(pendingEdits, { kind: "pending", id: "p50", trackId: "host" }),
    );
    expect(redrawn).toHaveBeenCalledTimes(1);
    redrawn.mockClear();

    const nextEdits = pendingEdits.filter((e) => e.id !== "p10");
    rerender(propsFor(nextEdits, null));
    expect(redrawn).toHaveBeenCalledTimes(1);
  });

  it("propagates PendingLaneEnv updates and bounds mounted nodes at 3h scale (900 clips, 250 pending)", () => {
    const zoomFit = 0.11;
    const clipSec = 12;
    const clips = Array.from({ length: 900 }, (_, i) =>
      clipRow({
        id: `c${i}`,
        track_id: "host",
        source_start: i * clipSec,
        source_end: (i + 1) * clipSec,
        timeline_start: i * clipSec,
        timeline_end: (i + 1) * clipSec,
        source_duration_sec: 900 * clipSec,
      }),
    );
    const pendingEdits = Array.from({ length: 250 }, (_, i) =>
      pendingEditView({
        id: `p${i}`,
        track_id: "host",
        track_ids: ["host"],
        source_start: i * 42 + 1,
        source_end: i * 42 + 3,
        source_start_timeline: i * 42 + 1,
        source_end_timeline: i * 42 + 3,
        timeline_spans: [{ start: i * 42 + 1, end: i * 42 + 3 }],
      }),
    );
    const track = sampleTrack({ id: "host", label: "Host", speaker: "Host" });

    useDawStore.setState({
      projectPath: "/tmp/p.json",
      project: minimalProject({
        tracks: [track],
        clips: { tracks: { host: clips }, clip_count: 900 },
        pending_edits: pendingEdits,
      }),
      timelineViewportWidth: 1200,
      scrollLeft: 0,
      pointerKind: "fine",
      frozenReview: false,
    });

    const { container } = render(
      <TrackLane
        track={track}
        trackIndex={0}
        clips={clips}
        width={900 * clipSec * zoomFit}
        laneHeight={104}
        zoomPxPerSec={zoomFit}
        projectPath="/tmp/p.json"
        selection={{ kind: "pending", id: "p0", trackId: "host" }}
        showLevels={false}
        envelopes={[]}
        appliedRecords={[]}
        pendingEdits={pendingEdits}
        onSeek={vi.fn()}
        onSelectClip={vi.fn()}
        onSelectPending={vi.fn()}
        onSelectSeam={vi.fn()}
      />,
    );

    expect(
      container.querySelectorAll("[data-pending-id]").length,
    ).toBeLessThanOrEqual(4);
    expect(
      container.querySelectorAll(".pending-handle").length,
    ).toBeGreaterThan(0);

    // Updating pointerKind & frozenReview propagates via PendingLaneEnv context even when TrackLane props stay identical.
    act(() => {
      useDawStore.setState({ pointerKind: "coarse" });
    });
    expect(
      container
        .querySelector('[data-pending-id="p0"]')
        ?.getAttribute("data-coarse-pointer"),
    ).toBe("true");
    act(() => {
      useDawStore.setState({ frozenReview: true });
    });
    expect(container.querySelectorAll(".pending-handle")).toHaveLength(0);
  });

  it("keeps zoomed-in split and zero-width chapter suggestions clickable even when total lane pending edits exceed VIRTUALIZE_MIN_CLIPS", () => {
    const count = 100;
    const totalSec = count * 12;
    const track = sampleTrack({ id: "host", label: "Host", speaker: "Host" });
    const clip = clipRow({
      id: "only",
      track_id: "host",
      source_start: 0,
      source_end: totalSec,
      timeline_start: 0,
      timeline_end: totalSec,
      source_duration_sec: totalSec,
    });
    const pendingEdits = Array.from({ length: count }, (_, i) => {
      if (i === 50) {
        return pendingEditView({
          id: "split50",
          type: "split",
          track_id: "host",
          track_ids: ["host"],
          source_start: 600,
          source_end: 600,
          timeline_spans: [{ start: 600, end: 600 }],
        });
      }
      if (i === 51) {
        return pendingEditView({
          id: "chap51",
          type: "add_chapter",
          track_id: "host",
          track_ids: ["host"],
          source_start: 612,
          source_end: 612,
          timeline_spans: [{ start: 612, end: 612 }],
        });
      }
      return pendingEditView({
        id: `p${i}`,
        track_id: "host",
        track_ids: ["host"],
        source_start: i * 12 + 1,
        source_end: i * 12 + 3,
        timeline_spans: [{ start: i * 12 + 1, end: i * 12 + 3 }],
      });
    });

    const zoom = 200;
    useDawStore.setState({
      projectPath: "/tmp/p.json",
      project: minimalProject({
        tracks: [track],
        clips: { tracks: { host: [clip] }, clip_count: 1 },
        pending_edits: pendingEdits,
      }),
      timelineViewportWidth: 1200,
      scrollLeft: 598 * zoom,
    });

    const { container } = render(
      <TrackLane
        track={track}
        trackIndex={0}
        clips={[clip]}
        width={totalSec * zoom}
        laneHeight={104}
        zoomPxPerSec={zoom}
        projectPath="/tmp/p.json"
        selection={null}
        showLevels={false}
        envelopes={[]}
        appliedRecords={[]}
        pendingEdits={pendingEdits}
        onSeek={vi.fn()}
        onSelectClip={vi.fn()}
        onSelectPending={vi.fn()}
        onSelectSeam={vi.fn()}
      />,
    );

    expect(
      container.querySelectorAll(".pending-overlay.pending-lod-run"),
    ).toHaveLength(0);
    expect(
      container.querySelector('[data-pending-id="split50"] button.pending-hit'),
    ).not.toBeNull();
    expect(
      container.querySelector('[data-pending-id="chap51"] button.pending-hit'),
    ).not.toBeNull();
  });
});
