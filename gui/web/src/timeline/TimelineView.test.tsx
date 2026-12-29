import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { Profiler, type ReactNode, useLayoutEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import {
  type ClipBleedInspection,
  loadClipBleedInspection,
} from "../api/clipBleed";
import { openCreateMenu } from "../commands/createMenuHost";
import { clearRegisteredCommands } from "../commands/execute";
import { registerNavigationCommands } from "../commands/navigation";
import { resetDocumentAuthority } from "../document/authorityState";
import { projectFromDocumentSnapshot } from "../document/projectPatch";
import { bleedAttenuationRegionKey } from "../edit/bleedAttenuation";
import { clipBleedSession } from "../edit/clipBleedSession";
import {
  beginClipPlacement,
  cancelClipPlacement,
  getClipPlacement,
  updateClipPlacement,
} from "../edit/clipPlacement";
import { LONG_PRESS_MS } from "../hooks/gestureConstants";
import { useRecordHostStore } from "../record/hostStore";
import { estimateTimelineViewportWidth, useDawStore } from "../state/dawStore";
import { playheadScrollRegistry } from "../state/playheadScrollRegistry";
import { selectedClipIdsOf } from "../state/selection";
import { DawProvider } from "../state/store";
import { timelineViewportRegistry } from "../state/timelineViewportRegistry";
import { expectNoA11yViolations } from "../test/a11y";
import { first } from "../test/at";
import {
  minimalProject,
  recordSnapshot,
  sampleComment,
  sessionRoster,
} from "../test/fixtures";
import { place } from "../test/hitDom";
import { stubRaf } from "../test/raf";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import { readyEntry } from "../test/waveform";
import {
  type ClipRow,
  HISTORY_ROOT_ID,
  type ProjectView,
  parseHistoryEntryId,
} from "../types/project";
import { ApiError } from "../utils/apiError";
import {
  COMPACT_LANE_HEIGHT,
  FIT_GUTTER,
  LANE_HEIGHT,
  MARKER_ROW_HEIGHT,
  RULER_HEIGHT,
} from "../utils/layout";
import { domToLogicalScrollLeft } from "../utils/timelineViewport";
import type { HitRoutingOptions } from "./hitRouting";
import { TimelineView } from "./TimelineView";
import * as stories from "./TimelineView.stories";
import { useTimelineMetrics } from "./timelineMetrics";

vi.mock("../api/clipBleed", () => ({
  loadClipBleedInspection: vi.fn(),
}));

const overlayRouter = vi.hoisted(() => ({
  options: null as HitRoutingOptions | null,
}));
vi.mock("./hitRouting", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./hitRouting")>();
  return {
    ...actual,
    attachHitRouting: (...args: Parameters<typeof actual.attachHitRouting>) => {
      overlayRouter.options = args[1] ?? null;
      return actual.attachHitRouting(...args);
    },
  };
});

const execute = vi.hoisted(() => vi.fn());
vi.mock("../commands/execute", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../commands/execute")>()),
  execute,
}));
// Render counters: the real lane and clip, memoized as in production, with a
// count of how often each actually renders.
const renders = vi.hoisted(() => ({
  lanes: [] as string[],
  clips: [] as string[],
  laneProps: {} as Record<
    string,
    {
      pendingEdits: readonly { id: string }[];
      appliedRecords: readonly { id: string }[];
    }
  >,
}));
vi.mock("./TrackLane", async (importOriginal) => {
  const mod = await importOriginal<typeof import("./TrackLane")>();
  const { memo, useLayoutEffect } = await import("react");
  return {
    ...mod,
    TrackLane: memo((p: Parameters<typeof mod.TrackLaneView>[0]) => {
      renders.lanes.push(p.track.id);
      useLayoutEffect(() => {
        renders.laneProps[p.track.id] = p;
      });
      return <mod.TrackLaneView {...p} />;
    }),
  };
});
vi.mock("./ClipBlock", async (importOriginal) => {
  const mod = await importOriginal<typeof import("./ClipBlock")>();
  const { memo } = await import("react");
  return {
    ...mod,
    ClipBlock: memo((p: Parameters<typeof mod.ClipBlockLive>[0]) => {
      renders.clips.push(p.clip.id);
      return <mod.ClipBlockLive {...p} />;
    }),
  };
});
// Clips here exercise geometry and gestures, not waveform fetching.
// Lanes render the real WaveformLayer; status never polls in tests.
const waveStatus = vi.hoisted(() => ({ entry: null as unknown }));
vi.mock("../waveform/statusStore", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../waveform/statusStore")>()),
  useWaveformStatus: () => waveStatus.entry,
  useLaneWaveformStatus: () => "idle",
}));

describe("TimelineView follow auto-fit", () => {
  beforeEach(() => {
    Object.defineProperty(HTMLElement.prototype, "clientWidth", {
      configurable: true,
      get() {
        return 800;
      },
    });
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
  });

  it("exposes the labeled loading timeline as a group", async () => {
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={null}>
        <TimelineView />
      </DawProvider>,
    );

    const timeline = screen.getByRole("group", { name: "Loading timeline" });
    expect(timeline).toHaveAttribute("aria-busy", "true");
    await expectNoA11yViolations(container);
  });

  afterEach(() => {
    Reflect.deleteProperty(HTMLElement.prototype, "clientWidth");
  });

  it("shows the aggregate preview in an empty timeline without inventing tracks", () => {
    const raf = stubRaf();
    const project = minimalProject({ timeline_duration_sec: 0 });
    useDawStore.getState().hydrate("/tmp/p.json", project);
    useRecordHostStore
      .getState()
      .setSnapshot(
        recordSnapshot({ timeline_start_sec: 0, recording_ms: 1000 }),
      );
    const view = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={project}>
        <TimelineView />
      </DawProvider>,
    );
    expect(
      screen.getByRole("img", { name: /provisional recording/ }),
    ).toBeInTheDocument();
    act(() => raf.fire(performance.now() + 1000));
    expect(useDawStore.getState().project).toBe(project);
    expect(view.container.querySelectorAll(".lane-row")).toHaveLength(0);
    act(() => useRecordHostStore.getState().setSnapshot(null));
    expect(
      screen.queryByRole("img", { name: /provisional recording/ }),
    ).toBeNull();
    view.unmount();
    vi.unstubAllGlobals();
  });

  it("does not auto-fit or unfollow when a desktop timeline mounts while following", () => {
    const fitToWindow = vi.fn();
    const stopFollow = vi.fn();
    useDawStore.setState({
      followingClientId: "leader",
      userZoomed: false,
      fitToWindow,
      stopFollow,
    });
    render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <TimelineView />
      </DawProvider>,
    );
    expect(fitToWindow).not.toHaveBeenCalled();
    expect(stopFollow).not.toHaveBeenCalled();
    expect(useDawStore.getState().followingClientId).toBe("leader");
  });

  it("sets ruler and marker-row px vars from the layout constants", () => {
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <TimelineView />
      </DawProvider>,
    );
    const area = container.querySelector(".timeline-area") as HTMLElement;
    expect(area.style.getPropertyValue("--ruler-height")).toBe(
      `${RULER_HEIGHT}px`,
    );
    expect(area.style.getPropertyValue("--marker-row-height")).toBe(
      `${MARKER_ROW_HEIGHT}px`,
    );
    // Empty project: one quiet marker row.
    expect(area.style.getPropertyValue("--marker-lane-height")).toBe(
      `${MARKER_ROW_HEIGHT}px`,
    );
  });

  it("scales --marker-row-height and --marker-lane-height with the root font size (#3074)", () => {
    const previous = document.documentElement.style.fontSize;
    document.documentElement.style.fontSize = "32px";
    try {
      const { container } = render(
        <DawProvider
          projectPath="/tmp/p.json"
          initialProject={minimalProject()}
        >
          <TimelineView />
        </DawProvider>,
      );
      const area = container.querySelector(".timeline-area") as HTMLElement;
      expect(area.style.getPropertyValue("--marker-row-height")).toBe("48px");
      expect(area.style.getPropertyValue("--marker-lane-height")).toBe("48px");
    } finally {
      document.documentElement.style.fontSize = previous;
    }
  });

  it("flags compact lane density when lanes sit at the 72px floor", () => {
    // jsdom measures a 0px stage, so a fit-mode lane stays at LANE_HEIGHT
    // (72px), below COMPACT_LANE_HEIGHT: headers switch to one row plus the
    // gain strip.
    useDawStore.setState({ laneHeightMode: "fit" });
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <TimelineView />
      </DawProvider>,
    );
    const area = container.querySelector(".timeline-area") as HTMLElement;
    expect(area.style.getPropertyValue("--lane-height")).toBe(
      `${LANE_HEIGHT}px`,
    );
    expect(LANE_HEIGHT).toBeLessThan(COMPACT_LANE_HEIGHT);
    expect(area.dataset.laneDensity).toBe("compact");
    useDawStore.setState({ laneHeightMode: "fixed", laneHeightPx: 104 });
  });

  it("keeps coarse-pointer lanes at the touch-editing minimum in fit mode", () => {
    useDawStore.setState({ laneHeightMode: "fit", pointerKind: "coarse" });
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <TimelineView />
      </DawProvider>,
    );
    const area = container.querySelector(".timeline-area") as HTMLElement;
    expect(area.style.getPropertyValue("--lane-height")).toBe(
      `${COMPACT_LANE_HEIGHT}px`,
    );
    expect(area.dataset.laneDensity).toBeUndefined();
    expect(area.dataset.pointerKind).toBe("coarse");
    useDawStore.setState({
      laneHeightMode: "fixed",
      laneHeightPx: COMPACT_LANE_HEIGHT,
      pointerKind: "fine",
    });
  });

  it("keeps a stored fixed lane height with no compact density", () => {
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <TimelineView />
      </DawProvider>,
    );
    const area = container.querySelector(".timeline-area") as HTMLElement;
    expect(area.style.getPropertyValue("--lane-height")).toBe(
      `${COMPACT_LANE_HEIGHT}px`,
    );
    expect(area.dataset.laneDensity).toBeUndefined();
  });

  it("does not unfollow when store scroll is written to the DOM", () => {
    const stopFollow = vi.fn();
    useDawStore.setState({
      followingClientId: "leader",
      stopFollow,
      scrollLeft: 0,
    });
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <TimelineView />
      </DawProvider>,
    );
    const scroller = container.querySelector(".timeline-scroll");
    expect(scroller).toBeTruthy();
    let left = 0;
    Object.defineProperty(scroller, "scrollLeft", {
      configurable: true,
      get: () => left,
      set(v: number) {
        left = v;
        scroller?.dispatchEvent(new Event("scroll"));
      },
    });
    act(() => {
      useDawStore.getState().setScrollLeft(160);
    });
    expect(stopFollow).not.toHaveBeenCalled();
    expect(useDawStore.getState().followingClientId).toBe("leader");
  });
});

describe("TimelineView pinch zoom", () => {
  const spread = (half: number) => ({
    touches: [
      { clientX: 200 - half, clientY: 40 },
      { clientX: 200 + half, clientY: 40 },
    ],
  });
  function scrollerIn(container: HTMLElement) {
    const scroller = container.querySelector(".timeline-scroll");
    if (!scroller) throw new Error("timeline scroller missing");
    return scroller;
  }

  it("keeps zooming when the project updates during a pinch", () => {
    useDawStore.getState().hydrate("/tmp/pinch.sharecut", minimalProject());
    const scroller = scrollerIn(render(<TimelineView />).container);
    const before = useDawStore.getState().zoomPxPerSec;
    fireEvent.touchStart(scroller, spread(40));
    act(() => useDawStore.getState().setProject(minimalProject()));
    fireEvent.touchMove(scroller, spread(80));
    expect(useDawStore.getState().zoomPxPerSec).toBeCloseTo(before * 2);
  });

  it("zooms on a pinch once a loading timeline has its project", () => {
    useDawStore.getState().hydrate("/tmp/pinch.sharecut", minimalProject());
    useDawStore.setState({ project: null });
    const view = render(<TimelineView />);
    act(() => useDawStore.getState().setProject(minimalProject()));
    const scroller = scrollerIn(view.container);
    const before = useDawStore.getState().zoomPxPerSec;
    fireEvent.touchStart(scroller, spread(40));
    fireEvent.touchMove(scroller, spread(80));
    expect(useDawStore.getState().zoomPxPerSec).toBeCloseTo(before * 2);
  });
});

