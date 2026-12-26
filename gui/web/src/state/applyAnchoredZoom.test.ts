import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { minimalProject } from "../test/fixtures";
import { MAX_CONTENT_PX } from "../utils/timelineZoom.generated";
import { MAX_ZOOM_PX_PER_SEC, ZOOM_STEP } from "../utils/zoom";
import { noteZoomPointerClientX } from "../utils/zoomPointer";
import { useDawStore, zoomReclampPatch } from "./dawStore";
import { timelineViewportRegistry } from "./timelineViewportRegistry";

function testTimelineElement(el: HTMLElement | null) {
  timelineViewportRegistry.setTimelineElement(el);
  return {};
}
function testLeadPx(px: number) {
  timelineViewportRegistry.setLeadPx(px);
  return {};
}

type FakeTimelineOptions = {
  left?: number;
  clientWidth?: number;
  /** Sticky header width (`.track-headers` offsetWidth), if any. */
  headerWidth?: number;
  /** Replaces the plain `scrollLeft` field (e.g. a clamping accessor). */
  scrollLeft?: PropertyDescriptor;
};

/** A scroller (400px, no headers, left edge at 0 unless overridden). */
function fakeTimelineEl({
  left = 0,
  clientWidth = 400,
  headerWidth,
  scrollLeft = { value: 0, writable: true },
}: FakeTimelineOptions = {}): HTMLElement {
  const header =
    headerWidth === undefined ? null : { offsetWidth: headerWidth };
  const el = {
    clientWidth,
    getBoundingClientRect: () => ({ left }),
    querySelector: (sel: string) => (sel === ".track-headers" ? header : null),
  };
  Object.defineProperty(el, "scrollLeft", {
    configurable: true,
    ...scrollLeft,
  });
  return el as unknown as HTMLElement;
}

