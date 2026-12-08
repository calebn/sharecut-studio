import { act, cleanup, render } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands, execute } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import * as laneReveal from "../commands/timelineReveal";
import { useDawStore } from "../state/dawStore";
import { handScrollRegistry } from "../state/handScrollRegistry";
import { linkedRevealRegistry } from "../state/linkedRevealRegistry";
import { timelineViewportRegistry } from "../state/timelineViewportRegistry";
import type { DawStore } from "../state/types";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import { stubRaf } from "../test/raf";
import { useFixedPlayheadScroll } from "./useFixedPlayheadScroll";
import { TimelineFollow } from "./useTimelineFollow";

const ZOOM = 10;
const VIEWPORT = 400;

const flag = () => useDawStore.getState().timelineFollowPlayhead;
const setFlag = (on: boolean) =>
  useDawStore.setState({ timelineFollowPlayhead: on });

describe("TimelineFollow", () => {
  let raf: ReturnType<typeof stubRaf>;
  let el: HTMLDivElement;
  let clientWidth: number;
  let scrollWidth: number;
  let left: number;
  let scrollTo: ReturnType<typeof vi.fn<() => void>>;
  let domWrites: number[];
  let storeWrites: number[];
  const realSetScrollLeft = useDawStore.getState().setScrollLeft;

  beforeEach(() => {
    raf = stubRaf();
    clientWidth = VIEWPORT;
    scrollWidth = 3000;
    left = 0;
    domWrites = [];
    storeWrites = [];
    el = document.createElement("div");
    Object.defineProperties(el, {
      clientWidth: { get: () => clientWidth, configurable: true },
      scrollWidth: { get: () => scrollWidth, configurable: true },
      scrollLeft: {
        configurable: true,
        get: () => left,
        set: (value: number) => {
          left = Math.max(0, Math.min(value, scrollWidth - clientWidth));
          domWrites.push(left);
        },
      },
    });
    scrollTo = vi.fn<() => void>();
    el.scrollTo = scrollTo;
    document.body.append(el);
    useDawStore
      .getState()
      .hydrate(
        "/tmp/timeline-follow.json",
        minimalProject({ timeline_duration_sec: 300 }),
      );
    useDawStore.setState({
      zoomPxPerSec: ZOOM,
      userZoomed: true,
      followingClientId: null,
      playheadSec: 0,
      scrollLeft: 0,
      isPlaying: true,
      setScrollLeft: (px: number) => {
        storeWrites.push(px);
        realSetScrollLeft(px);
      },
    });
    setFlag(true);
  });

  afterEach(() => {
    cleanup();
    useDawStore.setState({
      setScrollLeft: realSetScrollLeft,
      isPlaying: false,
      followingClientId: null,
    });
    raf.fire(0);
    el.remove();
    timelineViewportRegistry.clear();
    vi.unstubAllGlobals();
  });

  function Harness({
    sessionSec = 300,
    timeViewportPx = VIEWPORT,
    fixedPlayhead = false,
  }: {
    sessionSec?: number;
    timeViewportPx?: number;
    fixedPlayhead?: boolean;
  }) {
    const zoomPxPerSec = useDawStore((s) => s.zoomPxPerSec);
    const scroll = useFixedPlayheadScroll({
      scrollRef: { current: el },
      fixedPlayhead,
      timeViewportPx,
      sessionSec,
      zoomPxPerSec,
      followingClientId: null,
    });
    useLayoutEffect(() => {
      el.addEventListener("scroll", scroll.onScroll);
      return () => el.removeEventListener("scroll", scroll.onScroll);
    }, [scroll.onScroll]);
    return <TimelineFollow binding={scroll.binding} sessionSec={sessionSec} />;
  }

  const tick = (sec: number) =>
    act(() => useDawStore.getState().setPlayheadSec(sec, "playback"));
  const seek = (sec: number) =>
    act(() => useDawStore.getState().setPlayheadSec(sec));
  const scrollEvent = () =>
    act(() => {
      el.dispatchEvent(new Event("scroll"));
    });

  it("pages the view when a playing playhead reaches the right margin", () => {
    render(<Harness />);
    tick(30);
    tick(36);
    expect(el.scrollLeft).toBe(0);
    tick(37);
    expect(el.scrollLeft).toBe(310);
    expect(useDawStore.getState().scrollLeft).toBe(310);
    expect(useDawStore.getState().playheadSec * ZOOM - el.scrollLeft).toBe(60);
    expect(flag()).toBe(true);
  });

  it("pages back when the playhead is left of the view", () => {
    left = 1000;
    useDawStore.setState({ scrollLeft: 1000, playheadSec: 120 });
    render(<Harness />);
    tick(20);
    expect(el.scrollLeft).toBe(140);
    expect(useDawStore.getState().scrollLeft).toBe(140);
  });

  it("does not write scroll while the playhead is inside the margin", () => {
    render(<Harness />);
    for (let i = 1; i <= 60; i += 1) tick(i / 20);
    expect(domWrites).toEqual([]);
    expect(storeWrites).toEqual([]);
  });

  it("clamps at the content end and makes no further writes or store updates on later ticks", () => {
    scrollWidth = 600;
    render(<Harness sessionSec={60} />);
    tick(50);
    expect(el.scrollLeft).toBe(200);
    for (let i = 0; i < 60; i += 1) tick(55 + i / 12);
    expect(domWrites).toEqual([200]);
    expect(storeWrites).toEqual([200]);
  });

  it("a seek during playback reveals an off-screen playhead centered and keeps the flag on", () => {
    render(<Harness />);
    seek(100);
    expect(el.scrollLeft).toBe(800);
    expect(useDawStore.getState().scrollLeft).toBe(800);
    expect(flag()).toBe(true);
  });

  it("a seek that lands in view leaves the view alone", () => {
    render(<Harness />);
    seek(20);
    expect(domWrites).toEqual([]);
  });

  it("a seek reveals the playhead but does not re-arm a suspended follow", () => {
    render(<Harness />);
    setFlag(false);
    seek(100);
    expect(el.scrollLeft).toBe(800);
    expect(flag()).toBe(false);
  });

  it("an audition stop's seek back to its start reveals the playhead before pausing", () => {
    left = 800;
    useDawStore.setState({ scrollLeft: 800, playheadSec: 100 });
    render(<Harness />);
    act(() => {
      useDawStore.getState().setPlayheadSec(5);
      useDawStore.getState().setIsPlaying(false);
    });
    expect(el.scrollLeft).toBe(0);
  });

  it("a seek while paused with the follow off does not move the view", () => {
    useDawStore.setState({ isPlaying: false });
    render(<Harness />);
    setFlag(false);
    seek(100);
    expect(domWrites).toEqual([]);
    expect(storeWrites).toEqual([]);
  });

  it("a seek while paused with the follow on reveals an off-screen playhead and keeps the flag", () => {
    useDawStore.setState({ isPlaying: false });
    render(<Harness />);
    seek(100);
    expect(el.scrollLeft).toBe(800);
    expect(flag()).toBe(true);
    domWrites.length = 0;
    seek(101);
    expect(domWrites).toEqual([]);
  });

  it("Play start re-arms the flag and centers an off-screen playhead, and leaves a visible one", () => {
    useDawStore.setState({ isPlaying: false, playheadSec: 100 });
    setFlag(false);
    render(<Harness />);
    act(() => useDawStore.getState().setIsPlaying(true));
    expect(flag()).toBe(true);
    expect(el.scrollLeft).toBe(800);

    act(() => useDawStore.getState().setIsPlaying(false));
    useDawStore.setState({ playheadSec: 85 });
    setFlag(false);
    domWrites.length = 0;
    act(() => useDawStore.getState().setIsPlaying(true));
    expect(flag()).toBe(true);
    expect(domWrites).toEqual([]);
  });

  it("does not re-arm local follow when playback starts during Presence Follow", () => {
    render(<Harness />);
    act(() =>
      useDawStore.setState({
        isPlaying: false,
        playheadSec: 100,
        followingClientId: "leader",
        timelineFollowPlayhead: false,
      }),
    );
    act(() => useDawStore.getState().setIsPlaying(true));
    expect(flag()).toBe(false);
    expect(domWrites).toEqual([]);

    act(() => {
      useDawStore.setState({ isPlaying: false, followingClientId: null });
      useDawStore.getState().setIsPlaying(true);
    });
    expect(flag()).toBe(true);
    expect(el.scrollLeft).toBe(800);
  });

  it("does not page while the follow is suspended", () => {
    render(<Harness />);
    setFlag(false);
    tick(50);
    tick(80);
    expect(domWrites).toEqual([]);
    expect(storeWrites).toEqual([]);
  });

  it("our own page write and its late echo do not clear the flag", () => {
    render(<Harness />);
    tick(37);
    expect(el.scrollLeft).toBe(310);
    scrollEvent();
    expect(flag()).toBe(true);
    act(() => raf.fire(0));
    scrollEvent();
    expect(flag()).toBe(true);
  });

  it("suspends for a different scroll before the page-write frame clears", () => {
    render(<Harness />);
    tick(37);
    expect(el.scrollLeft).toBe(310);
    el.scrollLeft = 100;
    scrollEvent();
    expect(flag()).toBe(false);
    expect(useDawStore.getState().scrollLeft).toBe(100);
    tick(85);
    expect(el.scrollLeft).toBe(100);
  });

  it("a browser clamp after a resize does not clear the flag", () => {
    left = 2600;
    useDawStore.setState({ scrollLeft: 2600, playheadSec: 270 });
    const view = render(<Harness />);
    act(() => raf.fire(0));
    clientWidth = 600;
    left = Math.min(left, scrollWidth - clientWidth);
    expect(left).toBe(2400);
    view.rerender(<Harness timeViewportPx={600} />);
    scrollEvent();
    expect(flag()).toBe(true);
    el.scrollLeft = 2300;
    scrollEvent();
    expect(flag()).toBe(false);
  });

  it("a browser clamp that lands a fraction of a pixel off does not clear the flag", () => {
    left = 2600;
    useDawStore.setState({ scrollLeft: 2600, playheadSec: 270 });
    const view = render(<Harness />);
    act(() => raf.fire(0));
    clientWidth = 600;
    scrollWidth = 3000.3;
    left = 2400.2;
    view.rerender(<Harness timeViewportPx={600} />);
    scrollEvent();
    expect(flag()).toBe(true);
  });

  it("is inert with a fixed playhead", () => {
    render(<Harness fixedPlayhead />);
    tick(50);
    seek(100);
    expect(domWrites).toEqual([]);
    expect(storeWrites).toEqual([]);
  });

  it("is inert while following another person", () => {
    useDawStore.setState({ followingClientId: "leader" });
    render(<Harness />);
    tick(50);
    seek(100);
    expect(domWrites).toEqual([]);
    expect(storeWrites).toEqual([]);
  });

  it("writes instantly through the scroll offset, never a smooth scrollTo", () => {
    render(<Harness />);
    tick(37);
    seek(150);
    expect(domWrites).toEqual([310, 1300]);
    expect(scrollTo).not.toHaveBeenCalled();
  });

  it("pages to the new zoom's canvas, not the last committed one", () => {
    left = 2000;
    useDawStore.setState({ scrollLeft: 2000, playheadSec: 230 });
    render(<Harness />);
    scrollWidth = 6000;
    act(() => useDawStore.setState({ zoomPxPerSec: 20 }));
    expect(domWrites).toEqual([4540]);
  });

  it("a timeline that mounts follows again, whatever an earlier one left behind", () => {
    setFlag(false);
    render(<Harness />);
    expect(flag()).toBe(true);
  });
});