describe("TimelineView scroll to playhead", () => {
  const { fitToWindow, stopFollow } = useDawStore.getState();
  let raf: ReturnType<typeof stubRaf>;

  beforeEach(() => {
    stubResizeObserver();
    raf = stubRaf();
    stubElementSize(400, 600);
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
    useDawStore.setState({
      userZoomed: true,
      zoomPxPerSec: 10,
      playheadSec: 0,
      scrollLeft: 0,
      followingClientId: null,
      fitToWindow,
      stopFollow,
    });
  });

  afterEach(() => {
    raf.fire(0);
    vi.unstubAllGlobals();
    Reflect.deleteProperty(HTMLElement.prototype, "clientWidth");
    Reflect.deleteProperty(HTMLElement.prototype, "clientHeight");
  });

  function mount(fixedPlayhead: boolean) {
    const view = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <TimelineView fixedPlayhead={fixedPlayhead} />
      </DawProvider>,
    );
    const scroller = view.container.querySelector(
      ".timeline-scroll",
    ) as HTMLElement;
    let left = 0;
    Object.defineProperty(scroller, "scrollLeft", {
      configurable: true,
      get: () => left,
      set(v: number) {
        left = v;
      },
    });
    return scroller;
  }

  it("centres the playhead in the viewport", () => {
    const scroller = mount(false);
    useDawStore.setState({ playheadSec: 30 });
    let scrolled = false;
    act(() => {
      scrolled = playheadScrollRegistry.scrollAllToPlayhead();
    });
    expect(scrolled).toBe(true);
    expect(scroller.scrollLeft).toBe(100);
    expect(useDawStore.getState().scrollLeft).toBe(100);
  });

  it("reports no scroll when the playhead is already where the scroll would land", () => {
    const scroller = mount(false);
    useDawStore.setState({ playheadSec: 5, scrollLeft: 0 });
    let scrolled = true;
    act(() => {
      scrolled = playheadScrollRegistry.scrollAllToPlayhead();
    });
    expect(scrolled).toBe(false);
    expect(scroller.scrollLeft).toBe(0);
  });

  it.each([
    [100.3, false],
    [100.5, true],
  ])(
    "a browser clamp at %s from 99.9 counts as a scroll: %s",
    (max, expected) => {
      const scroller = mount(false);
      let left = 99.9;
      Object.defineProperty(scroller, "scrollLeft", {
        configurable: true,
        get: () => left,
        set(v: number) {
          left = Math.min(v, max);
        },
      });
      useDawStore.setState({ playheadSec: 30.2, scrollLeft: 99.9 });
      let scrolled = !expected;
      act(() => {
        scrolled = playheadScrollRegistry.scrollAllToPlayhead();
      });
      expect(scrolled).toBe(expected);
    },
  );

  it("clamps to the end of the canvas", () => {
    const scroller = mount(false);
    useDawStore.setState({ playheadSec: 58 });
    act(() => {
      playheadScrollRegistry.scrollAllToPlayhead();
    });
    expect(scroller.scrollLeft).toBe(200);
    expect(useDawStore.getState().scrollLeft).toBe(200);
  });

  it("clamps to the start of the canvas", () => {
    const scroller = mount(false);
    useDawStore.setState({ playheadSec: 5, scrollLeft: 150 });
    scroller.scrollLeft = 150;
    act(() => {
      playheadScrollRegistry.scrollAllToPlayhead();
    });
    expect(scroller.scrollLeft).toBe(0);
    expect(useDawStore.getState().scrollLeft).toBe(0);
  });

  describe("follow while playing", () => {
    const setFollow = (on: boolean) =>
      useDawStore.setState({ timelineFollowPlayhead: on });

    beforeEach(() => {
      execute.mockReset();
      useDawStore.setState({ isPlaying: false });
      setFollow(true);
    });

    afterEach(() => {
      useDawStore.setState({ isPlaying: false });
    });

    const pill = () =>
      screen.queryByRole("button", { name: "Back to playhead in timeline" });

    it("pages the desktop timeline when playback reaches the right margin", () => {
      const scroller = mount(false);
      useDawStore.setState({ isPlaying: true });
      act(() => useDawStore.getState().setPlayheadSec(30, "playback"));
      expect(scroller.scrollLeft).toBe(0);
      act(() => useDawStore.getState().setPlayheadSec(38, "playback"));
      expect(scroller.scrollLeft).toBe(200);
      expect(useDawStore.getState().scrollLeft).toBe(200);
    });

    it("leaves the phone's fixed playhead on its own recenter alone", () => {
      const scroller = mount(true);
      useDawStore.setState({ isPlaying: true });
      act(() => useDawStore.getState().setPlayheadSec(45, "playback"));
      expect(scroller.scrollLeft).toBe(450);
    });

    it("announces Back to playhead once while the timeline stays parked", () => {
      useDawStore.setState({ playheadSec: 5 });
      mount(false);
      const { statusAnnouncementSeq, feedbackToast } = useDawStore.getState();

      act(() => setFollow(false));
      expect(pill()).toBeNull();
      expect(useDawStore.getState().statusAnnouncementSeq).toBe(
        statusAnnouncementSeq,
      );

      act(() => useDawStore.getState().setPlayheadSec(80, "playback"));
      expect(pill()).not.toBeNull();
      expect(useDawStore.getState()).toMatchObject({
        statusAnnouncement: "Back to playhead in timeline",
        statusAnnouncementSeq: statusAnnouncementSeq + 1,
        feedbackToast,
      });

      act(() => useDawStore.getState().setPlayheadSec(85, "playback"));
      expect(pill()).not.toBeNull();
      expect(useDawStore.getState().statusAnnouncementSeq).toBe(
        statusAnnouncementSeq + 1,
      );
    });

    it("shows Back to playhead while follow is off and the playhead is off-screen", () => {
      useDawStore.setState({ playheadSec: 80 });
      mount(false);
      act(() => setFollow(false));
      expect(pill()).not.toBeNull();
      act(() => setFollow(true));
      expect(pill()).toBeNull();
      act(() => setFollow(false));
      expect(pill()).not.toBeNull();
      act(() => useDawStore.setState({ playheadSec: 5 }));
      expect(pill()).toBeNull();
    });

    it("never shows the pill with a fixed playhead, even when the view is far from the playhead", () => {
      useDawStore.setState({ playheadSec: 80 });
      setFollow(false);
      mount(true);
      const { statusAnnouncementSeq } = useDawStore.getState();
      act(() => useDawStore.setState({ scrollLeft: 0, playheadSec: 80 }));
      expect(pill()).toBeNull();
      expect(useDawStore.getState().statusAnnouncementSeq).toBe(
        statusAnnouncementSeq,
      );
    });

    it("hides the pill while following another person", () => {
      useDawStore.setState({ playheadSec: 80 });
      mount(false);
      act(() => setFollow(false));
      expect(pill()).not.toBeNull();
      act(() => useDawStore.setState({ followingClientId: "leader" }));
      expect(pill()).toBeNull();
      const { statusAnnouncementSeq } = useDawStore.getState();
      act(() => useDawStore.getState().setPlayheadSec(85, "playback"));
      expect(pill()).toBeNull();
      expect(useDawStore.getState().statusAnnouncementSeq).toBe(
        statusAnnouncementSeq,
      );
    });

    it("keeps the Presence Follow status when the same scroll reveals Back to playhead", () => {
      useDawStore.setState({ playheadSec: 5 });
      mount(false);
      act(() => {
        useDawStore
          .getState()
          .setSessionClients([{ client_id: "leader", role: "viewer" }], 1);
        useDawStore.getState().startFollow("leader");
      });
      const { statusAnnouncementSeq } = useDawStore.getState();

      act(() => {
        useDawStore.getState().stopFollow("local");
        setFollow(false);
        useDawStore.getState().setScrollLeft(100);
      });
      expect(pill()).not.toBeNull();
      expect(useDawStore.getState()).toMatchObject({
        statusAnnouncement: "Stopped following",
        statusAnnouncementSeq: statusAnnouncementSeq + 1,
      });

      act(() => useDawStore.getState().setScrollLeft(0));
      expect(pill()).toBeNull();
      act(() => useDawStore.getState().setScrollLeft(100));
      expect(pill()).not.toBeNull();
      expect(useDawStore.getState()).toMatchObject({
        statusAnnouncement: "Back to playhead in timeline",
        statusAnnouncementSeq: statusAnnouncementSeq + 2,
      });
    });

    it("moves focus to the timeline when the pill is activated, so a keyboard user is not dropped", () => {
      useDawStore.setState({ playheadSec: 80 });
      const scroller = mount(false);
      act(() => setFollow(false));
      const button = pill() as HTMLElement;
      button.focus();
      fireEvent.click(button);
      expect(document.activeElement).toBe(scroller);
    });

    it("runs view.followPlayhead from the pill", () => {
      useDawStore.setState({ playheadSec: 80 });
      mount(false);
      act(() => setFollow(false));
      fireEvent.click(pill() as HTMLElement);
      expect(execute.mock.calls.map((call) => call[0])).toContain(
        "view.followPlayhead",
      );
    });
  });

  it("declines with a fixed playhead, which is always centred", () => {
    const scroller = mount(true);
    const before = scroller.scrollLeft;
    let scrolled = true;
    act(() => {
      scrolled = playheadScrollRegistry.scrollAllToPlayhead();
    });
    expect(scrolled).toBe(false);
    expect(scroller.scrollLeft).toBe(before);
  });
});

