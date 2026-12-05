import { act, fireEvent, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { trimClipEdge } from "../api";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { useDawKeymapListener } from "../keymap/listener";
import { useDawStore } from "../state/dawStore";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import type { ClipRow } from "../types/project";
import * as lanePropsModule from "./laneProps";
import { TrackLane } from "./TrackLane";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  trimClipEdge: vi.fn(async () => undefined),
  loadWaveformSnap: vi.fn(async () => ({ ticks: [] })),
}));
vi.mock("../api/boundary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/boundary")>()),
  loadBoundaryContext: vi.fn(async () => ({ token: "t" })),
}));
vi.mock("./WaveformLayer", () => ({ WaveformLayer: () => null }));

function Keys() {
  useDawKeymapListener();
  return null;
}

const track = sampleTrack({ id: "host", duration_sec: 20 });
const first = clipRow({
  id: "c1",
  track_id: "host",
  source_start: 0,
  source_end: 5,
  timeline_start: 0,
  timeline_end: 5,
  source_duration_sec: 20,
});
const later = clipRow({
  id: "c2",
  track_id: "host",
  source_start: 6,
  source_end: 9,
  timeline_start: 6,
  timeline_end: 9,
  source_duration_sec: 20,
});

const guest = sampleTrack({ id: "guest", duration_sec: 20 });
const guestLong = clipRow({
  id: "g1",
  track_id: "guest",
  source_start: 0,
  source_end: 8,
  timeline_start: 0,
  timeline_end: 8,
});
const music = sampleTrack({ id: "music", role: "music", duration_sec: 20 });
const bed = clipRow({
  id: "m1",
  track_id: "music",
  source_start: 0,
  source_end: 9,
  timeline_start: 0,
  timeline_end: 9,
});

function renderLane(hostClips: ClipRow[] = [first, later]) {
  clearRegisteredCommands();
  registerDawCommands();
  const lanes = { host: hostClips, guest: [guestLong], music: [bed] };
  const tracks = [track, guest, music];
  useDawStore
    .getState()
    .hydrate(
      "/tmp/ripple.project.json",
      minimalProject({ tracks, clips: { tracks: lanes, clip_count: 4 } }),
    );
  return render(
    <>
      <Keys />
      {tracks.map((t, i) => (
        <TrackLane
          key={t.id}
          track={t}
          trackIndex={i}
          clips={lanes[t.id as keyof typeof lanes]}
          width={2000}
          laneHeight={104}
          zoomPxPerSec={100}
          projectPath="/tmp/ripple.project.json"
          selection={{ kind: "clip", id: "c1", trackId: "host" }}
          showLevels={false}
          envelopes={[]}
          appliedRecords={[]}
          pendingEdits={[]}
          onSelectPending={vi.fn()}
          onSelectSeam={vi.fn()}
          onSeek={vi.fn()}
          onSelectClip={vi.fn()}
        />
      ))}
    </>,
  );
}

const laneOf = (container: HTMLElement, trackId: string) =>
  container.querySelector(
    `.lane-row[data-track-id="${trackId}"] .lane-inner`,
  ) as HTMLElement;