describe("applyAnchoredZoom", () => {
  beforeEach(() => {
    noteZoomPointerClientX(null);
    useDawStore.setState({ ...testLeadPx(0) });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("updates store scroll without writing el.scrollLeft before layout", () => {
    const scrollLeftSetter = vi.fn();
    let domScroll = 0;
    const el = fakeTimelineEl({
      scrollLeft: {
        get: () => domScroll,
        set(v: number) {
          // Simulate pre-zoom clamp: content still only 400px wide.
          const maxScroll = 0;
          domScroll = Math.min(Math.max(0, v), maxScroll);
          scrollLeftSetter(v);
        },
      },
    });

    useDawStore.setState({
      project: { timeline_duration_sec: 60 } as never,
      zoomPxPerSec: 40 / 6, // fitted-ish narrow zoom
      scrollLeft: 0,
      userZoomed: false,
      ...testTimelineElement(el),
    });

    const before = useDawStore.getState().zoomPxPerSec;
    useDawStore.getState().applyAnchoredZoom(before * ZOOM_STEP, 200);

    expect(scrollLeftSetter).not.toHaveBeenCalled();
    const s = useDawStore.getState();
    expect(s.zoomPxPerSec).toBeCloseTo(before * ZOOM_STEP);
    expect(s.scrollLeft).toBeGreaterThan(0);
    expect(s.userZoomed).toBe(true);
    expect(domScroll).toBe(0);
  });

  it("keeps pointer anchor across rapid ticks while DOM scroll is stale", () => {
    const domScroll = 0;
    const el = fakeTimelineEl({
      scrollLeft: {
        get: () => domScroll, // never updated mid-burst
        set() {
          /* ignore — layout not applied yet */
        },
      },
    });

    const startZoom = 10;
    const clientX = 200;
    useDawStore.setState({
      project: { timeline_duration_sec: 120 } as never,
      zoomPxPerSec: startZoom,
      scrollLeft: 100,
      userZoomed: false,
      ...testTimelineElement(el),
    });

    const anchorSec = (clientX - 0 + 100) / startZoom;
    const apply = useDawStore.getState().applyAnchoredZoom;
    apply(useDawStore.getState().zoomPxPerSec * ZOOM_STEP, clientX);
    apply(useDawStore.getState().zoomPxPerSec * ZOOM_STEP, clientX);
    apply(useDawStore.getState().zoomPxPerSec * ZOOM_STEP, clientX);

    const s = useDawStore.getState();
    const timeUnderPointer = (clientX - 0 + s.scrollLeft) / s.zoomPxPerSec;
    expect(timeUnderPointer).toBeCloseTo(anchorSec, 5);
    expect(s.zoomPxPerSec).toBeCloseTo(startZoom * ZOOM_STEP ** 3);
  });

  it("lets a padded fixed-playhead view zoom near 0 without clamping (#385)", () => {
    const el = fakeTimelineEl();
    const base = {
      project: { timeline_duration_sec: 60 } as never,
      zoomPxPerSec: 10,
      userZoomed: false,
      ...testTimelineElement(el),
    };
    // 1 s sits under a pointer at x=210 when the view is scrolled to −200.
    useDawStore.setState({ ...base, scrollLeft: -200, ...testLeadPx(200) });
    useDawStore.getState().applyAnchoredZoom(20, 210);
    let s = useDawStore.getState();
    expect((210 + s.scrollLeft) / s.zoomPxPerSec).toBeCloseTo(1, 9);
    expect(s.scrollLeft).toBe(-190);

    // Zooming out from the start would want −5 px: a zoom never opens a gap
    // before time 0, padded or not.
    useDawStore.setState({ ...base, scrollLeft: 0, ...testLeadPx(200) });
    useDawStore.getState().applyAnchoredZoom(5, 10);
    expect(useDawStore.getState().scrollLeft).toBe(0);
    useDawStore.setState({ ...base, scrollLeft: 0, ...testLeadPx(0) });
    useDawStore.getState().applyAnchoredZoom(5, 10);
    s = useDawStore.getState();
    expect(s.scrollLeft).toBe(0);
  });

  it("ignores a stale touch X for command zoom on a fixed playhead (#385)", () => {
    // Menu and key zoom keep the playhead under the line, wherever the last
    // pointer was.
    noteZoomPointerClientX(50);
    useDawStore.setState({
      project: { timeline_duration_sec: 60 } as never,
      zoomPxPerSec: 10,
      playheadSec: 30,
      scrollLeft: 100, // 30 s at the center of a 400px viewport
      userZoomed: false,
      ...testTimelineElement(fakeTimelineEl()),
      ...testLeadPx(200),
    });
    useDawStore.getState().applyAnchoredZoom(20);
    const s = useDawStore.getState();
    expect((s.scrollLeft + 200) / s.zoomPxPerSec).toBeCloseTo(30, 9);
  });

  it("keeps the playhead's time and place through command zoom (#388)", () => {
    // A playhead left of center (time 0 loads beside the headers) stays put.
    useDawStore.setState({
      project: { timeline_duration_sec: 3600 } as never,
      zoomPxPerSec: 1,
      playheadSec: 105,
      scrollLeft: 105 - 150,
      ...testTimelineElement(fakeTimelineEl()),
      ...testLeadPx(200),
    });
    for (let i = 0; i < 4; i++) {
      useDawStore
        .getState()
        .applyAnchoredZoom(useDawStore.getState().zoomPxPerSec * ZOOM_STEP);
    }
    const s = useDawStore.getState();
    expect((s.scrollLeft + 150) / s.zoomPxPerSec).toBeCloseTo(105, 9);
  });

  it("keeps a playhead at time 0 beside the headers through command zoom", () => {
    useDawStore.setState({
      project: { timeline_duration_sec: 3600 } as never,
      zoomPxPerSec: 10,
      playheadSec: 0,
      scrollLeft: 0,
      ...testTimelineElement(fakeTimelineEl()),
      ...testLeadPx(200),
    });
    useDawStore.getState().applyAnchoredZoom(20);
    expect(useDawStore.getState().scrollLeft).toBe(0);
    useDawStore.getState().applyAnchoredZoom(5);
    expect(useDawStore.getState().scrollLeft).toBe(0);
  });

  it("keeps pinch zoom within the session on a padded view (#388)", () => {
    // Pinching out near the end must not scroll past the session end.
    useDawStore.setState({
      project: { timeline_duration_sec: 60 } as never,
      zoomPxPerSec: 10,
      scrollLeft: 50 * 10 - 200,
      ...testTimelineElement(fakeTimelineEl()),
      ...testLeadPx(200),
    });
    useDawStore.getState().applyAnchoredZoom(2.5, 100);
    const s = useDawStore.getState();
    expect(s.scrollLeft).toBeLessThanOrEqual(60 * s.zoomPxPerSec);
  });

  it("fits from time 0 with the playhead at its place, fixed playhead or not (#385, #1707)", () => {
    useDawStore.setState({
      project: { timeline_duration_sec: 60 } as never,
      playheadSec: 15,
      zoomPxPerSec: 40,
      scrollLeft: 0,
      ...testLeadPx(0),
    });
    useDawStore.getState().fitToWindow(300);
    expect(useDawStore.getState().scrollLeft).toBe(0);

    useDawStore.setState({ ...testLeadPx(150), scrollLeft: 90 });
    useDawStore.getState().fitToWindow(300);
    const s = useDawStore.getState();
    expect(s.scrollLeft).toBe(0);
    expect(s.userZoomed).toBe(false);
  });

  it("anchors keyboard zoom at last noted pointer X when set", () => {
    const el = fakeTimelineEl({ left: 100 });

    noteZoomPointerClientX(250); // 150px into the viewport
    useDawStore.setState({
      playheadSec: 59,
      project: { timeline_duration_sec: 60 } as never,
      zoomPxPerSec: 10,
      scrollLeft: 50,
      userZoomed: false,
      ...testTimelineElement(el),
    });

    const anchorSec = (250 - 100 + 50) / 10;
    useDawStore.getState().applyAnchoredZoom(10 * ZOOM_STEP);
    const s = useDawStore.getState();
    expect((250 - 100 + s.scrollLeft) / s.zoomPxPerSec).toBeCloseTo(
      anchorSec,
      5,
    );
  });

  it("anchors off-center clientX rather than viewport middle", () => {
    const el = fakeTimelineEl();

    useDawStore.setState({
      project: { timeline_duration_sec: 60 } as never,
      zoomPxPerSec: 10,
      scrollLeft: 0,
      userZoomed: false,
      ...testTimelineElement(el),
    });

    const leftX = 50;
    const centerX = 200;
    useDawStore.getState().applyAnchoredZoom(20, leftX);
    const leftScroll = useDawStore.getState().scrollLeft;

    useDawStore.setState({ zoomPxPerSec: 10, scrollLeft: 0 });
    useDawStore.getState().applyAnchoredZoom(20, centerX);
    const centerScroll = useDawStore.getState().scrollLeft;

    expect(leftScroll).not.toBeCloseTo(centerScroll, 0);
    expect(leftScroll).toBeLessThan(centerScroll);
  });

  it("ignores sticky track-header width for fit measure and zoom origin", () => {
    const el = fakeTimelineEl({ left: 40, clientWidth: 580, headerWidth: 180 });

    useDawStore.setState({
      project: { timeline_duration_sec: 60 } as never,
      zoomPxPerSec: 10,
      scrollLeft: 0,
      userZoomed: false,
      ...testTimelineElement(el),
    });

    expect(useDawStore.getState().measureTimelineViewport()).toBe(400);

    const clientX = 40 + 180 + 100; // 100px into the time column
    const before = useDawStore.getState().zoomPxPerSec;
    const anchorSec = (clientX - (40 + 180) + 0) / before;
    useDawStore.getState().applyAnchoredZoom(before * ZOOM_STEP, clientX);
    const s = useDawStore.getState();
    expect((clientX - (40 + 180) + s.scrollLeft) / s.zoomPxPerSec).toBeCloseTo(
      anchorSec,
      5,
    );
  });

  it("stops zooming in at the session-aware ceiling", () => {
    const zoomIn = (times: number) => {
      for (let i = 0; i < times; i++) {
        useDawStore
          .getState()
          .applyAnchoredZoom(
            useDawStore.getState().zoomPxPerSec * ZOOM_STEP,
            0,
          );
      }
    };
    // A 60 s session reaches the 12,000 px/s cap.
    useDawStore.setState({
      project: { timeline_duration_sec: 60 } as never,
      zoomPxPerSec: 10,
      scrollLeft: 0,
      ...testTimelineElement(fakeTimelineEl()),
    });
    zoomIn(50);
    expect(useDawStore.getState().zoomPxPerSec).toBe(MAX_ZOOM_PX_PER_SEC);

    // An hour stops where its content would pass MAX_CONTENT_PX.
    useDawStore.setState({
      project: { timeline_duration_sec: 3600 } as never,
      zoomPxPerSec: 10,
      scrollLeft: 0,
    });
    zoomIn(50);
    const z = useDawStore.getState().zoomPxPerSec;
    expect(z).toBeCloseTo(MAX_CONTENT_PX / 3600, 6);
    expect(z * 3600).toBeLessThanOrEqual(MAX_CONTENT_PX + 1e-6);
  });

  it("clamps setZoomPxPerSec to the session ceiling", () => {
    useDawStore.setState({ project: { timeline_duration_sec: 3600 } as never });
    useDawStore.getState().setZoomPxPerSec(1e9);
    expect(useDawStore.getState().zoomPxPerSec * 3600).toBeLessThanOrEqual(
      MAX_CONTENT_PX + 1e-6,
    );
  });

  it("reclamps zoom around the view centre when the session grows", () => {
    useDawStore.setState({
      project: { timeline_duration_sec: 60 } as never,
      zoomPxPerSec: 12000,
      scrollLeft: 30 * 12000 - 200, // 30 s at the centre of 400 px
      ...testTimelineElement(fakeTimelineEl()),
      ...testLeadPx(0),
    });
    const seen: Array<[number, number]> = [];
    const unsub = useDawStore.subscribe((st) =>
      seen.push([st.project?.timeline_duration_sec ?? 0, st.zoomPxPerSec]),
    );
    useDawStore.getState().setProject({ timeline_duration_sec: 3600 } as never);
    unsub();
    expect(seen).toHaveLength(1);
    expect(seen[0]![1]).toBeLessThanOrEqual(MAX_CONTENT_PX / 3600 + 1e-9);
    const s = useDawStore.getState();
    expect(s.zoomPxPerSec).toBeCloseTo(MAX_CONTENT_PX / 3600, 6);
    expect((s.scrollLeft + 200) / s.zoomPxPerSec).toBeCloseTo(30, 9);

    // A zoom under the new ceiling is left alone.
    useDawStore.setState({ zoomPxPerSec: 10, scrollLeft: 5 });
    expect(zoomReclampPatch(useDawStore.getState(), 3600)).toEqual({});
  });

  it("uses visualViewport CSS px when no timeline element is registered", () => {
    vi.stubGlobal("visualViewport", { width: 390 });
    vi.stubGlobal("innerWidth", 1280);
    useDawStore.setState({
      ...testTimelineElement(null),
      shellBreakpoint: "phone",
    });
    expect(useDawStore.getState().measureTimelineViewport()).toBe(390);
  });

  it("anchors command zoom on a visible playhead over the last pointer (#533)", () => {
    noteZoomPointerClientX(30);
    useDawStore.setState({
      project: { timeline_duration_sec: 60 } as never,
      zoomPxPerSec: 10,
      scrollLeft: 50,
      playheadSec: 20, // x = 150 in a 400px view
      userZoomed: false,
      ...testTimelineElement(fakeTimelineEl({ left: 100 })),
      ...testLeadPx(0),
    });
    useDawStore.getState().applyAnchoredZoom(10 * ZOOM_STEP);
    const s = useDawStore.getState();
    expect(20 * s.zoomPxPerSec - s.scrollLeft).toBeCloseTo(150, 5);
  });

  it("keeps a visible playhead on screen at fit zoom (#533)", () => {
    const zoom = 400 / 1800;
    noteZoomPointerClientX(5);
    useDawStore.setState({
      project: { timeline_duration_sec: 1800 } as never,
      zoomPxPerSec: zoom,
      scrollLeft: 0,
      playheadSec: 1045,
      userZoomed: false,
      ...testTimelineElement(fakeTimelineEl()),
      ...testLeadPx(0),
    });
    useDawStore.getState().applyAnchoredZoom(zoom * ZOOM_STEP);
    useDawStore
      .getState()
      .applyAnchoredZoom(useDawStore.getState().zoomPxPerSec * ZOOM_STEP);
    const s = useDawStore.getState();
    const x = 1045 * s.zoomPxPerSec - s.scrollLeft;
    expect(x).toBeGreaterThanOrEqual(0);
    expect(x).toBeLessThanOrEqual(400);
  });

  it("falls back to the pointer when the playhead is off screen", () => {
    noteZoomPointerClientX(250);
    useDawStore.setState({
      project: { timeline_duration_sec: 60 } as never,
      zoomPxPerSec: 10,
      scrollLeft: 50,
      playheadSec: 59,
      userZoomed: false,
      ...testTimelineElement(fakeTimelineEl({ left: 100 })),
      ...testLeadPx(0),
    });
    const anchorSec = (250 - 100 + 50) / 10;
    useDawStore.getState().applyAnchoredZoom(10 * ZOOM_STEP);
    const s = useDawStore.getState();
    expect((250 - 100 + s.scrollLeft) / s.zoomPxPerSec).toBeCloseTo(
      anchorSec,
      5,
    );
  });
});

describe("setProject in fit mode", () => {
  const session = (sec: number) =>
    minimalProject({ timeline_duration_sec: sec });

  function seed(over: Partial<ReturnType<typeof useDawStore.getState>> = {}) {
    useDawStore.setState({
      ...testTimelineElement(fakeTimelineEl()),
      projectPath: "/tmp/ep",
      project: session(100),
      historyPreviewLive: null,
      followingClientId: null,
      userZoomed: false,
      timelineViewportWidth: 400,
      zoomPxPerSec: 4,
      scrollLeft: 30,
      ...over,
    });
  }

  afterEach(() => {
    useDawStore.setState({
      ...testTimelineElement(null),
      project: null,
      historyPreviewLive: null,
      followingClientId: null,
    });
  });

  it("writes a shorter session and its fit in one store write", () => {
    seed();
    const writes: [number, number, number | undefined][] = [];
    const stop = useDawStore.subscribe((s) =>
      writes.push([
        s.zoomPxPerSec,
        s.scrollLeft,
        s.project?.timeline_duration_sec,
      ]),
    );
    useDawStore.getState().setProject(session(80));
    stop();
    expect(writes).toEqual([[5, 0, 80]]);
  });

  it.each([
    ["the person zoomed", { userZoomed: true }, 80],
    ["this tab follows someone", { followingClientId: "peer" }, 80],
    ["the length is the same", {}, 100],
  ])("keeps the view when %s", (_why, over, sec) => {
    seed(over);
    useDawStore.getState().setProject(session(sec));
    const s = useDawStore.getState();
    expect([s.zoomPxPerSec, s.scrollLeft]).toEqual([4, 30]);
  });

  it("keeps the view when no timeline is shown", () => {
    seed();
    testTimelineElement(null);
    useDawStore.getState().setProject(session(80));
    expect(useDawStore.getState().zoomPxPerSec).toBe(4);
  });

  it("keeps the zoom when the same project is hydrated during a preview", () => {
    const preview = session(100);
    seed({ project: preview, historyPreviewLive: session(100) });
    useDawStore.getState().hydrate("/tmp/ep", session(80));
    expect(useDawStore.getState().zoomPxPerSec).toBe(4);
  });
});