describe("TimelineView fixed playhead (#385)", () => {
  // Earlier tests stub store actions; these need the real ones.
  const { fitToWindow, stopFollow } = useDawStore.getState();
  let raf: ReturnType<typeof stubRaf>;

  // 400px scroller, no header column: lead = 200px, 10px/s, 60 s session.
  beforeEach(async () => {
    // Earlier tests queue programmatic-scroll frames on the real clock; let
    // them run (in order) so followSync's module-level counter starts at 0.
    await new Promise((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(resolve)),
    );
    const actual = await vi.importActual<typeof import("../commands/execute")>(
      "../commands/execute",
    );
    execute.mockImplementation(actual.execute);
    registerNavigationCommands();
    stubResizeObserver();
    raf = stubRaf();
    stubElementSize(400, 600);
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
    useDawStore.setState({
      userZoomed: true,
      zoomPxPerSec: 10,
      playheadSec: 0,
      followingClientId: null,
      fitToWindow,
      stopFollow,
    });
  });

  afterEach(() => {
    // Run the frames still queued, or followSync's module-level programmatic
    // counter stays raised for the next test.
    raf.fire(0);
    clearRegisteredCommands();
    execute.mockReset();
    vi.unstubAllGlobals();
    Reflect.deleteProperty(HTMLElement.prototype, "clientWidth");
    Reflect.deleteProperty(HTMLElement.prototype, "clientHeight");
    Reflect.deleteProperty(HTMLElement.prototype, "scrollWidth");
    Reflect.deleteProperty(HTMLElement.prototype, "scrollLeft");
  });

  /** Mount with a scroller whose scrollLeft is plain storage (jsdom's isn't). */
  function mountFixed(headerSlot?: ReactNode) {
    const view = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <TimelineView fixedPlayhead headerSlot={headerSlot} />
      </DawProvider>,
    );
    const scroller = view.container.querySelector(
      ".timeline-scroll",
    ) as HTMLElement;
    let left = 0;
    Object.defineProperty(scroller, "scrollLeft", {
      configurable: true,
      get: () => left,
      set(v: number) {
        left = v;
      },
    });
    const userScrollTo = (dom: number) => {
      left = dom;
      act(() => {
        scroller.dispatchEvent(new Event("scroll"));
      });
    };
    // Next frame: the programmatic-scroll flags clear.
    const settle = () => act(() => raf.fire(0));
    return { ...view, scroller, userScrollTo, settle };
  }

  it("pads the time column and loads with the playhead at time 0 beside the headers (#1707)", () => {
    const { container } = mountFixed();
    const area = container.querySelector(".timeline-area") as HTMLElement;
    const needle = container.querySelector(".playhead--fixed") as HTMLElement;
    expect(area.style.getPropertyValue("--timeline-lead")).toBe("200px");
    expect(area.style.getPropertyValue("--timeline-lead-end")).toBe("400px");
    expect(needle.style.getPropertyValue("--timeline-fixed-line")).toBe("0px");
    // Logical scroll 0 is past the start pad: time 0 sits at the left edge.
    expect(useDawStore.getState().scrollLeft).toBe(0);
    expect(timelineViewportRegistry.getLeadPx()).toBe(200);
  });

  it("moves the playhead to the center and holds it there as playback passes the middle", () => {
    const { container, scroller } = mountFixed();
    const needle = container.querySelector(".playhead--fixed") as HTMLElement;
    act(() => useDawStore.getState().setPlayheadSec(10, "playback"));
    expect(needle.style.getPropertyValue("--timeline-fixed-line")).toBe(
      "100px",
    );
    expect(useDawStore.getState().scrollLeft).toBe(0);
    act(() => useDawStore.getState().setPlayheadSec(30, "playback"));
    expect(needle.style.getPropertyValue("--timeline-fixed-line")).toBe(
      "200px",
    );
    expect(useDawStore.getState().scrollLeft).toBe(100);
    expect(scroller.scrollLeft).toBe(300);
  });

  it("does not pull a scrub back when the playhead sits on the left edge up to float noise (#1707)", () => {
    const { userScrollTo, settle } = mountFixed();
    settle();
    userScrollTo(250); // logical 50
    expect(useDawStore.getState().scrollLeft).toBe(50);
    // 1e-9 px left of the edge: noise, not a playhead that left the view.
    act(() =>
      useDawStore.getState().setPlayheadSec((50 - 1e-9) / 10, "playback"),
    );
    expect(useDawStore.getState().scrollLeft).toBe(50);
  });

  it("does not snap a scrub to center when the playhead sits right of it (#1707)", () => {
    // A session that fits (5 px/s, 300 px) with the playhead 240 px in, right
    // of the 200 px center; a command zoom keeps it there.
    useDawStore.setState({ zoomPxPerSec: 5, playheadSec: 48, scrollLeft: 0 });
    const { userScrollTo, settle } = mountFixed();
    settle();
    act(() => useDawStore.getState().applyAnchoredZoom(10));
    expect(useDawStore.getState().scrollLeft).toBe(240);
    settle();
    userScrollTo(450); // logical 250, 10 px on
    expect(useDawStore.getState().scrollLeft).toBe(250);
    expect(useDawStore.getState().playheadSec).toBeCloseTo(49, 9);
  });

  it("follows a playhead that moved while the timeline was away", () => {
    useDawStore.setState({ playheadSec: 30, scrollLeft: 0 });
    mountFixed();
    expect(useDawStore.getState().scrollLeft).toBe(100);
  });

  it("treats a write's late echo as programmatic, a person's scroll as not", () => {
    const { scroller, userScrollTo, settle } = mountFixed();
    act(() => {
      useDawStore.getState().setPlayheadSec(30);
    });
    // Recentered: 30 s × 10 px/s − 200 px center = 100 logical, 300 DOM.
    expect(scroller.scrollLeft).toBe(300);
    expect(useDawStore.getState().scrollLeft).toBe(100);
    act(() => {
      useDawStore.setState({ followingClientId: "leader" });
    });

    // The write's scroll event can land after the programmatic flags clear:
    // it must neither unfollow nor seek.
    settle();
    userScrollTo(300);
    expect(useDawStore.getState().followingClientId).toBe("leader");

    userScrollTo(400); // a person: 100 px further, 10 s later
    expect(useDawStore.getState().followingClientId).toBeNull();
    expect(useDawStore.getState().playheadSec).toBeCloseTo(40, 9);

    // The playhead moves with the content, sub-pixel scrolls included, so a
    // slow drag never drifts from the finger.
    userScrollTo(400.5);
    expect(useDawStore.getState().playheadSec).toBeCloseTo(40.05, 9);
  });

  it("ends the scroll range at the session end below fit zoom (#388)", () => {
    // 5 px/s is below fit (400 px / 60 s): the canvas is the session, so the
    // largest DOM scroll (lead + 300 + end lead − 400) puts the end at the
    // left edge with no write back.
    useDawStore.setState({ zoomPxPerSec: 5 });
    const { container, scroller, userScrollTo, settle } = mountFixed();
    const time = container.querySelector(".timeline-time") as HTMLElement;
    expect(time.style.width).toBe("300px");
    settle();
    userScrollTo(500);
    expect(useDawStore.getState().playheadSec).toBe(60);
    expect(scroller.scrollLeft).toBe(500);
  });

  it("recenters explicit seeks after panning to a live take beyond saved media", () => {
    useRecordHostStore
      .getState()
      .setSnapshot(
        recordSnapshot({ timeline_start_sec: 0, recording_ms: 10_000 }),
      );
    const { scroller, userScrollTo } = mountFixed();
    userScrollTo(1_000);
    expect(useDawStore.getState().playheadSec).toBe(0);
    expect(scroller.scrollLeft).toBe(1_000);

    act(() => useDawStore.getState().setPlayheadSec(0));
    expect(scroller.scrollLeft).toBe(200);

    userScrollTo(1_000);
    act(() => useDawStore.getState().setPlayheadSec(15));
    expect(scroller.scrollLeft).toBe(200);
    expect(useDawStore.getState().playheadSec).toBe(15);
    act(() => useRecordHostStore.getState().setSnapshot(null));
  });

  it("keeps a paused visual pan through a cold render until playback changes time", () => {
    useRecordHostStore
      .getState()
      .setSnapshot(recordSnapshot({ state: "paused", recording_ms: 100_000 }));
    const view = mountFixed();
    view.settle();
    view.userScrollTo(1_000);
    expect(useDawStore.getState().playheadSec).toBe(0);
    expect(useDawStore.getState().scrollLeft).toBe(800);
    view.rerender(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <TimelineView fixedPlayhead headerSlot={<div />} />
      </DawProvider>,
    );
    expect(view.scroller.scrollLeft).toBe(1_000);
    expect(useDawStore.getState().scrollLeft).toBe(800);
    act(() => useDawStore.getState().setPlayheadSec(15, "playback"));
    expect(view.scroller.scrollLeft).toBe(200);
    expect(useDawStore.getState().scrollLeft).toBe(0);
    act(() => useRecordHostStore.getState().setSnapshot(null));
  });

  it("restores the stored pan when an ordinary timeline mounts with room to scroll", () => {
    stubElementSize(800, 600);
    Object.defineProperty(HTMLElement.prototype, "scrollWidth", {
      configurable: true,
      get: () => 2141,
    });
    useDawStore.setState({ scrollLeft: 550, playheadSec: 20 });
    useRecordHostStore.getState().setSnapshot(
      recordSnapshot({
        state: "paused",
        timeline_start_sec: 0,
        recording_ms: 200_000,
      }),
    );
    const revision = useDawStore.getState().playheadSeekRevision;
    const view = render(<TimelineView />);
    const scroller = view.container.querySelector(
      ".timeline-scroll",
    ) as HTMLElement;
    expect(scroller.scrollWidth - scroller.clientWidth).toBeGreaterThan(550);
    expect.soft(scroller.scrollLeft).toBe(550);
    expect(useDawStore.getState().scrollLeft).toBe(550);
    expect(useDawStore.getState().playheadSec).toBe(20);
    expect(useDawStore.getState().playheadSeekRevision).toBe(revision);
    act(() => useRecordHostStore.getState().setSnapshot(null));
  });

  it.each([550, 1200])(
    "restores a %s px phone request after a tablet remount and resize",
    (requested) => {
      let clientWidth = 400;
      let extent = 3000;
      const positions = new WeakMap<HTMLElement, number>();
      Object.defineProperties(HTMLElement.prototype, {
        clientWidth: { configurable: true, get: () => clientWidth },
        scrollWidth: { configurable: true, get: () => extent },
        scrollLeft: {
          configurable: true,
          get(this: HTMLElement) {
            return positions.get(this) ?? 0;
          },
          set(this: HTMLElement, value: number) {
            positions.set(
              this,
              Math.max(0, Math.min(value, extent - clientWidth)),
            );
          },
        },
      });
      useRecordHostStore
        .getState()
        .setSnapshot(
          recordSnapshot({ state: "paused", recording_ms: 200_000 }),
        );
      useDawStore.setState({ playheadSec: 20, scrollLeft: 100 });
      const revision = useDawStore.getState().playheadSeekRevision;
      const phone = render(<TimelineView fixedPlayhead />);
      const phoneScroller = phone.container.querySelector(
        ".timeline-scroll",
      ) as HTMLElement;
      act(() => raf.fire(0));
      phoneScroller.scrollLeft = requested + 200;
      fireEvent.scroll(phoneScroller);
      expect(useDawStore.getState().scrollLeft).toBe(requested);
      phone.unmount();
      clientWidth = 800;
      extent = requested === 550 ? 2141 : 1341;
      const tablet = render(<TimelineView />);
      const tabletScroller = tablet.container.querySelector(
        ".timeline-scroll",
      ) as HTMLElement;
      expect(tabletScroller).not.toBe(phoneScroller);
      expect(tabletScroller.scrollLeft).toBe(
        Math.min(requested, extent - clientWidth),
      );
      expect(useDawStore.getState().scrollLeft).toBe(tabletScroller.scrollLeft);
      clientWidth = 852;
      act(() => FakeResizeObserver.of(tabletScroller).fire());
      expect(tabletScroller.scrollLeft).toBe(
        Math.min(requested, extent - clientWidth),
      );
      expect(useDawStore.getState().scrollLeft).toBe(tabletScroller.scrollLeft);
      tablet.unmount();
      clientWidth = 400;
      extent = 3000;
      const returned = render(<TimelineView fixedPlayhead />);
      const returnedScroller = returned.container.querySelector(
        ".timeline-scroll",
      ) as HTMLElement;
      expect(returnedScroller.scrollLeft).toBe(requested + 200);
      expect(useDawStore.getState().scrollLeft).toBe(requested);
      expect(useDawStore.getState().playheadSec).toBe(20);
      expect(useDawStore.getState().playheadSeekRevision).toBe(revision);
      act(() => useRecordHostStore.getState().setSnapshot(null));
    },
  );

  it("syncs loading scroll and keeps a visible playhead when the project arrives", () => {
    useDawStore.setState({ project: null, scrollLeft: 120, playheadSec: 15 });
    const view = render(<TimelineView fixedPlayhead />);
    const scroller = view.container.querySelector(
      ".timeline-scroll",
    ) as HTMLElement;
    expect(
      screen.getByRole("group", { name: "Loading timeline" }),
    ).toBeInTheDocument();
    let left = 0;
    Object.defineProperty(scroller, "scrollLeft", {
      configurable: true,
      get: () => left,
      set: (value: number) => {
        left = value;
      },
    });
    act(() => useDawStore.setState({ scrollLeft: 125, playheadSec: 15 }));
    expect(scroller.scrollLeft).toBe(125);
    expect(timelineViewportRegistry.getLeadPx()).toBe(0);
    act(() => useDawStore.getState().setProject(minimalProject()));
    expect(
      screen.queryByRole("group", { name: "Loading timeline" }),
    ).toBeNull();
    const loadedScroller = view.container.querySelector(
      ".timeline-scroll",
    ) as HTMLElement;
    expect(loadedScroller).not.toBe(scroller);
    // 15 s sits 25 px into the view: visible, so the view stays put.
    expect(loadedScroller.scrollLeft).toBe(325);
    expect(useDawStore.getState().scrollLeft).toBe(125);
  });

  it("fits from time 0 and keeps the playhead's time", () => {
    const { scroller } = mountFixed();
    act(() => {
      useDawStore.getState().setPlayheadSec(15);
    });
    act(() => {
      useDawStore.getState().fitToWindow(400);
    });
    const s = useDawStore.getState();
    expect(s.userZoomed).toBe(false);
    expect(s.playheadSec).toBe(15);
    // The whole session fits: logical scroll 0, time 0 beside the headers.
    expect(domToLogicalScrollLeft(scroller.scrollLeft, 200)).toBe(0);
    expect(s.scrollLeft).toBe(0);
  });

  it("refits on a new width only, not a height or header entry (#388)", () => {
    const fit = vi.fn(fitToWindow);
    useDawStore.setState({ userZoomed: false, fitToWindow: fit });
    const { container } = mountFixed(<div className="track-headers" />);
    expect(fit).toHaveBeenCalledTimes(1);
    const ro = FakeResizeObserver.of(
      container.querySelector(".timeline-scroll") as Element,
    );
    const header = container.querySelector(".track-headers") as Element;
    expect(ro.targets).toContain(header);

    act(() => resize(ro, 400, 700)); // height only
    act(() => resize(ro, 400, 700, header)); // header entry, same width
    expect(fit).toHaveBeenCalledTimes(1);

    act(() => resize(ro, 500, 700));
    expect(fit).toHaveBeenCalledTimes(2);
    expect(fit).toHaveBeenLastCalledWith(500);
  });

  it("leaves no scroll before 0 or lead behind when unmounted", () => {
    const { unmount, userScrollTo } = mountFixed();
    userScrollTo(0); // a scrub back into the start pad
    expect(useDawStore.getState().scrollLeft).toBe(-200);
    unmount();
    expect(useDawStore.getState().scrollLeft).toBe(0);
    expect(timelineViewportRegistry.getLeadPx()).toBe(0);
  });
});

/** Resize the stubbed elements, then have `ro` report `target` (the scroller). */
function resize(
  ro: FakeResizeObserver,
  width: number,
  height: number,
  target = ro.targets[0],
): void {
  stubElementSize(width, height);
  ro.fire(target, { contentRect: { width, height } as DOMRectReadOnly });
}

/** Every element's clientWidth/clientHeight, as a resize would change them. */
const stubbedSize = { width: 0, height: 0 };

function stubElementSize(width: number, height: number): void {
  stubbedSize.width = width;
  stubbedSize.height = height;
  for (const [prop, key] of [
    ["clientWidth", "width"],
    ["clientHeight", "height"],
  ] as const) {
    Object.defineProperty(HTMLElement.prototype, prop, {
      configurable: true,
      get: () => stubbedSize[key],
    });
  }
}

const hostClip: ClipRow = {
  id: "c1",
  track_id: "host",
  source_start: 0,
  source_end: 2,
  timeline_start: 0,
  timeline_end: 2,
  fade_in_ms: 0,
  fade_out_ms: 0,
  join_in_mode: "fade",
  source_id: null,
  source_duration_sec: null,
  recording_key: null,
};

function twoTrackProject(overrides: Partial<ProjectView> = {}) {
  const track = (id: string) => ({
    id,
    label: id,
    role: "dialogue",
    speaker: null,
    gain_db: 0,
    muted: false,
    duration_sec: 60,
    fx_count: 0,
    stem_is_fresh: true,
  });
  return minimalProject({
    tracks: [track("host"), track("guest")],
    clips: { tracks: { host: [], guest: [] }, clip_count: 0 },
    ...overrides,
  });
}