describe("ripple trims on the lane (#1135)", () => {
  beforeEach(() => vi.mocked(trimClipEdge).mockClear());
  afterEach(() => {
    vi.restoreAllMocks();
    act(() =>
      useDawStore.setState({
        rippleTrim: null,
        scrollLeft: 0,
        timelineViewportWidth: 780,
      }),
    );
  });

  it("labels a ripple trim and draws how far the later clips will move, then lets them settle", async () => {
    const { container } = renderLane();
    const handle = container.querySelector(
      '[data-clip-id="c1"] button.trim-handle.out',
    ) as HTMLElement;
    handle.focus();
    fireEvent.keyDown(handle, { key: "ArrowLeft", shiftKey: true });

    expect(
      container.querySelector('[data-clip-id="c1"] .trim-readout'),
    ).toHaveTextContent("Ripplelater −0.1 s");
    const host = laneOf(container, "host");
    const arrows = host.querySelectorAll(":scope > .ripple-arrow");
    expect(arrows).toHaveLength(1);
    // From c2's start (600 px) back 10 px to where it will start.
    expect(arrows[0]).toHaveStyle({ left: "590px", width: "10px" });
    expect(host.querySelector(":scope > .clip-trimmed-span")).toBeNull();

    // The guest's dialogue track loses the same 0.1 s at 4.9-5 s, and the
    // rest of its clip moves back by as much.
    const guestLane = laneOf(container, "guest");
    expect(guestLane.querySelector(":scope > .clip-trimmed-span")).toHaveStyle({
      left: "490px",
      width: "10px",
    });
    const guestArrows = guestLane.querySelectorAll(":scope > .ripple-arrow");
    expect(guestArrows).toHaveLength(1);
    expect(guestArrows[0]).toHaveStyle({ left: "490px", width: "10px" });

    // Music is not a dialogue track: nothing on it moves.
    const musicLane = laneOf(container, "music");
    expect(
      musicLane.querySelectorAll(
        ":scope > .ripple-arrow, :scope > .clip-trimmed-span",
      ),
    ).toHaveLength(0);

    fireEvent.keyUp(handle, { key: "ArrowLeft" });
    await waitFor(() => expect(trimClipEdge).toHaveBeenCalledOnce());
    expect(host).toHaveClass("is-settling");
    expect(guestLane).toHaveClass("is-settling");
    expect(musicLane).not.toHaveClass("is-settling");
    expect(container.querySelectorAll(".ripple-arrow")).toHaveLength(0);
  });

  it("stops a drag at a hard limit with the bump and a note", () => {
    const { container } = renderLane();
    const handle = container.querySelector(
      '[data-clip-id="c1"] button.trim-handle.out',
    ) as HTMLElement;
    HTMLElement.prototype.setPointerCapture = vi.fn();
    fireEvent.pointerDown(handle, { pointerId: 3, clientX: 500, button: 0 });
    // The next clip's source start (6 s) caps this clip's end.
    fireEvent.pointerMove(handle, { pointerId: 3, clientX: 900 });

    expect(handle).toHaveAttribute("data-bump");
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Trim end is at its limit",
    );
    fireEvent.pointerMove(handle, { pointerId: 3, clientX: 540 });
    expect(handle).not.toHaveAttribute("data-bump");
  });

  it("lets a drag run past the next clip when that clip is another recording", () => {
    const take1 = clipRow({
      id: "c1",
      track_id: "host",
      source_id: "host_t1",
      recording_key: "rec_host_t1",
      source_duration_sec: 600,
      source_start: 0,
      source_end: 5,
      timeline_start: 0,
      timeline_end: 5,
    });
    const take2 = clipRow({
      id: "c2",
      track_id: "host",
      source_id: "host_t2",
      recording_key: "rec_host_t2",
      source_duration_sec: 60,
      source_start: 6,
      source_end: 9,
      timeline_start: 6,
      timeline_end: 9,
    });
    const { container } = renderLane([take1, take2]);
    const handle = container.querySelector(
      '[data-clip-id="c1"] button.trim-handle.out',
    ) as HTMLElement;
    HTMLElement.prototype.setPointerCapture = vi.fn();
    fireEvent.pointerDown(handle, { pointerId: 3, clientX: 500, button: 0 });
    // 4 s further: past take 2's source start (6 s) in take 1's own media.
    fireEvent.pointerMove(handle, { pointerId: 3, clientX: 900 });

    expect(handle).not.toHaveAttribute("data-bump");
    expect(
      container.querySelector('[data-clip-id="c1"] .trim-readout'),
    ).toHaveTextContent("Ripplelater +4.0 s");
  });

  it("culls off-screen RippleArrows when timelineViewportWidth > 0 and keeps direct-child selectors", () => {
    const clips: ClipRow[] = [
      clipRow({
        id: "c1",
        track_id: "host",
        source_start: 0,
        source_end: 2,
        timeline_start: 0,
        timeline_end: 2,
        source_duration_sec: 40,
      }),
      clipRow({
        id: "c-before",
        track_id: "host",
        source_start: 0,
        source_end: 1,
        timeline_start: 4,
        timeline_end: 5,
      }),
      clipRow({
        id: "c-overscan-left",
        track_id: "host",
        source_start: 0,
        source_end: 1,
        timeline_start: 8.5,
        timeline_end: 9.5,
      }),
      clipRow({
        id: "c-inside",
        track_id: "host",
        source_start: 0,
        source_end: 1,
        timeline_start: 12,
        timeline_end: 13,
      }),
      clipRow({
        id: "c-overscan-right",
        track_id: "host",
        source_start: 0,
        source_end: 1,
        timeline_start: 17.5,
        timeline_end: 18.5,
      }),
      clipRow({
        id: "c-after",
        track_id: "host",
        source_start: 0,
        source_end: 1,
        timeline_start: 25,
        timeline_end: 26,
      }),
    ];

    useDawStore.setState({
      scrollLeft: 1000,
      timelineViewportWidth: 500,
      rippleTrim: {
        clipId: "c1",
        trackId: "host",
        edge: "out",
        startSec: 0,
        endSec: 2,
        deltaSec: -1,
      },
    });

    const { container } = renderLane(clips);
    const host = laneOf(container, "host");
    // Visible px range with 200px overscan is [800, 1700].
    // c-before: [300, 400] (culled)
    // c-overscan-left: [750, 850] (max 850 >= 800 -> kept)
    // c-inside: [1100, 1200] (kept)
    // c-overscan-right: [1650, 1750] (min 1650 <= 1700 -> kept)
    // c-after: [2400, 2500] (culled)
    const arrows = host.querySelectorAll(":scope > .ripple-arrow");
    expect(arrows).toHaveLength(3);
    expect(arrows[0]).toHaveStyle({ left: "750px", width: "100px" });
    expect(arrows[1]).toHaveStyle({ left: "1100px", width: "100px" });
    expect(arrows[2]).toHaveStyle({ left: "1650px", width: "100px" });
  });

  it("renders all RippleArrows when timelineViewportWidth is 0", () => {
    const clips: ClipRow[] = [
      clipRow({
        id: "c1",
        track_id: "host",
        source_start: 0,
        source_end: 2,
        timeline_start: 0,
        timeline_end: 2,
        source_duration_sec: 40,
      }),
      clipRow({
        id: "c-early",
        track_id: "host",
        source_start: 0,
        source_end: 1,
        timeline_start: 4,
        timeline_end: 5,
      }),
      clipRow({
        id: "c-far",
        track_id: "host",
        source_start: 0,
        source_end: 1,
        timeline_start: 80,
        timeline_end: 81,
      }),
    ];

    useDawStore.setState({
      scrollLeft: 1000,
      timelineViewportWidth: 0,
      rippleTrim: {
        clipId: "c1",
        trackId: "host",
        edge: "out",
        startSec: 0,
        endSec: 2,
        deltaSec: -1,
      },
    });

    const { container } = renderLane(clips);
    const host = laneOf(container, "host");
    expect(host.querySelectorAll(":scope > .ripple-arrow")).toHaveLength(2);
  });

  it("does not re-render TrackLaneView when rippleTrim delta updates mid-drag", () => {
    const lanePropsSpy = vi.spyOn(lanePropsModule, "laneProps");
    const { container } = renderLane();
    act(() =>
      useDawStore.getState().setRippleTrim({
        clipId: "c1",
        trackId: "host",
        edge: "out",
        startSec: 0,
        endSec: 5,
        deltaSec: -0.2,
      }),
    );

    const host = laneOf(container, "host");
    expect(host.querySelector(":scope > .ripple-arrow")).toHaveStyle({
      left: "580px",
      width: "20px",
    });

    lanePropsSpy.mockClear();

    act(() =>
      useDawStore.getState().setRippleTrim({
        clipId: "c1",
        trackId: "host",
        edge: "out",
        startSec: 0,
        endSec: 5,
        deltaSec: -0.5,
      }),
    );
    act(() =>
      useDawStore.getState().setRippleTrim({
        clipId: "c1",
        trackId: "host",
        edge: "out",
        startSec: 0,
        endSec: 5,
        deltaSec: -1.0,
      }),
    );

    expect(lanePropsSpy).not.toHaveBeenCalled();
    expect(host.querySelector(":scope > .ripple-arrow")).toHaveStyle({
      left: "500px",
      width: "100px",
    });
  });

  it("does not add .is-settling when setRippleTrim(null, false) or Escape cancels a trim", () => {
    const { container } = renderLane();
    const host = laneOf(container, "host");
    const guestLane = laneOf(container, "guest");

    act(() =>
      useDawStore.getState().setRippleTrim({
        clipId: "c1",
        trackId: "host",
        edge: "out",
        startSec: 0,
        endSec: 5,
        deltaSec: -0.2,
      }),
    );
    expect(host.querySelectorAll(":scope > .ripple-arrow")).toHaveLength(1);
    act(() => useDawStore.getState().setRippleTrim(null, false));
    expect(host).not.toHaveClass("is-settling");
    expect(guestLane).not.toHaveClass("is-settling");

    const handle = container.querySelector(
      '[data-clip-id="c1"] button.trim-handle.out',
    ) as HTMLElement;
    HTMLElement.prototype.setPointerCapture = vi.fn();
    fireEvent.pointerDown(handle, { pointerId: 9, clientX: 500, button: 0 });
    fireEvent.pointerMove(handle, { pointerId: 9, clientX: 460 });
    expect(host.querySelectorAll(":scope > .ripple-arrow")).toHaveLength(1);

    fireEvent.keyDown(handle, { key: "Escape" });
    expect(trimClipEdge).not.toHaveBeenCalled();
    expect(host).not.toHaveClass("is-settling");
    expect(guestLane).not.toHaveClass("is-settling");
  });
});