describe("TimelineFollow linked reveal", () => {
  let raf: ReturnType<typeof stubRaf>;
  let el: HTMLDivElement;
  let left: number;
  let width: number;
  let domWrites: number[];
  const script = { shownOn: ["script"] } as const;

  beforeEach(() => {
    vi.useFakeTimers({
      toFake: ["setTimeout", "clearTimeout", "performance", "Date"],
    });
    raf = stubRaf();
    left = 0;
    width = VIEWPORT;
    domWrites = [];
    el = document.createElement("div");
    Object.defineProperties(el, {
      clientWidth: { get: () => width, configurable: true },
      scrollWidth: { get: () => 3000, configurable: true },
      scrollLeft: {
        configurable: true,
        get: () => left,
        set: (value: number) => {
          left = Math.max(0, Math.min(value, 3000 - VIEWPORT));
          domWrites.push(left);
        },
      },
    });
    el.scrollTo = vi.fn<() => void>();
    document.body.append(el);
    const far = clipRow({
      id: "far",
      track_id: "host",
      source_id: null,
      source_start: 100,
      source_end: 104,
      timeline_start: 100,
      timeline_end: 104,
    });
    const near = clipRow({
      id: "near",
      track_id: "host",
      source_id: null,
      source_start: 5,
      source_end: 9,
      timeline_start: 5,
      timeline_end: 9,
    });
    useDawStore.getState().hydrate(
      "/tmp/linked-follow.json",
      minimalProject({
        timeline_duration_sec: 300,
        tracks: [sampleTrack({ id: "host" })],
        clips: { tracks: { host: [far, near] }, clip_count: 2 },
      }),
    );
    useDawStore.setState({
      stage: "edit",
      zoomPxPerSec: ZOOM,
      userZoomed: true,
      followingClientId: null,
      playheadSec: 0,
      scrollLeft: 0,
      isPlaying: false,
      selection: null,
      linkedReveal: null,
    });
    setFlag(true);
    linkedRevealRegistry.reset();
    handScrollRegistry.clear();
  });

  afterEach(() => {
    cleanup();
    useDawStore.setState({ isPlaying: false, followingClientId: null });
    raf.fire(0);
    el.remove();
    timelineViewportRegistry.clear();
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  function Harness({
    fixedPlayhead = false,
    timeViewportPx = VIEWPORT,
  }: {
    fixedPlayhead?: boolean;
    timeViewportPx?: number;
  }) {
    const zoomPxPerSec = useDawStore((s) => s.zoomPxPerSec);
    const scroll = useFixedPlayheadScroll({
      scrollRef: { current: el },
      fixedPlayhead,
      timeViewportPx,
      sessionSec: 300,
      zoomPxPerSec,
      followingClientId: null,
    });
    useLayoutEffect(() => {
      el.addEventListener("scroll", scroll.onScroll);
      return () => el.removeEventListener("scroll", scroll.onScroll);
    }, [scroll.onScroll]);
    return <TimelineFollow binding={scroll.binding} sessionSec={300} />;
  }

  const selectFar = (reveal: Parameters<DawStore["selectClip"]>[3] = script) =>
    act(() => useDawStore.getState().selectClip("far", "host", {}, reveal));
  const scrollEvent = () =>
    act(() => {
      el.dispatchEvent(new Event("scroll"));
    });

  it("centres a far selection made on the Script while paused and leaves zoom and both pins alone", () => {
    useDawStore.setState({ transcriptFollowPlayhead: true });
    render(<Harness />);
    selectFar();
    expect(el.scrollLeft).toBe(820);
    expect(useDawStore.getState().scrollLeft).toBe(820);
    expect(useDawStore.getState().zoomPxPerSec).toBe(ZOOM);
    expect(flag()).toBe(true);
    expect(useDawStore.getState().transcriptFollowPlayhead).toBe(true);
    expect(el.scrollTo).not.toHaveBeenCalled();
  });

  it("brings a selection left of the view back to its own margin", () => {
    left = 100;
    useDawStore.setState({ scrollLeft: 100 });
    render(<Harness />);
    act(() => useDawStore.getState().selectClip("near", "host", {}, script));
    expect(el.scrollLeft).toBe(18);
  });

  it("writes nothing for a request the timeline made itself", () => {
    render(<Harness />);
    selectFar({ shownOn: ["timeline"] });
    expect(domWrites).toEqual([]);
  });

  it("writes nothing for an untagged selection", () => {
    render(<Harness />);
    selectFar(null);
    expect(domWrites).toEqual([]);
  });

  it("drops the request while playing with the pin on", () => {
    useDawStore.setState({ isPlaying: true });
    render(<Harness />);
    selectFar();
    expect(domWrites).toEqual([]);
  });

  it("reveals while playing with the pin off", () => {
    useDawStore.setState({ isPlaying: true });
    render(<Harness />);
    setFlag(false);
    selectFar();
    expect(el.scrollLeft).toBe(820);
    expect(flag()).toBe(false);
  });

  it("reveals while paused with the pin off and leaves the pin off", () => {
    render(<Harness />);
    setFlag(false);
    selectFar();
    expect(el.scrollLeft).toBe(820);
    expect(flag()).toBe(false);
  });

  it("does nothing while following another person", () => {
    useDawStore.setState({ followingClientId: "leader" });
    render(<Harness />);
    selectFar();
    expect(domWrites).toEqual([]);
  });

  it("drops a request made 300 ms after a hand scroll and does not defer it", () => {
    render(<Harness />);
    handScrollRegistry.mark("timeline");
    vi.advanceTimersByTime(300);
    selectFar();
    expect(domWrites).toEqual([]);
    vi.advanceTimersByTime(2000);
    act(() => useDawStore.setState({ scrollLeft: 0 }));
    scrollEvent();
    expect(domWrites).toEqual([]);
  });

  it("reveals once the hand scroll window has passed", () => {
    render(<Harness />);
    handScrollRegistry.mark("timeline");
    vi.advanceTimersByTime(1000);
    selectFar();
    expect(el.scrollLeft).toBe(820);
  });

  it("ignores a recent hand scroll when the request is forced", () => {
    render(<Harness />);
    handScrollRegistry.mark("timeline");
    vi.advanceTimersByTime(300);
    selectFar({ shownOn: [], force: true });
    expect(el.scrollLeft).toBe(820);
  });

  it("does not scroll the lanes of a fixed playhead", () => {
    render(<Harness fixedPlayhead />);
    selectFar();
    expect(domWrites).toEqual([]);
  });

  it("treats the next scroll event as an echo and does not mark a hand scroll", () => {
    render(<Harness />);
    selectFar();
    scrollEvent();
    act(() => raf.fire(0));
    scrollEvent();
    expect(flag()).toBe(true);
    expect(handScrollRegistry.recent("timeline", performance.now())).toBe(
      false,
    );
  });

  it("marks a different scroll as a hand scroll", () => {
    render(<Harness />);
    el.scrollLeft = 333;
    scrollEvent();
    expect(handScrollRegistry.recent("timeline", performance.now())).toBe(true);
  });

  it("runs the executor for no playback tick", () => {
    render(<Harness />);
    selectFar();
    const take = vi.spyOn(linkedRevealRegistry, "take");
    act(() => {
      for (let sec = 1; sec <= 100; sec += 1) {
        useDawStore.getState().setPlayheadSec(sec / 10, "playback");
      }
    });
    expect(take).not.toHaveBeenCalled();
  });

  it("consumes a request once across a remount", () => {
    const view = render(<Harness />);
    selectFar();
    expect(domWrites).toEqual([820]);
    view.unmount();
    left = 0;
    domWrites.length = 0;
    render(<Harness />);
    expect(domWrites).toEqual([]);
  });

  it("reveals a request that was made before the timeline mounted", () => {
    selectFar();
    render(<Harness />);
    expect(el.scrollLeft).toBe(820);
  });

  it("drops a request whose selection has since changed or whose stage is not Edit", () => {
    selectFar();
    useDawStore.getState().selectClip("near", "host", {}, null);
    render(<Harness />);
    expect(domWrites).toEqual([]);
    cleanup();
    linkedRevealRegistry.reset();
    useDawStore.setState({ stage: "deliver" });
    selectFar();
    useDawStore.setState({ stage: "edit" });
    render(<Harness />);
    expect(domWrites).toEqual([]);
  });

  it("reveals the lane of the selected track once", () => {
    const spy = vi.spyOn(laneReveal, "revealLane").mockImplementation(() => {});
    render(<Harness />);
    selectFar();
    expect(spy).toHaveBeenCalledTimes(1);
    expect(spy).toHaveBeenCalledWith("host", expect.any(Function));
  });

  it("makes no scroll write for a track selection and reveals its lane", () => {
    const spy = vi.spyOn(laneReveal, "revealLane").mockImplementation(() => {});
    render(<Harness />);
    act(() =>
      useDawStore.getState().toggleTrackSelected("host", false, script),
    );
    expect(domWrites).toEqual([]);
    expect(spy).toHaveBeenCalledWith("host", expect.any(Function));
  });

  describe("a timeline that is not drawn yet", () => {
    it("keeps a request pending and consumes it once when the viewport is measured", () => {
      width = 0;
      const view = render(<Harness timeViewportPx={0} />);
      setFlag(false);
      selectFar();
      expect(domWrites).toEqual([]);
      width = VIEWPORT;
      view.rerender(<Harness timeViewportPx={VIEWPORT} />);
      expect(domWrites).toEqual([820]);
      view.rerender(<Harness timeViewportPx={VIEWPORT} />);
      act(() => useDawStore.getState().setPlayheadSec(6));
      expect(domWrites).toEqual([820]);
    });

    it("waits through a hidden column that keeps its old measurement and reveals when it is shown", () => {
      useDawStore.setState({ scriptFocus: true });
      width = 0;
      render(<Harness />);
      selectFar();
      expect(domWrites).toEqual([]);
      width = VIEWPORT;
      act(() => useDawStore.setState({ scriptFocus: false }));
      expect(domWrites).toEqual([820]);
      act(() => useDawStore.setState({ scriptFocus: true }));
      act(() => useDawStore.setState({ scriptFocus: false }));
      expect(domWrites).toEqual([820]);
    });

    it("does not consume a request for an element that left the page", () => {
      render(<Harness />);
      el.remove();
      selectFar();
      expect(domWrites).toEqual([]);
      document.body.append(el);
      act(() => useDawStore.setState({ scriptFocus: true }));
      expect(domWrites).toEqual([820]);
    });
  });

  describe("a playhead request and a seek on a selection that has no time", () => {
    it("centres the playhead for a playhead request, not the selection", () => {
      useDawStore.setState({ selection: null });
      render(<Harness />);
      act(() => useDawStore.getState().setPlayheadSec(200, "seek", script));
      expect(el.scrollLeft).toBe(1800);
    });

    it("centres the seek a track selection request carries and reveals its lane", () => {
      const spy = vi
        .spyOn(laneReveal, "revealLane")
        .mockImplementation(() => {});
      width = 0;
      const view = render(<Harness timeViewportPx={0} />);
      act(() => {
        useDawStore.getState().toggleTrackSelected("host", false, script);
        useDawStore.setState((s) => ({
          linkedReveal: s.linkedReveal && { ...s.linkedReveal, seekSec: 100 },
        }));
      });
      expect(domWrites).toEqual([]);
      width = VIEWPORT;
      view.rerender(<Harness timeViewportPx={VIEWPORT} />);
      expect(el.scrollLeft).toBe(800);
      expect(spy).toHaveBeenCalledWith("host", expect.any(Function));
    });

    it("retires a request that could not be drawn once a null seek moves the playhead elsewhere", () => {
      width = 0;
      const view = render(<Harness timeViewportPx={0} />);
      setFlag(false);
      selectFar();
      act(() => useDawStore.getState().setPlayheadSec(5));
      expect(
        linkedRevealRegistry.owed(
          "timeline",
          useDawStore.getState(),
          performance.now(),
        ),
      ).toBe(false);
      width = VIEWPORT;
      view.rerender(<Harness timeViewportPx={VIEWPORT} />);
      expect(domWrites).toEqual([]);
    });
  });

  describe("a Script range extended past the right edge", () => {
    it("nudges the timeline so the moved end stays at the margin, once per step", async () => {
      clearRegisteredCommands();
      registerDawCommands();
      useDawStore.setState({
        project: minimalProject({
          timeline_duration_sec: 300,
          tracks: [sampleTrack({ id: "host" })],
          transcript: {
            utterances: [
              {
                track_id: "host",
                speaker: "Host",
                start: 0,
                end: 60,
                text: "words",
                words: Array.from({ length: 60 }, (_, i) => ({
                  text: `w${i}`,
                  start: i,
                  end: i + 0.4,
                  word_index: i,
                })),
              },
            ],
          },
        }),
        selection: {
          kind: "transcriptRange",
          trackId: "host",
          startWordIndex: 30,
          endWordIndex: 35,
        },
      });
      render(<Harness />);
      const extend = () =>
        act(async () => {
          await execute("transcript.extendRange", {
            edge: "end",
            by: 1,
            reveal: script,
          });
        });
      await extend();
      expect(domWrites).toEqual([]);
      await extend();
      expect(domWrites).toEqual([6]);
      await extend();
      expect(domWrites).toEqual([6, 16]);
    });
  });

  describe("a lane scrolled into view", () => {
    it("is written through the binding, so the scroll event is an echo and the pin and hand scroll stay", () => {
      el.classList.add("timeline-scroll");
      const lane = document.createElement("div");
      lane.className = "lane-row";
      lane.dataset.trackId = "host";
      el.append(lane);
      const rect = (top: number, bottom: number) =>
        ({ top, bottom, left: 0, right: 0, width: 0, height: 0 }) as DOMRect;
      el.getBoundingClientRect = () => rect(0, 100);
      lane.getBoundingClientRect = () => rect(150, 250);
      let top = 0;
      Object.defineProperty(el, "scrollTop", {
        configurable: true,
        get: () => top,
        set: (value: number) => {
          top = value;
        },
      });
      useDawStore.setState({ scrollLeft: 900 });
      left = 0;
      render(<Harness />);
      act(() => useDawStore.setState({ timelineFollowPlayhead: true }));
      selectFar();
      expect(top).toBe(150);
      expect(domWrites).toEqual([]);
      scrollEvent();
      expect(flag()).toBe(true);
      expect(handScrollRegistry.recent("timeline", performance.now())).toBe(
        false,
      );
    });
  });

  describe("a playing phone", () => {
    it("does not seek to the selection with the pin off either", async () => {
      clearRegisteredCommands();
      registerDawCommands();
      useDawStore.setState({ isPlaying: true });
      setFlag(false);
      selectFar();
      await act(async () => {
        render(<Harness fixedPlayhead />);
      });
      expect(useDawStore.getState().playheadSec).toBe(0);
    });
  });

  describe("on the phone", () => {
    beforeEach(() => {
      clearRegisteredCommands();
      registerDawCommands();
    });

    it("seeks once to the start of a pending selection the lanes now show, with no new request", async () => {
      selectFar();
      const request = useDawStore.getState().linkedReveal;
      const seeks = useDawStore.getState().playheadSeekRevision;
      await act(async () => {
        render(<Harness fixedPlayhead />);
      });
      expect(useDawStore.getState().playheadSec).toBe(100);
      expect(useDawStore.getState().playheadSeekRevision).toBe(seeks + 1);
      expect(useDawStore.getState().linkedReveal).toBe(request);
      act(() => useDawStore.setState({ scrollLeft: 0 }));
      expect(useDawStore.getState().playheadSeekRevision).toBe(seeks + 1);
    });

    it("does not pull the playhead back to a selection the person has since listened past", async () => {
      useDawStore.setState({ playheadSec: 100 });
      selectFar();
      act(() => {
        useDawStore.getState().setIsPlaying(true);
        useDawStore.getState().setPlayheadSec(250, "playback");
        useDawStore.getState().setIsPlaying(false);
      });
      await act(async () => {
        render(<Harness fixedPlayhead />);
      });
      expect(useDawStore.getState().playheadSec).toBe(250);
    });

    it("does not pull the playhead back to a selection after a seek elsewhere", async () => {
      selectFar();
      await act(async () => {
        await execute("transport.seek", { sec: 250, reveal: null });
      });
      await act(async () => {
        render(<Harness fixedPlayhead />);
      });
      expect(useDawStore.getState().playheadSec).toBe(250);
    });

    it("does not seek while playing", async () => {
      useDawStore.setState({ isPlaying: true });
      selectFar();
      await act(async () => {
        render(<Harness fixedPlayhead />);
      });
      expect(useDawStore.getState().playheadSec).toBe(0);
    });

    it("does not seek when the selection is already under the fixed playhead", async () => {
      useDawStore.setState({ playheadSec: 101 });
      selectFar();
      const seeks = useDawStore.getState().playheadSeekRevision;
      await act(async () => {
        render(<Harness fixedPlayhead />);
      });
      expect(useDawStore.getState().playheadSeekRevision).toBe(seeks);
    });

    it("does not seek for a request the lanes made themselves or while following", async () => {
      selectFar({ shownOn: ["timeline"] });
      await act(async () => {
        render(<Harness fixedPlayhead />);
      });
      expect(useDawStore.getState().playheadSec).toBe(0);
      cleanup();
      linkedRevealRegistry.reset();
      useDawStore.setState({ followingClientId: "leader" });
      selectFar();
      await act(async () => {
        render(<Harness fixedPlayhead />);
      });
      expect(useDawStore.getState().playheadSec).toBe(0);
    });
  });
});