describe("TimelineView lane fit", () => {
  // Stage chrome under the lanes: ruler + one quiet marker row + gutter.
  const chrome = RULER_HEIGHT + MARKER_ROW_HEIGHT + FIT_GUTTER;

  beforeEach(() => {
    stubResizeObserver();
    stubElementSize(800, chrome + 2 * 150);
    useDawStore.getState().hydrate("/tmp/p.json", twoTrackProject());
    useDawStore.setState({
      userZoomed: true,
      followingClientId: null,
      laneHeightMode: "fit",
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    Reflect.deleteProperty(HTMLElement.prototype, "clientWidth");
    Reflect.deleteProperty(HTMLElement.prototype, "clientHeight");
    useDawStore.setState({
      laneHeightMode: "fixed",
      laneHeightPx: 104,
      drawnLaneHeightPx: null,
    });
  });

  const laneHeightVar = (container: HTMLElement) =>
    (
      container.querySelector(".timeline-area") as HTMLElement
    ).style.getPropertyValue("--lane-height");

  it("routes chooser and detent changes to the overlays using their own measurement nodes", () => {
    overlayRouter.options = null;
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={twoTrackProject()}>
        <TimelineView />
      </DawProvider>,
    );
    const scroller = container.querySelector(".timeline-scroll");
    const lanes = container.querySelector(".lane-row")?.parentElement;
    const router = overlayRouter.options as HitRoutingOptions | null;
    if (!scroller || !lanes || !router)
      throw new Error("Expected timeline wiring");
    place(scroller, { left: 20, top: 30, right: 820, bottom: 530 });
    place(lanes, { left: 50, top: 100, right: 650, bottom: 300 });
    const readScroller = vi.spyOn(scroller, "getBoundingClientRect");

    act(() =>
      router.onChooser?.({
        origin: { x: 250, y: 120 },
        hits: [],
        fingerDown: false,
        over: null,
        armed: false,
      }),
    );
    expect(
      document.querySelector(".timeline-chooser-layer"),
    ).toBeInTheDocument();
    expect(readScroller).toHaveBeenCalled();

    act(() =>
      router.onDetent?.({
        x: 250,
        boundary: { sec: 10, label: "the playhead" },
      }),
    );
    const mark = document.querySelector(".detent-mark");
    expect(mark).toHaveStyle({ left: "250px", top: "100px", height: "200px" });
    act(() => {
      router.onChooser?.(null);
      router.onDetent?.(null);
    });
    expect(document.querySelector(".timeline-chooser-layer")).toBeNull();
    expect(mark).not.toBeInTheDocument();
  });

  it("publishes the current zoom action before layout effects run", () => {
    const originalZoom = useDawStore.getState().applyAnchoredZoom;
    const previousZoom = vi.fn();
    const currentZoom = vi.fn();
    let scroller: Element | null = null;

    function WheelAtLayout() {
      const zoom = useDawStore((state) => state.applyAnchoredZoom);
      useLayoutEffect(() => {
        if (zoom !== currentZoom) return;
        if (!scroller) throw new Error("Expected a mounted scroller");
        scroller.dispatchEvent(
          new WheelEvent("wheel", {
            bubbles: true,
            cancelable: true,
            ctrlKey: true,
            clientX: 240,
            clientY: 120,
            deltaY: -40,
          }),
        );
      }, [zoom]);
      return null;
    }

    useDawStore.setState({ applyAnchoredZoom: previousZoom });
    const view = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={twoTrackProject()}>
        <TimelineView />
        <WheelAtLayout />
      </DawProvider>,
    );
    try {
      scroller = view.container.querySelector(".timeline-scroll");
      act(() => useDawStore.setState({ applyAnchoredZoom: currentZoom }));
      expect(currentZoom).toHaveBeenCalledExactlyOnceWith(
        expect.any(Number),
        240,
      );
      expect(previousZoom).not.toHaveBeenCalled();
    } finally {
      view.unmount();
      useDawStore.setState({ applyAnchoredZoom: originalZoom });
    }
  });

  it("fits lanes to the measured stage with one scroller observer", () => {
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={twoTrackProject()}>
        <TimelineView />
      </DawProvider>,
    );
    expect(laneHeightVar(container)).toBe("150px");
    const scroller = container.querySelector(".timeline-scroll");
    const watching = FakeResizeObserver.all.filter((ro) =>
      ro.targets.includes(scroller as Element),
    );
    expect(watching).toHaveLength(1);
  });

  it("stops observing without a project, then one observer watches the new scroller and header", () => {
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={twoTrackProject()}>
        <TimelineView headerSlot={<div className="track-headers" />} />
      </DawProvider>,
    );
    const watchers = (el: Element | null) =>
      el ? FakeResizeObserver.all.filter((ro) => ro.targets.includes(el)) : [];
    const firstScroller = container.querySelector(".timeline-scroll");
    expect(watchers(firstScroller)).toHaveLength(1);

    act(() => useDawStore.setState({ project: null }));
    expect(
      screen.getByRole("group", { name: "Loading timeline" }),
    ).toBeInTheDocument();
    expect(watchers(firstScroller)).toHaveLength(0);
    expect(watchers(container.querySelector(".timeline-scroll"))).toHaveLength(
      0,
    );
    expect(watchers(container.querySelector(".track-headers"))).toHaveLength(0);

    act(() => useDawStore.getState().hydrate("/tmp/p.json", twoTrackProject()));
    const scroller = container.querySelector(".timeline-scroll") as Element;
    const header = container.querySelector(".track-headers") as Element;
    const watching2 = watchers(scroller);
    expect(watching2).toHaveLength(1);
    expect(first(watching2).targets).toEqual([scroller, header]);
    expect(watchers(header)).toEqual(watching2);
  });

  it("publishes the drawn lane height and clears it on unmount", () => {
    const { unmount } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={twoTrackProject()}>
        <TimelineView />
      </DawProvider>,
    );
    expect(useDawStore.getState().drawnLaneHeightPx).toBe(150);

    act(() =>
      useDawStore.setState({ laneHeightMode: "fixed", laneHeightPx: 104 }),
    );
    expect(useDawStore.getState().drawnLaneHeightPx).toBe(104);

    unmount();
    expect(useDawStore.getState().drawnLaneHeightPx).toBeNull();
  });

  it("drops the frame's header trim on unmount after mounting with no project", () => {
    const view = (child: ReactNode) => (
      <DawProvider projectPath="/tmp/p.json" initialProject={null}>
        <div className="stage-frame">{child}</div>
      </DawProvider>
    );
    const { container, rerender } = render(view(<TimelineView />));
    act(() => useDawStore.setState({ project: twoTrackProject() }));
    const frame = container.querySelector(".stage-frame") as HTMLElement;
    frame.setAttribute("data-lanes-trim", "4");

    rerender(view(null));
    expect(frame).not.toHaveAttribute("data-lanes-trim");
  });

  it("renders the stage edges after the scroller, over the lane floor (#387)", () => {
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={twoTrackProject()}>
        <TimelineView headerSlot={<div className="track-headers" />} />
      </DawProvider>,
    );
    // At the lane floor's z, tree order decides: edges before the scroller
    // would paint under the lane rows.
    const area = container.querySelector(".timeline-area") as HTMLElement;
    const children = [...area.children].map((el) => el.className);
    const scroller = children.indexOf("timeline-scroll");
    expect(children.slice(scroller + 1)).toEqual([
      "timeline-edge timeline-edge--start",
      "timeline-edge timeline-edge--end",
    ]);
    for (const edge of area.querySelectorAll(".timeline-edge")) {
      expect(edge.getAttribute("aria-hidden")).toBe("true");
    }
  });

  it("insets the stage edges by the header column and scrollbars (#387)", () => {
    let headerPx = 180;
    // Classic scrollbars: 15px beside the scrollport, 12px below it.
    const sides = {
      offsetWidth: { size: "width", scrollbar: 15, header: () => headerPx },
      offsetHeight: { size: "height", scrollbar: 12, header: () => 0 },
    } as const;
    const spies = (["offsetWidth", "offsetHeight"] as const).map((prop) =>
      vi.spyOn(HTMLElement.prototype, prop, "get").mockImplementation(function (
        this: HTMLElement,
      ) {
        const side = sides[prop];
        if (this.classList.contains("track-headers")) {
          return side.header();
        }
        return this.classList.contains("timeline-scroll")
          ? stubbedSize[side.size] + side.scrollbar
          : 0;
      }),
    );
    try {
      const { container } = render(
        <DawProvider
          projectPath="/tmp/p.json"
          initialProject={twoTrackProject()}
        >
          <TimelineView headerSlot={<div className="track-headers" />} />
        </DawProvider>,
      );
      const area = container.querySelector(".timeline-area") as HTMLElement;
      const edge = (name: string) => area.style.getPropertyValue(name);
      // In every mode, not only under the phone's fixed playhead.
      expect(edge("--timeline-header-offset")).toBe("180px");
      expect(edge("--timeline-scrollbar-inline")).toBe("15px");
      expect(edge("--timeline-scrollbar-block")).toBe("12px");

      // A header-only resize (a density switch) reaches the edge too.
      const header = container.querySelector(".track-headers") as Element;
      const ro = FakeResizeObserver.of(header);
      headerPx = 140;
      act(() => resize(ro, stubbedSize.width, stubbedSize.height, header));
      expect(edge("--timeline-header-offset")).toBe("140px");
    } finally {
      for (const spy of spies) {
        spy.mockRestore();
      }
    }
  });

  it("keeps the metrics context stable across playhead ticks", () => {
    const headerRenders = vi.fn();
    function HeaderProbe() {
      headerRenders(useTimelineMetrics());
      return <div className="track-headers" />;
    }
    render(
      <DawProvider projectPath="/tmp/p.json" initialProject={twoTrackProject()}>
        <TimelineView headerSlot={<HeaderProbe />} />
      </DawProvider>,
    );
    headerRenders.mockClear();
    act(() => useDawStore.getState().setPlayheadSec(5));
    act(() => useDawStore.getState().setPlayheadSec(6));
    expect(headerRenders).not.toHaveBeenCalled();
  });

  it("re-renders on a vertical resize only when the lane height changes", () => {
    const onRender = vi.fn();
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={twoTrackProject()}>
        <Profiler id="timeline" onRender={onRender}>
          <TimelineView />
        </Profiler>
      </DawProvider>,
    );
    const scroller = container.querySelector(".timeline-scroll") as Element;
    const ro = FakeResizeObserver.of(scroller);
    onRender.mockClear();

    // A pixel of splitter drag: same whole-px lane height, no re-render.
    act(() => resize(ro, 800, chrome + 2 * 150 + 1));
    expect(onRender).not.toHaveBeenCalled();

    act(() => resize(ro, 800, chrome + 2 * 180));
    expect(onRender).toHaveBeenCalled();
    expect(laneHeightVar(container)).toBe("180px");
  });

  it("ignores a stage resize in fixed mode", () => {
    useDawStore.setState({ laneHeightMode: "fixed", laneHeightPx: 144 });
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={twoTrackProject()}>
        <TimelineView />
      </DawProvider>,
    );
    expect(laneHeightVar(container)).toBe("144px");
    const scroller = container.querySelector(".timeline-scroll") as Element;
    const ro = FakeResizeObserver.of(scroller);
    act(() => resize(ro, 800, chrome + 2 * 300));
    expect(laneHeightVar(container)).toBe("144px");

    // Switching to fit uses the stage height measured while fixed, clamped
    // to MAX_FIT_LANE_HEIGHT.
    act(() => useDawStore.setState({ laneHeightMode: "fit" }));
    expect(laneHeightVar(container)).toBe("240px");
  });

  it("re-resolves on a mode/preference change without a resize", () => {
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={twoTrackProject()}>
        <TimelineView />
      </DawProvider>,
    );
    expect(laneHeightVar(container)).toBe("150px");

    act(() =>
      useDawStore.setState({ laneHeightMode: "fixed", laneHeightPx: 104 }),
    );
    expect(laneHeightVar(container)).toBe("104px");

    act(() => useDawStore.setState({ laneHeightMode: "fit" }));
    expect(laneHeightVar(container)).toBe("150px");

    act(() =>
      useDawStore.setState({ laneHeightMode: "fixed", laneHeightPx: 144 }),
    );
    expect(laneHeightVar(container)).toBe("144px");
  });

  describe("during a clip move", () => {
    beforeEach(() => {
      execute.mockClear();
      HTMLElement.prototype.setPointerCapture = vi.fn();
    });

    afterEach(() => {
      cancelClipPlacement();
      useDawStore.getState().setSelection(null, null);
      // Tests assign an own property; drop it to restore jsdom's.
      Reflect.deleteProperty(document, "elementFromPoint");
    });

    it("renders inspector placements on destination lanes and a valid body action cancels them", () => {
      const project = twoTrackProject({
        clips: { tracks: { host: [hostClip], guest: [] }, clip_count: 1 },
      });
      useDawStore.getState().hydrate("/tmp/p.json", project);
      useDawStore.setState({
        zoomPxPerSec: 10,
        userZoomed: true,
        timelineDragging: false,
        joinMutationInFlight: false,
      });
      const { container } = render(
        <DawProvider projectPath="/tmp/p.json" initialProject={project}>
          <TimelineView />
        </DawProvider>,
      );
      act(() =>
        useDawStore
          .getState()
          .setSelection(
            { kind: "clip", id: hostClip.id, trackId: "host" },
            null,
          ),
      );
      act(() => {
        beginClipPlacement(hostClip.id);
      });
      const active = getClipPlacement();
      if (active.kind === "idle") throw new Error("placement did not start");
      const token = active.capture.token;
      act(() => updateClipPlacement(token, "7", "guest"));
      const guest = container.querySelector('.lane-row[data-track-id="guest"]');
      const ghost = guest?.querySelector<HTMLElement>(".clip-move-ghost");
      expect(ghost?.style.left).toBe("70px");
      expect(ghost?.dataset.clipId).toBe(hostClip.id);
      expect(useDawStore.getState().project).toBe(project);
      act(() => cancelClipPlacement(token));
      expect(guest?.querySelector(".clip-move-ghost")).toBeNull();
      act(() => {
        beginClipPlacement(hostClip.id);
      });
      const hit = container.querySelector(
        '.lane-row[data-track-id="host"] .clip-hit',
      );
      if (!hit) throw new Error("clip body is missing");
      fireEvent.pointerDown(hit, { pointerId: 11, clientX: 100, clientY: 10 });
      expect(getClipPlacement()).toEqual({ kind: "idle" });
      fireEvent.pointerCancel(hit, { pointerId: 11 });
      expect(execute).not.toHaveBeenCalled();
      act(() => useDawStore.getState().setSelection(null, null));
    });

    it("keeps a lane range owner when a foreign pointer presses a clip body", () => {
      const project = twoTrackProject({
        clips: { tracks: { host: [hostClip], guest: [] }, clip_count: 1 },
      });
      useDawStore.getState().hydrate("/tmp/p.json", project);
      useDawStore.setState({ zoomPxPerSec: 10, userZoomed: true });
      const { container } = render(
        <DawProvider projectPath="/tmp/p.json" initialProject={project}>
          <TimelineView />
        </DawProvider>,
      );
      const lane = container.querySelector(
        '.lane-row[data-track-id="host"]',
      ) as HTMLElement;
      const lanes = lane.parentElement!;
      vi.spyOn(lanes, "getBoundingClientRect").mockReturnValue({
        left: 100,
      } as DOMRect);
      vi.spyOn(lane, "getBoundingClientRect").mockReturnValue({
        top: 0,
        bottom: 100,
      } as DOMRect);
      document.elementFromPoint = () => lane;
      const blank = lane.querySelector(".lane-seek")!;
      const hit = lane.querySelector(".clip-hit")!;
      fireEvent.pointerDown(blank, { pointerId: 1, clientX: 110, clientY: 10 });
      fireEvent.pointerMove(blank, { pointerId: 1, clientX: 150, clientY: 20 });
      const owned = useDawStore.getState().selection;
      expect(owned).toMatchObject({ kind: "range" });
      fireEvent.pointerDown(hit, { pointerId: 2, clientX: 140, clientY: 10 });
      fireEvent.pointerMove(hit, { pointerId: 2, clientX: 180, clientY: 10 });
      fireEvent.pointerUp(hit, { pointerId: 2, clientX: 180, clientY: 10 });
      expect(useDawStore.getState().selection).toBe(owned);
      expect(execute).not.toHaveBeenCalled();
      fireEvent.pointerMove(blank, { pointerId: 1, clientX: 170, clientY: 20 });
      expect(useDawStore.getState().selection).toMatchObject({ kind: "range" });
      expect(useDawStore.getState().selection).not.toBe(owned);
      fireEvent.pointerCancel(blank, { pointerId: 1 });
      expect(useDawStore.getState().selection).toBeNull();
    });

    it("drops a lane range when the lane surface loses pointer capture", () => {
      const project = twoTrackProject({
        clips: { tracks: { host: [hostClip], guest: [] }, clip_count: 1 },
      });
      useDawStore.getState().hydrate("/tmp/p.json", project);
      useDawStore.setState({ zoomPxPerSec: 10, userZoomed: true });
      const { container } = render(
        <DawProvider projectPath="/tmp/p.json" initialProject={project}>
          <TimelineView />
        </DawProvider>,
      );
      const lane = container.querySelector(
        '.lane-row[data-track-id="host"]',
      ) as HTMLElement;
      const lanes = lane.parentElement!;
      vi.spyOn(lanes, "getBoundingClientRect").mockReturnValue({
        left: 100,
      } as DOMRect);
      vi.spyOn(lane, "getBoundingClientRect").mockReturnValue({
        top: 0,
        bottom: 100,
      } as DOMRect);
      document.elementFromPoint = () => lane;
      const blank = lane.querySelector(".lane-seek")!;
      fireEvent.pointerDown(blank, { pointerId: 1, clientX: 110, clientY: 10 });
      fireEvent.pointerMove(blank, { pointerId: 1, clientX: 150, clientY: 20 });
      expect(useDawStore.getState().selection).toMatchObject({ kind: "range" });
      fireEvent.lostPointerCapture(lanes, { pointerId: 1 });
      expect(useDawStore.getState().selection).toBeNull();
    });

    it("keeps a second clip from replacing or canceling the body owner's preview", () => {
      const other = {
        ...hostClip,
        id: "c2",
        source_start: 3,
        source_end: 5,
        timeline_start: 6,
        timeline_end: 8,
      };
      const project = twoTrackProject({
        clips: {
          tracks: { host: [hostClip, other], guest: [] },
          clip_count: 2,
        },
      });
      useDawStore.getState().hydrate("/tmp/p.json", project);
      const { container } = render(
        <DawProvider projectPath="/tmp/p.json" initialProject={project}>
          <TimelineView />
        </DawProvider>,
      );
      const first = container.querySelector(
        '[data-testid="timeline-clip"][data-clip-id="c1"]',
      ) as HTMLElement;
      const second = container.querySelector(
        '[data-testid="timeline-clip"][data-clip-id="c2"]',
      ) as HTMLElement;
      const firstHit = first.querySelector(".clip-hit")!;
      const secondHit = second.querySelector(".clip-hit")!;
      const origin = first.style.left;
      document.elementFromPoint = () => first.closest(".lane-row");
      fireEvent.pointerDown(firstHit, {
        pointerId: 1,
        clientX: 100,
        clientY: 10,
      });
      fireEvent.pointerMove(firstHit, {
        pointerId: 1,
        clientX: 140,
        clientY: 10,
      });
      const preview = first.style.left;
      expect(preview).not.toBe(origin);
      fireEvent.pointerDown(secondHit, {
        pointerId: 2,
        clientX: 240,
        clientY: 10,
      });
      fireEvent.pointerMove(secondHit, {
        pointerId: 2,
        clientX: 280,
        clientY: 10,
      });
      fireEvent.pointerCancel(secondHit, { pointerId: 2 });
      fireEvent.pointerUp(secondHit, {
        pointerId: 2,
        clientX: 280,
        clientY: 10,
      });
      expect(first.style.left).toBe(preview);
      expect(selectedClipIdsOf(useDawStore.getState().selection)).toEqual([
        "c1",
      ]);
      expect(execute).not.toHaveBeenCalled();
      fireEvent.keyDown(document.body, { key: "Escape" });
      expect(first.style.left).toBe(origin);
      fireEvent.pointerMove(firstHit, {
        pointerId: 1,
        clientX: 180,
        clientY: 10,
      });
      fireEvent.pointerUp(firstHit, {
        pointerId: 1,
        clientX: 180,
        clientY: 10,
      });
      expect(execute).not.toHaveBeenCalled();
      fireEvent.pointerDown(secondHit, {
        pointerId: 3,
        clientX: 240,
        clientY: 10,
      });
      fireEvent.pointerMove(secondHit, {
        pointerId: 3,
        clientX: 280,
        clientY: 10,
      });
      fireEvent.pointerUp(secondHit, {
        pointerId: 3,
        clientX: 280,
        clientY: 10,
      });
      expect(execute).toHaveBeenCalledTimes(1);
      expect(execute).toHaveBeenCalledWith(
        "edit.moveClips",
        {
          clips: [expect.objectContaining({ clip_id: "c2" })],
          timesHeadId: HISTORY_ROOT_ID,
        },
        { skipWhen: true },
      );
    });

    it("holds lanes still and drops on the lane the ghost showed", () => {
      const withClip = twoTrackProject({
        clips: { tracks: { host: [hostClip], guest: [] }, clip_count: 1 },
      });
      useDawStore.getState().hydrate("/tmp/p.json", withClip);
      const { container, getByRole } = render(
        <DawProvider projectPath="/tmp/p.json" initialProject={withClip}>
          <TimelineView />
        </DawProvider>,
      );
      const lane = (id: string) =>
        container.querySelector(`.lane-row[data-track-id="${id}"]`) as Element;
      const hit = getByRole("button", { name: /^Select .+ clip at / });

      document.elementFromPoint = () => lane("guest");
      fireEvent.pointerDown(hit, { pointerId: 1, clientX: 100, clientY: 10 });
      fireEvent.pointerMove(hit, { pointerId: 1, clientX: 140, clientY: 90 });
      expect(lane("guest").querySelector(".clip-move-ghost")).toBeTruthy();

      act(() => {
        useDawStore.setState({
          project: {
            ...withClip,
            clips: {
              ...withClip.clips,
              tracks: {
                ...withClip.clips.tracks,
                host: [
                  {
                    ...hostClip,
                    clipping_regions: [{ start_s: 0.5, end_s: 1 }],
                  },
                ],
              },
            },
            chapters: [{ time: 1, title: "Intro" }],
            comments: [sampleComment()],
            history: {
              ...withClip.history,
              head_id: parseHistoryEntryId("peer-head")!,
            },
          },
        });
      });
      expect(laneHeightVar(container)).toBe("150px");
      document.elementFromPoint = () => lane("host");

      fireEvent.pointerUp(hit, { pointerId: 1, clientX: 140, clientY: 90 });
      expect(execute).toHaveBeenCalledWith(
        "edit.moveClips",
        {
          clips: [
            expect.objectContaining({ clip_id: "c1", track_id: "guest" }),
          ],
          // The step the drag began at: the server takes the drop past later edits.
          timesHeadId: HISTORY_ROOT_ID,
        },
        { skipWhen: true },
      );
      // Released: the lanes catch up with the new marker rows.
      expect(laneHeightVar(container)).toBe(
        `${(2 * 150 - MARKER_ROW_HEIGHT) / 2}px`,
      );
    });

    it.each([
      ["a mouse", "mouse"],
      ["a pen", "pen"],
    ])(
      "saves the exact 7 s to 27 s destination from %s drag (#1034)",
      (_n, pointerType) => {
        const seven = {
          ...hostClip,
          timeline_start: 7,
          timeline_end: 9,
          source_start: 0,
          source_end: 2,
        };
        const project = twoTrackProject({
          clips: { tracks: { host: [seven], guest: [] }, clip_count: 1 },
        });
        useDawStore.getState().hydrate("/tmp/p.json", project);
        useDawStore.setState({ zoomPxPerSec: 10, userZoomed: true });
        const { container } = render(
          <DawProvider projectPath="/tmp/p.json" initialProject={project}>
            <TimelineView />
          </DawProvider>,
        );
        const hit = container.querySelector(
          '.lane-row[data-track-id="host"] .clip-hit',
        ) as HTMLElement;
        document.elementFromPoint = () =>
          container.querySelector('.lane-row[data-track-id="host"]');
        const at = (clientX: number) => ({
          pointerId: 1,
          pointerType,
          clientX,
          clientY: 10,
        });
        fireEvent.pointerDown(hit, at(100));
        fireEvent.pointerMove(hit, at(200));
        fireEvent.pointerMove(hit, at(300));
        fireEvent.pointerUp(hit, at(300));
        expect(execute).toHaveBeenCalledTimes(1);
        expect(execute).toHaveBeenCalledWith(
          "edit.moveClips",
          {
            clips: [
              expect.objectContaining({
                clip_id: "c1",
                track_id: "host",
                timeline_start: 27,
              }),
            ],
            timesHeadId: HISTORY_ROOT_ID,
          },
          { skipWhen: true },
        );
      },
    );

    describe("snapping", () => {
      afterEach(() => useDawStore.setState({ snapEnabled: true }));
      const neighbour = {
        ...hostClip,
        id: "c2",
        source_start: 6,
        source_end: 8,
        timeline_start: 6,
        timeline_end: 8,
      };
      const dropStart = (snapEnabled: boolean, altKey: boolean): number => {
        const project = twoTrackProject({
          clips: {
            tracks: { host: [hostClip, neighbour], guest: [] },
            clip_count: 2,
          },
        });
        useDawStore.getState().hydrate("/tmp/p.json", project);
        useDawStore.setState({
          zoomPxPerSec: 100,
          userZoomed: true,
          snapEnabled,
        });
        const { container } = render(
          <DawProvider projectPath="/tmp/p.json" initialProject={project}>
            <TimelineView />
          </DawProvider>,
        );
        const hit = container.querySelector(
          '[data-clip-id="c1"] .clip-hit',
        ) as HTMLElement;
        document.elementFromPoint = () =>
          container.querySelector('.lane-row[data-track-id="host"]');
        const at = (clientX: number) => ({
          pointerId: 1,
          clientX,
          clientY: 10,
          altKey,
        });
        fireEvent.pointerDown(hit, { ...at(100), altKey: false });
        fireEvent.pointerMove(hit, at(300));
        fireEvent.pointerMove(hit, at(496));
        fireEvent.pointerUp(hit, at(496));
        const call = execute.mock.calls.find(([id]) => id === "edit.moveClips");
        const moved = call?.[1] as { clips: { timeline_start: number }[] };
        return first(moved.clips).timeline_start;
      };

      it("pulls the dropped clip to the neighbour's start while Snap is on", () => {
        expect(dropStart(true, false)).toBeCloseTo(4, 6);
      });

      it("drops where the pointer is while Snap is off", () => {
        expect(dropStart(false, false)).toBeCloseTo(3.96, 6);
      });

      it("drops where the pointer is while Alt inverts Snap on", () => {
        expect(dropStart(true, true)).toBeCloseTo(3.96, 6);
      });

      it("pulls the dropped clip while Alt inverts Snap off", () => {
        expect(dropStart(false, true)).toBeCloseTo(4, 6);
      });
    });

    it("holds the lane height while the mode changes mid-drag", () => {
      const withClip = twoTrackProject({
        clips: { tracks: { host: [hostClip], guest: [] }, clip_count: 1 },
      });
      useDawStore.getState().hydrate("/tmp/p.json", withClip);
      const { container, getByRole } = render(
        <DawProvider projectPath="/tmp/p.json" initialProject={withClip}>
          <TimelineView />
        </DawProvider>,
      );
      const lane = (id: string) =>
        container.querySelector(`.lane-row[data-track-id="${id}"]`) as Element;
      const hit = getByRole("button", { name: /^Select .+ clip at / });

      document.elementFromPoint = () => lane("guest");
      fireEvent.pointerDown(hit, { pointerId: 1, clientX: 100, clientY: 10 });
      fireEvent.pointerMove(hit, { pointerId: 1, clientX: 140, clientY: 90 });
      expect(laneHeightVar(container)).toBe("150px");

      act(() =>
        useDawStore.setState({ laneHeightMode: "fixed", laneHeightPx: 104 }),
      );
      expect(laneHeightVar(container)).toBe("150px");

      fireEvent.pointerUp(hit, { pointerId: 1, clientX: 140, clientY: 90 });
      expect(laneHeightVar(container)).toBe("104px");
    });
  });
});

describe("TimelineView render isolation", () => {
  const trackIds = ["host", "guest", "third"];
  const laneClips = (trackId: string): ClipRow[] =>
    [0, 1, 2, 3, 4].map((i) => ({
      ...hostClip,
      id: `${trackId}-${i}`,
      track_id: trackId,
      source_start: i * 2,
      source_end: i * 2 + 2,
      timeline_start: i * 2,
      timeline_end: i * 2 + 2,
    }));
  const project = () =>
    minimalProject({
      tracks: trackIds.map((id) => ({
        id,
        label: id,
        role: "dialogue",
        speaker: null,
        gain_db: 0,
        muted: false,
        duration_sec: 60,
        fx_count: 0,
        stem_is_fresh: true,
      })),
      clips: {
        tracks: Object.fromEntries(trackIds.map((id) => [id, laneClips(id)])),
        clip_count: 15,
      },
    });

  beforeEach(() => {
    stubResizeObserver();
    stubElementSize(800, 600);
    // Every clip's layer holds a ready pyramid, as in a loaded session.
    waveStatus.entry = readyEntry("c3".repeat(10), {
      levels: [{ spp: 64, bins: 45000 }],
    });
    useDawStore.getState().hydrate("/tmp/p.json", project());
    useDawStore.setState({
      userZoomed: true,
      zoomPxPerSec: 40,
      followingClientId: null,
      isPlaying: true,
      selection: null,
    });
  });

  afterEach(() => {
    waveStatus.entry = null;
    useDawStore.setState({
      isPlaying: false,
      sessionClients: sessionRoster([]),
    });
    vi.unstubAllGlobals();
    Reflect.deleteProperty(HTMLElement.prototype, "clientWidth");
    Reflect.deleteProperty(HTMLElement.prototype, "clientHeight");
  });

  function mount(fixedPlayhead = false, headerSlot?: ReactNode) {
    renders.laneProps = {};
    const view = render(
      <DawProvider
        projectPath="/tmp/p.json"
        initialProject={useDawStore.getState().project}
      >
        <TimelineView fixedPlayhead={fixedPlayhead} headerSlot={headerSlot} />
      </DawProvider>,
    );
    expect(renders.clips.length).toBeGreaterThanOrEqual(15);
    renders.lanes = [];
    renders.clips = [];
    return view;
  }

  it("monitors recording without changing playback, project or committed lane renders", () => {
    const raf = stubRaf();
    vi.spyOn(performance, "now").mockReturnValue(100);
    const view = mount();
    const before = useDawStore.getState();
    const record = useRecordHostStore.getState();
    act(() =>
      record.setSnapshot(
        recordSnapshot({
          timeline_start_sec: 7,
          recording_ms: 1000,
          server_time_ns: 1,
        }),
      ),
    );
    expect(
      screen.getByRole("img", { name: /provisional recording/ }),
    ).toBeInTheDocument();
    act(() => {
      for (let i = 1; i <= 20; i++) raf.fire(100 + i * 1000);
    });
    const after = useDawStore.getState();
    expect(after.project).toBe(before.project);
    expect(after.playheadSec).toBe(before.playheadSec);
    expect(after.playheadSeekRevision).toBe(before.playheadSeekRevision);
    expect(after.lastAppliedRevision).toBe(before.lastAppliedRevision);
    expect(after.scrollLeft).toBe(before.scrollLeft);
    expect(after.stage).toBe(before.stage);
    expect(renders.lanes).toEqual([]);
    expect(renders.clips).toEqual([]);
    act(() => record.setSnapshot(null));
    expect(
      screen.queryByRole("img", { name: /provisional recording/ }),
    ).toBeNull();
    view.unmount();
    vi.restoreAllMocks();
  });

  it("resets the stored viewport width to the shell estimate on unmount", () => {
    const view = mount();
    act(() => useDawStore.setState({ timelineViewportWidth: 777 }));
    view.unmount();
    const s = useDawStore.getState();
    expect(s.timelineViewportWidth).toBe(
      estimateTimelineViewportWidth(s.shellBreakpoint),
    );
  });

  it.each([false, true])(
    "keeps lanes and clips isolated while a Create overlay is open (phone=%s)",
    (phone) => {
      const raf = stubRaf();
      useDawStore.setState({ guestMode: null, shareCapabilities: null });
      const view = mount(phone);
      try {
        act(() => {
          expect(openCreateMenu()).toBe(true);
        });
        const overlay = screen.getByRole(phone ? "dialog" : "menu");
        act(() => {
          raf.fire(0);
        });
        renders.lanes = [];
        renders.clips = [];
        const state = useDawStore.getState();
        for (let i = 1; i <= 5; i++) {
          act(() => {
            state.setPlayheadSec(i, "playback");
            state.setScrollLeft(i * 10);
            state.setPointerTrackId(trackIds[i % trackIds.length]!);
            state.setSessionClients([
              {
                client_id: `overlay-peer-${i}`,
                role: "viewer",
                playhead_sec: i,
                last_seen_ns: Date.now() * 1e6,
              },
            ]);
            useRecordHostStore.getState().setSnapshot(
              recordSnapshot({
                recording_ms: i * 1000,
                timeline_start_sec: 7,
              }),
            );
            raf.fire(i * 1000);
          });
        }
        expect(screen.getByRole(phone ? "dialog" : "menu")).toBe(overlay);
        expect(renders.lanes).toEqual([]);
        expect(renders.clips).toEqual([]);
      } finally {
        act(() => useRecordHostStore.getState().setSnapshot(null));
        view.unmount();
      }
    },
  );

  it("renders no lane or clip on playhead, scroll, pointer or presence ticks", () => {
    mount();
    const s = useDawStore.getState();
    act(() => {
      for (let i = 1; i <= 20; i++) {
        s.setPlayheadSec(i * 0.25);
      }
    });
    act(() => {
      for (let i = 1; i <= 20; i++) {
        s.setScrollLeft(i * 3);
      }
    });
    act(() => {
      for (let i = 0; i < 10; i++) {
        s.setPointerTrackId(trackIds[i % 3]!);
      }
    });
    act(() => {
      for (let i = 0; i < 5; i++) {
        s.setSessionClients([
          {
            client_id: `peer-${i}`,
            role: "viewer",
            playhead_sec: i,
            last_seen_ns: Date.now() * 1e6,
          },
        ]);
      }
    });
    expect(renders.lanes).toEqual([]);
    expect(renders.clips).toEqual([]);
  });

  it("keeps committed lanes and clips isolated from fixed-mode transport, scroll and recording updates", () => {
    const raf = stubRaf();
    const view = mount(true);
    const s = useDawStore.getState();
    const beforeRevision = s.playheadSeekRevision;
    for (let i = 1; i <= 5; i++) {
      act(() => s.setPlayheadSec(i, "playback"));
      act(() => s.setScrollLeft(i * 10));
      act(() => s.setPlayheadSec(i));
      act(() =>
        useRecordHostStore.getState().setSnapshot(
          recordSnapshot({
            state: i % 2 ? "recording" : "paused",
            recording_ms: i * 1_000,
          }),
        ),
      );
      act(() => raf.fire(i * 1_000));
    }
    expect(useDawStore.getState().playheadSec).toBe(5);
    expect(useDawStore.getState().playheadSeekRevision - beforeRevision).toBe(
      5,
    );
    expect(
      view.container.querySelector(".playhead--fixed"),
    ).toBeInTheDocument();
    expect(renders.lanes).toEqual([]);
    expect(renders.clips).toEqual([]);
    act(() => useRecordHostStore.getState().setSnapshot(null));
    view.unmount();
    act(() => raf.fire(0));
  });

  it("re-renders only the newly and previously selected clips", () => {
    mount();
    act(() =>
      useDawStore
        .getState()
        .setSelection({ kind: "clip", id: "guest-1", trackId: "guest" }, null),
    );
    renders.clips = [];
    act(() =>
      useDawStore
        .getState()
        .setSelection({ kind: "clip", id: "third-3", trackId: "third" }, null),
    );
    expect([...renders.clips].sort()).toEqual(["guest-1", "third-3"]);
  });

  it("re-renders an edited clip and its lane neighbours only", () => {
    mount();
    const prev = useDawStore.getState().project!;
    // A fresh projection from the server, as a document snapshot brings it.
    const fresh = structuredClone(prev);
    fresh.clips.tracks.host![2] = {
      ...fresh.clips.tracks.host![2]!,
      fade_in_ms: 40,
    };
    const next = projectFromDocumentSnapshot(prev, { project: fresh });
    if (!next) {
      throw new Error("snapshot dropped the project");
    }
    act(() => useDawStore.getState().setProject(next));
    expect([...renders.clips].sort()).toEqual(["host-1", "host-2"]);
    // Only the edited lane re-renders: `reuseUnchanged` keeps the untouched
    // envelopes/pending_edits/applied_edits identical, and the per-lane
    // overlay slices keep every other track's slice by reference too.
    expect(renders.lanes).toEqual(["host"]);
    const block = document.querySelector('[data-clip-id="host-2"]');
    expect(block?.querySelector(".clip-fade-line")).not.toBeNull();
    // The snapshot path built new objects instead of mutating the old ones.
    expect(prev.clips.tracks.host![2]!.fade_in_ms).toBe(0);
  });

  it("re-renders only the lane whose envelope changed", () => {
    mount();
    const prev = useDawStore.getState().project!;
    const fresh = structuredClone(prev);
    fresh.envelopes = [
      {
        track_id: "guest",
        parameter: "volume",
        points: [{ id: "p1", time: 0, value: 1.2 }],
      },
    ];
    const next = projectFromDocumentSnapshot(prev, { project: fresh });
    if (!next) {
      throw new Error("snapshot dropped the project");
    }
    act(() => useDawStore.getState().setProject(next));
    expect(renders.lanes).toEqual(["guest"]);
  });

  it("hands each lane only its own track's pending edits and applied records", () => {
    const view = mount();
    const prev = useDawStore.getState().project!;
    const fresh = structuredClone(prev);
    fresh.pending_edits = [
      {
        id: "pe-guest",
        track_id: "guest",
        type: "remove",
        reason: null,
        source_start: 1,
        source_end: 2,
        source_start_timeline: 1,
        source_end_timeline: 2,
        timeline_start: 1,
        timeline_end: 2,
        timeline_spans: [{ start: 1, end: 2 }],
        mappable: true,
        crossfade_ms: null,
        boundary_mode: null,
        cut_confidence: null,
        review_required: false,
        kind: "other",
        harsh: false,
        applied: false,
        suggest_reason: null,
      },
    ];
    fresh.applied_edits = {
      count: 1,
      records: [
        {
          id: "ar-third",
          applied_at: "2024-01-01T00:00:00Z",
          operation: "cut",
          track_ids: ["third"],
          timeline_start: 4,
          timeline_end: 5,
          source_start: 4,
          source_end: 5,
          reason: null,
          params: {},
          restore: { state: "history_only" },
        },
      ],
    };
    const next = projectFromDocumentSnapshot(prev, { project: fresh });
    if (!next) {
      throw new Error("snapshot dropped the project");
    }
    act(() => useDawStore.getState().setProject(next));
    const ids = (list: readonly { id: string }[] | undefined) =>
      list?.map((item) => item.id);
    expect(ids(renders.laneProps.guest?.pendingEdits)).toEqual(["pe-guest"]);
    expect(ids(renders.laneProps.host?.pendingEdits)).toEqual([]);
    expect(ids(renders.laneProps.third?.pendingEdits)).toEqual([]);
    expect(ids(renders.laneProps.third?.appliedRecords)).toEqual(["ar-third"]);
    expect(ids(renders.laneProps.host?.appliedRecords)).toEqual([]);
    expect(ids(renders.laneProps.guest?.appliedRecords)).toEqual([]);
    const lane = (id: string) =>
      view.container.querySelector(`.lane-row[data-track-id="${id}"]`);
    expect(lane("guest")?.querySelector(".pending-overlay")).not.toBeNull();
    expect(lane("host")?.querySelector(".pending-overlay")).toBeNull();
    expect(lane("third")?.querySelector(".pending-overlay")).toBeNull();
  });

  describe("Alt-click Split", () => {
    const lanesOf = (container: HTMLElement) => {
      const lanes = container.querySelector(".lane-row")
        ?.parentElement as HTMLElement;
      Object.defineProperty(lanes, "getBoundingClientRect", {
        configurable: true,
        value: () => ({ left: 0, top: 0, width: 800, height: 216 }),
      });
      return lanes;
    };
    const guides = (container: HTMLElement) =>
      container.querySelectorAll<HTMLElement>(".split-guide");
    const altPress = (
      el: Element,
      init: { clientX: number; clientY?: number },
    ) =>
      fireEvent.pointerDown(el, {
        ...init,
        altKey: true,
        pointerType: "mouse",
        button: 0,
      });
    const bladeCalls = () =>
      execute.mock.calls.filter(([id]) => id === "edit.bladeCut");

    beforeEach(() => {
      execute.mockReset();
      execute.mockResolvedValue({ status: "ok" });
      useDawStore.setState({ splitHoverSec: null, isPlaying: false });
    });
    afterEach(() => {
      useDawStore.getState().setSplitHoverSec(null);
    });

    it("draws the guide on target lanes at the pointer time while Alt is held", () => {
      useDawStore.getState().selectTracks(["guest"], null);
      const { container } = mount();
      const lanes = lanesOf(container);
      fireEvent.pointerMove(lanes, { clientX: 100, altKey: true });
      // One target lane (guest, the second): 100 px at 40 px/s is 2.5 s.
      expect(guides(container)).toHaveLength(1);
      expect(guides(container)[0]!.style.left).toBe("100px");
      const laneHeight = (
        container.querySelector(".timeline-area") as HTMLElement
      ).style.getPropertyValue("--lane-height");
      expect(guides(container)[0]!.style.top).toBe(laneHeight);
      expect(useDawStore.getState().splitHoverSec).toBe(2.5);
      expect(lanes).toHaveAttribute("data-split-armed");
      expect(renders.clips).toEqual([]);

      fireEvent.pointerLeave(lanes);
      expect(guides(container)).toHaveLength(0);
      expect(useDawStore.getState().splitHoverSec).toBeNull();
      expect(lanes).not.toHaveAttribute("data-split-armed");
    });

    it("draws the guide on every lane when no track is selected", () => {
      const { container } = mount();
      fireEvent.pointerMove(lanesOf(container), {
        clientX: 40,
        altKey: true,
      });
      expect(guides(container)).toHaveLength(3);
    });

    it("draws the guide only on dialogue lanes when no track is targeted", () => {
      useDawStore.setState((s) => ({
        project: s.project && {
          ...s.project,
          tracks: s.project.tracks.map((t, i) =>
            i === 0 ? { ...t, role: "music" } : t,
          ),
        },
      }));
      const { container } = mount();
      fireEvent.pointerMove(lanesOf(container), { clientX: 40, altKey: true });
      expect(guides(container)).toHaveLength(2);
      expect(guides(container)[0]!.style.top).not.toBe("0px");
    });

    it("keeps the dialogue-lane guide when a clip is selected", () => {
      useDawStore.setState((s) => ({
        project: s.project && {
          ...s.project,
          tracks: s.project.tracks.map((t, i) =>
            i === 0 ? { ...t, role: "music" } : t,
          ),
        },
      }));
      useDawStore.getState().selectClip("c1", "host", undefined, null);
      const { container } = mount();
      fireEvent.pointerMove(lanesOf(container), { clientX: 40, altKey: true });
      expect(guides(container)).toHaveLength(2);
    });

    it("draws no guide without Alt", () => {
      const { container } = mount();
      fireEvent.pointerMove(lanesOf(container), { clientX: 100 });
      expect(guides(container)).toHaveLength(0);
      expect(useDawStore.getState().splitHoverSec).toBeNull();
    });

    it("follows the Alt key while the pointer rests, and drops it on key up", () => {
      const { container } = mount();
      fireEvent.pointerMove(lanesOf(container), { clientX: 200 });
      expect(guides(container)).toHaveLength(0);
      fireEvent.keyDown(window, { key: "Alt", altKey: true });
      expect(guides(container)).toHaveLength(3);
      expect(guides(container)[0]!.style.left).toBe("200px");
      fireEvent.keyUp(window, { key: "Alt" });
      expect(guides(container)).toHaveLength(0);
    });

    it("clears the guide when the window loses focus or the page is hidden", () => {
      const { container } = mount();
      fireEvent.pointerMove(lanesOf(container), { clientX: 80, altKey: true });
      expect(guides(container)).toHaveLength(3);
      fireEvent.blur(window);
      expect(guides(container)).toHaveLength(0);

      fireEvent.keyDown(window, { key: "Alt", altKey: true });
      expect(guides(container)).toHaveLength(3);
      const visibility = vi
        .spyOn(document, "visibilityState", "get")
        .mockReturnValue("hidden");
      fireEvent(document, new Event("visibilitychange"));
      visibility.mockRestore();
      expect(guides(container)).toHaveLength(0);
    });

    it("recomputes the guide time when the timeline scrolls under a held Alt and a resting pointer", () => {
      const { container } = mount();
      const lanes = lanesOf(container);
      let laneLeft = 0;
      Object.defineProperty(lanes, "getBoundingClientRect", {
        configurable: true,
        value: () => ({ left: laneLeft, top: 0, width: 800, height: 216 }),
      });
      fireEvent.pointerMove(lanes, { clientX: 100, altKey: true });
      expect(useDawStore.getState().splitHoverSec).toBe(2.5);

      const scroller = container.querySelector(
        ".timeline-scroll",
      ) as HTMLElement;
      laneLeft = -80;
      scroller.scrollLeft = 80;
      fireEvent.scroll(scroller);
      expect(useDawStore.getState().scrollLeft).toBe(80);
      expect(useDawStore.getState().splitHoverSec).toBe(4.5);
    });

    it("refreshes the guide after a store-first followed pan reaches the DOM", () => {
      const { container } = mount();
      const lanes = lanesOf(container);
      let laneLeft = 0;
      Object.defineProperty(lanes, "getBoundingClientRect", {
        configurable: true,
        value: () => ({ left: laneLeft, top: 0, width: 800, height: 216 }),
      });
      fireEvent.pointerMove(lanes, { clientX: 100, altKey: true });
      expect(useDawStore.getState().splitHoverSec).toBe(2.5);
      act(() => useDawStore.setState({ scrollLeft: 80 }));
      laneLeft = -80;
      const scroller = container.querySelector(
        ".timeline-scroll",
      ) as HTMLElement;
      scroller.scrollLeft = 80;
      fireEvent.scroll(scroller);
      expect(useDawStore.getState().splitHoverSec).toBe(4.5);
    });

    it("refreshes a resting Alt guide after zoom changes without scrolling", () => {
      useDawStore.setState({ scrollLeft: 0 });
      const { container } = mount();
      const lanes = lanesOf(container);
      fireEvent.pointerMove(lanes, { clientX: 100, altKey: true });
      expect(useDawStore.getState().splitHoverSec).toBe(2.5);
      act(() => useDawStore.setState({ zoomPxPerSec: 80 }));
      expect(useDawStore.getState().scrollLeft).toBe(0);
      expect(useDawStore.getState().splitHoverSec).toBe(1.25);
    });

    it("refreshes a resting guide after measured header width changes at fixed zoom", () => {
      useDawStore.setState({ scrollLeft: 0 });
      const { container } = mount(false, <div className="track-headers" />);
      const header = container.querySelector(".track-headers")!;
      let width = 168;
      Object.defineProperty(header, "offsetWidth", {
        configurable: true,
        get: () => width,
      });
      const lanes = lanesOf(container);
      Object.defineProperty(lanes, "getBoundingClientRect", {
        configurable: true,
        value: () => ({ left: width, top: 0, width: 2400, height: 216 }),
      });
      act(() => FakeResizeObserver.of(header).fire(header));
      fireEvent.pointerMove(lanes, { clientX: 200, altKey: true });
      expect(useDawStore.getState().splitHoverSec).toBe(0.8);
      width = 56;
      act(() => FakeResizeObserver.of(header).fire(header));
      expect(useDawStore.getState().zoomPxPerSec).toBe(40);
      expect(useDawStore.getState().scrollLeft).toBe(0);
      expect(useDawStore.getState().splitHoverSec).toBe(3.6);
    });

    it("leaves the hover time cleared when the timeline scrolls after Alt is released", () => {
      const { container } = mount();
      const lanes = lanesOf(container);
      fireEvent.pointerMove(lanes, { clientX: 100, altKey: true });
      fireEvent.keyUp(window, { key: "Alt" });
      expect(useDawStore.getState().splitHoverSec).toBeNull();
      const scroller = container.querySelector(
        ".timeline-scroll",
      ) as HTMLElement;
      scroller.scrollLeft = 80;
      fireEvent.scroll(scroller);
      expect(useDawStore.getState().splitHoverSec).toBeNull();
    });

    it("clears the hover time when the timeline unmounts mid-hover", () => {
      const { container, unmount } = mount();
      fireEvent.pointerMove(lanesOf(container), { clientX: 100, altKey: true });
      expect(useDawStore.getState().splitHoverSec).toBe(2.5);
      unmount();
      expect(useDawStore.getState().splitHoverSec).toBeNull();
    });

    it("shows no guide for a viewer who cannot suggest edits", () => {
      const { container } = mount();
      act(() =>
        useDawStore.setState({
          projectPath: "share:viewer-token",
          shareCapabilities: ["comment"],
        }),
      );
      const lanes = lanesOf(container);
      fireEvent.pointerMove(lanes, { clientX: 80, altKey: true });
      expect(guides(container)).toHaveLength(0);
      expect(lanes).not.toHaveAttribute("data-split-armed");
      act(() =>
        useDawStore.setState({
          projectPath: "/tmp/p.json",
          shareCapabilities: null,
        }),
      );
    });

    it("splits at the pointer time on an Alt-click of empty lane", () => {
      const { container } = mount();
      lanesOf(container);
      const seek = container.querySelector(".lane-seek") as HTMLElement;
      altPress(seek, { clientX: 100 });
      fireEvent.click(seek, { clientX: 100, altKey: true });
      expect(bladeCalls()).toEqual([
        ["edit.bladeCut", { atTime: 2.5 }, { skipWhen: true }],
      ]);
    });

    it("splits at the pointer time on an Alt-click of a clip, without selecting it", () => {
      const { container } = mount();
      lanesOf(container);
      const clip = container.querySelector(".clip-hit") as HTMLElement;
      fireEvent.pointerDown(clip, {
        clientX: 61,
        altKey: true,
        pointerType: "mouse",
        button: 0,
      });
      fireEvent.click(clip, { clientX: 61, altKey: true });
      expect(bladeCalls()).toEqual([
        ["edit.bladeCut", { atTime: 1.525 }, { skipWhen: true }],
      ]);
      expect(useDawStore.getState().selection).toBeNull();
    });

    it("leaves an Alt-click on a control inside a lane to that control", () => {
      const { container } = mount();
      const lanes = lanesOf(container);
      const chip = document.createElement("button");
      lanes.append(chip);
      altPress(chip, { clientX: 100 });
      fireEvent.click(chip, { clientX: 100, altKey: true });
      expect(bladeCalls()).toEqual([]);
    });

    it("never splits on a plain click, on a clip or on empty lane", () => {
      const { container } = mount();
      lanesOf(container);
      fireEvent.click(container.querySelector(".lane-seek") as HTMLElement, {
        clientX: 100,
      });
      fireEvent.click(container.querySelector(".clip-hit") as HTMLElement, {
        clientX: 20,
      });
      expect(bladeCalls()).toEqual([]);
    });

    it("says why when the split is refused", async () => {
      execute.mockResolvedValue({
        status: "disabled",
        reason: "Splitting needs permission to suggest edits",
      });
      const { container } = mount();
      lanesOf(container);
      const seek = container.querySelector(".lane-seek") as HTMLElement;
      altPress(seek, { clientX: 100 });
      fireEvent.click(seek, { clientX: 100, altKey: true });
      await vi.waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Splitting needs permission to suggest edits",
        ),
      );
    });

    it("says so in plain words when the split fails on a gap", async () => {
      execute.mockRejectedValue(
        new ApiError(
          "no clip at timeline 2.5 on tracks ['host']",
          "no_clip_at_time",
        ),
      );
      const { container } = mount();
      lanesOf(container);
      const seek = container.querySelector(".lane-seek") as HTMLElement;
      altPress(seek, { clientX: 100 });
      fireEvent.click(seek, { clientX: 100, altKey: true });
      await vi.waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "There is no clip at that time to split",
        ),
      );
    });

    it("announces any other failure of the split", async () => {
      execute.mockRejectedValue(new Error("Project is read-only"));
      const { container } = mount();
      lanesOf(container);
      const seek = container.querySelector(".lane-seek") as HTMLElement;
      altPress(seek, { clientX: 100 });
      fireEvent.click(seek, { clientX: 100, altKey: true });
      await vi.waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Project is read-only",
        ),
      );
    });

    it("does not split when Alt is dragged across the lanes and released", () => {
      const { container } = mount();
      const lanes = lanesOf(container);
      const seek = container.querySelector(".lane-seek") as HTMLElement;
      altPress(seek, { clientX: 100 });
      fireEvent.pointerMove(lanes, { clientX: 150, altKey: true });
      fireEvent.pointerUp(lanes, { clientX: 150, altKey: true });
      fireEvent.click(lanes, { clientX: 150, altKey: true });
      expect(bladeCalls()).toEqual([]);
    });

    it("splits an Alt press that moved less than the drag threshold", () => {
      const { container } = mount();
      lanesOf(container);
      const seek = container.querySelector(".lane-seek") as HTMLElement;
      altPress(seek, { clientX: 100 });
      fireEvent.click(seek, { clientX: 102, altKey: true });
      expect(bladeCalls()).toHaveLength(1);
    });

    it("spends the Alt press once: a later click without a press never splits", () => {
      const { container } = mount();
      lanesOf(container);
      const seek = container.querySelector(".lane-seek") as HTMLElement;
      altPress(seek, { clientX: 100 });
      fireEvent.click(seek, { clientX: 100, altKey: true });
      fireEvent.click(seek, { clientX: 100, altKey: true });
      expect(bladeCalls()).toHaveLength(1);
    });

    it("forgets an Alt press once a plain press follows it", () => {
      const { container } = mount();
      lanesOf(container);
      const seek = container.querySelector(".lane-seek") as HTMLElement;
      altPress(seek, { clientX: 100 });
      fireEvent.pointerDown(seek, { clientX: 100, pointerType: "mouse" });
      fireEvent.click(seek, { clientX: 100, altKey: true });
      expect(bladeCalls()).toEqual([]);
    });

    it("leaves a click on the ruler a plain seek, Alt or not", () => {
      const { container } = mount();
      lanesOf(container);
      fireEvent.click(
        screen.getByRole("slider", { name: "Timeline position" }),
        {
          clientX: 100,
          altKey: true,
        },
      );
      expect(bladeCalls()).toEqual([]);
    });
  });
});

describe("TimelineView automatic reduction inspection", () => {
  const region = {
    trackId: "host",
    occurrenceId: "c1",
    kind: "late_gate" as const,
    sourceSpan: { start: 31, end: 32 },
    timelineSpan: { start: 5, end: 6 },
    actualSourceSpan: { start: 31, end: 32 },
    restore: { state: "unavailable" as const, reason: "No current target" },
  };
  const inspection: ClipBleedInspection = {
    clipLabel: "Host",
    planState: "ready",
    planReasons: [],
    artifactState: "current",
    restoreState: "none",
    savedSourceSpans: [],
    fadeSec: 0.005,
    reduction: "attenuate",
    attenuationDb: -24,
    regions: [region],
  };
  const placed = {
    ...hostClip,
    source_start: 30,
    source_end: 34,
    timeline_start: 4,
    timeline_end: 8,
  };
  const project = () =>
    twoTrackProject({
      clips: { tracks: { host: [placed], guest: [] }, clip_count: 1 },
    });

  beforeEach(() => {
    stubResizeObserver();
    stubElementSize(800, 600);
    resetDocumentAuthority("/tmp/p.json");
    useDawStore.getState().hydrate("/tmp/p.json", project());
    useDawStore.setState({
      userZoomed: true,
      zoomPxPerSec: 40,
      timelineDragging: false,
      joinMutationInFlight: false,
    });
    vi.mocked(loadClipBleedInspection).mockResolvedValue(inspection);
  });
  afterEach(() => {
    vi.useRealTimers();
    clipBleedSession.retire();
    cancelClipPlacement();
    resetDocumentAuthority();
    vi.unstubAllGlobals();
    Reflect.deleteProperty(HTMLElement.prototype, "clientWidth");
    Reflect.deleteProperty(HTMLElement.prototype, "clientHeight");
  });
  async function mount() {
    const view = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={project()}>
        <TimelineView />
      </DawProvider>,
    );
    await act(async () =>
      clipBleedSession.open({
        trackId: "host",
        clipId: "c1",
        clipLabel: "Host",
      }),
    );
    return view;
  }
  it("draws only the inspected occurrence using its timeline clock and selects its region", async () => {
    const { container } = await mount();
    const band = container.querySelector<HTMLElement>(
      ".bleed-attenuation-band",
    )!;
    expect(band.style.left).toBe("200px");
    expect(band.style.width).toBe("40px");
    expect(band.closest(".lane-row")).toHaveAttribute("data-track-id", "host");
    fireEvent.click(
      screen.getByRole("button", { name: /^Automatic reduction, timeline/ }),
    );
    expect(useDawStore.getState().selection).toEqual({
      kind: "bleedAttenuation",
      id: "c1",
      trackId: "host",
      regionKey: bleedAttenuationRegionKey(region),
    });
    expect(clipBleedSession.getSnapshot()?.selectedKey).toBe(
      bleedAttenuationRegionKey(region),
    );
  });
  it("keeps scrolling touches unchanged and rolls selection and session back when a second finger cancels a long press", async () => {
    await mount();
    const band = screen.getByRole("button", {
      name: /^Automatic reduction, timeline/,
    });
    place(band, { left: 200, top: 100, right: 240, bottom: 110 });
    const baseline = { kind: "clip" as const, id: "c1", trackId: "host" };
    act(() => useDawStore.getState().setSelection(baseline, null));
    vi.useFakeTimers();
    const touch = {
      pointerId: 7,
      pointerType: "touch",
      isPrimary: true,
      clientX: 220,
      clientY: 105,
    };
    fireEvent.pointerDown(band, touch);
    fireEvent.pointerMove(band, { ...touch, clientY: 200 });
    fireEvent.pointerCancel(band, touch);
    act(() => {
      vi.advanceTimersByTime(LONG_PRESS_MS * 2);
    });
    expect(useDawStore.getState().selection).toEqual(baseline);
    expect(clipBleedSession.getSnapshot()?.selectedKey).toBeNull();
    fireEvent.pointerDown(band, { ...touch, pointerId: 8 });
    act(() => {
      vi.advanceTimersByTime(LONG_PRESS_MS + 1);
    });
    expect(useDawStore.getState().selection?.kind).toBe("bleedAttenuation");
    expect(clipBleedSession.getSnapshot()?.selectedKey).toBe(
      bleedAttenuationRegionKey(region),
    );
    fireEvent.pointerDown(band, { ...touch, pointerId: 9, isPrimary: false });
    expect(useDawStore.getState().selection).toEqual(baseline);
    expect(clipBleedSession.getSnapshot()?.selectedKey).toBeNull();
    fireEvent.pointerUp(band, { ...touch, pointerId: 8 });
    fireEvent.pointerUp(band, { ...touch, pointerId: 9, isPrimary: false });
  });
  it("hides bands for a placement preview and restores them after cancellation", async () => {
    const { container } = await mount();
    act(() => {
      useDawStore
        .getState()
        .setSelection({ kind: "clip", id: "c1", trackId: "host" }, null);
      beginClipPlacement("c1");
    });
    expect(getClipPlacement().kind).not.toBe("idle");
    expect(container.querySelector(".bleed-attenuation-band")).toBeNull();
    act(() => cancelClipPlacement());
    expect(container.querySelector(".bleed-attenuation-band")).not.toBeNull();
  });
  it("cancels an unrelated placement before selecting the inspected region", async () => {
    const other = {
      ...placed,
      id: "other",
      timeline_start: 10,
      timeline_end: 14,
    };
    const withOther = project();
    withOther.clips.tracks.host!.push(other);
    withOther.clips.clip_count = 2;
    useDawStore.getState().hydrate("/tmp/p.json", withOther);
    const view = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={withOther}>
        <TimelineView />
      </DawProvider>,
    );
    await act(async () =>
      clipBleedSession.open({
        trackId: "host",
        clipId: "c1",
        clipLabel: "Host",
      }),
    );
    act(() => {
      useDawStore
        .getState()
        .setSelection({ kind: "clip", id: "other", trackId: "host" }, null);
      beginClipPlacement("other");
    });
    fireEvent.click(
      screen.getByRole("button", { name: /^Automatic reduction, timeline/ }),
    );
    expect(getClipPlacement().kind).toBe("idle");
    expect(useDawStore.getState().selection?.kind).toBe("bleedAttenuation");
    expect(
      view.container.querySelector(".bleed-attenuation-band"),
    ).not.toBeNull();
  });
  it("removes bands when inspection is stale or its occurrence disappears", async () => {
    const { container } = await mount();
    act(() => {
      const p = useDawStore.getState().project!;
      useDawStore.getState().setProject({
        ...p,
        history: { ...p.history, head_id: parseHistoryEntryId("peer-head")! },
      });
    });
    expect(clipBleedSession.getSnapshot()?.read.state).toBe("error");
    expect(container.querySelector(".bleed-attenuation-band")).toBeNull();
    await act(async () => clipBleedSession.refresh());
    expect(container.querySelector(".bleed-attenuation-band")).not.toBeNull();
    act(() => {
      const p = useDawStore.getState().project!;
      useDawStore.getState().setProject({
        ...p,
        clips: { tracks: { host: [], guest: [] }, clip_count: 0 },
      });
    });
    expect(clipBleedSession.getSnapshot()).toBeNull();
    expect(container.querySelector(".bleed-attenuation-band")).toBeNull();
  });
});

setProjectAnnotations(preview);

async function show(
  story: (typeof stories)[Exclude<keyof typeof stories, "default">],
) {
  const Story = composeStory({ ...story, play: undefined }, stories.default);
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return {
    canvasElement,
    args: Story.args as NonNullable<typeof stories.default.args> &
      Record<string, unknown>,
  };
}

describe("TimelineView stories", () => {
  it("arranged story", async () => {
    const { canvasElement } = await show(stories.Arranged);
    expect(
      await within(canvasElement).findByRole("button", {
        name: "Mira",
      }),
    ).toBeVisible();
    expect(
      canvasElement.querySelectorAll(".clip-block").length,
    ).toBeGreaterThan(0);
    expect(
      within(canvasElement).queryByRole("button", {
        name: /^Select .* clip/,
        pressed: true,
      }),
    ).toBeNull();
  });

  it("clip selected story", async () => {
    const { canvasElement } = await show(stories.ClipSelected);
    expect(
      await within(canvasElement).findByRole("button", {
        name: "Mira",
      }),
    ).toBeVisible();
    expect(
      within(canvasElement).getByRole("button", {
        name: /^Select Mira clip/,
        pressed: true,
      }),
    ).toBeVisible();
  });

  it("with recorded sessions story", async () => {
    const { canvasElement } = await show(stories.WithRecordedSessions);
    const canvas = within(canvasElement);
    expect(await canvas.findByRole("button", { name: "Mira" })).toBeVisible();
  });

  it("sessions loading story", async () => {
    const { canvasElement } = await show(stories.SessionsLoading);
    const canvas = within(canvasElement);
    expect(await canvas.findByRole("button", { name: "Mira" })).toBeVisible();
    expect(canvas.queryByText("S1")).toBeNull();
  });

  it("sessions error story", async () => {
    const { canvasElement } = await show(stories.SessionsError);
    const canvas = within(canvasElement);
    expect(await canvas.findByRole("button", { name: "Mira" })).toBeVisible();
    expect(canvas.queryByText("S1")).toBeNull();
  });

  it("guest no sessions story", async () => {
    const { canvasElement } = await show(stories.GuestNoSessions);
    const canvas = within(canvasElement);
    expect(await canvas.findByRole("button", { name: "Mira" })).toBeVisible();
    expect(canvas.queryByText("S1")).toBeNull();
  });
});
