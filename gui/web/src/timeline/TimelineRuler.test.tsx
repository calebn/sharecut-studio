import { act, fireEvent, render, screen } from "@testing-library/react";
import { Profiler } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { makeRangeTarget } from "../edit/rangeSelection";
import { useDawKeymapListener } from "../keymap/listener";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { TimelineRuler } from "./TimelineRuler";

const sliderName = { name: "Timeline position" };

function Ruler({
  sessionSec = 9,
  zoomPxPerSec = 40,
  canvasWidthPx = sessionSec * zoomPxPerSec,
  viewportPx = 360,
  fixedPlayhead = false,
  onSeek = vi.fn(),
  onFit = vi.fn(),
}: Partial<React.ComponentProps<typeof TimelineRuler>>) {
  return (
    <TimelineRuler
      canvasWidthPx={canvasWidthPx}
      viewportPx={viewportPx}
      sessionSec={sessionSec}
      zoomPxPerSec={zoomPxPerSec}
      fixedPlayhead={fixedPlayhead}
      onSeek={onSeek}
      onFit={onFit}
    />
  );
}

const ticks = (container: HTMLElement) => [
  ...container.querySelectorAll<HTMLElement>(".sys-ruler-tick"),
];

afterEach(() => {
  vi.useRealTimers();
  useDawStore.setState({
    rulerCovered: new Set(),
    scrollLeft: 0,
    playheadSec: 0,
    isPlaying: false,
    zoomPxPerSec: 40,
  });
});

describe("TimelineRuler", () => {
  const windowLeft = (container: HTMLElement) =>
    Number.parseFloat(
      container.querySelector<HTMLElement>(".timeline-ruler-window")?.style
        .insetInlineStart ?? "NaN",
    );

  it("draws a chunk of the canvas around the viewport, each tick at its canvas x", () => {
    // 60 s at 12,000 px/s: 720k px of canvas, 10 ms ticks 120 px apart.
    useDawStore.setState({ scrollLeft: 250_000 });
    const { container } = render(
      <Ruler
        sessionSec={60}
        zoomPxPerSec={12_000}
        canvasWidthPx={720_000}
        viewportPx={1200}
      />,
    );
    // The chunk is one viewport (1200 px): scroll 250,000 is in the chunk from 249,600, and the window starts a viewport before it.
    expect(windowLeft(container)).toBe(248_400);
    expect(
      container
        .querySelector<HTMLElement>(".sys-ruler")
        ?.style.getPropertyValue("--sys-ruler-width"),
    ).toBe("4800px");
    const shown = ticks(container).filter((tick) => tick.textContent);
    expect(shown.length).toBeGreaterThan(0);
    expect(shown.length).toBeLessThanOrEqual(Math.ceil((4800 + 64) / 64) + 1);
    for (const tick of shown) {
      expect(tick.textContent).toMatch(/^\d+:\d{2}\.\d{2}$/);
      const x = Number.parseFloat(tick.style.getPropertyValue("--sys-ruler-x"));
      const canvasX = windowLeft(container) + x;
      expect(canvasX).toBeGreaterThanOrEqual(248_400 - 64);
      expect(canvasX).toBeLessThanOrEqual(253_200 + 1e-6);
      // The label names the time its canvas x is (to the label's precision), and the tick sits on the step grid.
      const [minutes, secs] = (tick.textContent ?? "0:0").split(":");
      const seconds = Number(minutes) * 60 + Number(secs);
      expect(Math.abs(canvasX - seconds * 12_000)).toBeLessThanOrEqual(60);
      expect(Math.abs(canvasX / 120 - Math.round(canvasX / 120))).toBeLessThan(
        1e-6,
      );
    }
    expect(screen.getByRole("slider", sliderName)).toHaveAttribute(
      "aria-valuetext",
      "0:00.00",
    );
    act(() => useDawStore.setState({ scrollLeft: 500_000 }));
    const moved = ticks(container).filter((tick) => tick.textContent);
    expect(moved[0]?.textContent).not.toBe(shown[0]?.textContent);
  });

  it("re-renders only when the scroll crosses into another chunk, not on every scroll frame", () => {
    useDawStore.setState({ scrollLeft: 3_000 });
    let commits = 0;
    const { container } = render(
      <Profiler id="ruler" onRender={() => commits++}>
        <Ruler
          sessionSec={60}
          zoomPxPerSec={12_000}
          canvasWidthPx={720_000}
          viewportPx={1200}
        />
      </Profiler>,
    );
    const first = commits;
    const left = windowLeft(container);
    for (let scrollLeft = 3_001; scrollLeft < 3_590; scrollLeft += 7) {
      act(() => useDawStore.setState({ scrollLeft }));
    }
    expect(commits).toBe(first);
    expect(windowLeft(container)).toBe(left);
    // The chunk is one viewport (1200 px): 3,000 is in the chunk from 2,400, and 3,700 in the one from 3,600.
    act(() => useDawStore.setState({ scrollLeft: 3_700 }));
    expect(commits).toBe(first + 1);
    expect(windowLeft(container)).toBe(left + 1200);
  });

  it("covers the visible row after a jump of up to one viewport in a single update, either way", () => {
    const viewportPx = 1200;
    const { container } = render(
      <Ruler
        sessionSec={60}
        zoomPxPerSec={12_000}
        canvasWidthPx={720_000}
        viewportPx={viewportPx}
      />,
    );
    const covered = (from: number, to: number) => {
      const left = windowLeft(container);
      const width = Number.parseFloat(
        container
          .querySelector<HTMLElement>(".sys-ruler")
          ?.style.getPropertyValue("--sys-ruler-width") ?? "NaN",
      );
      return left <= from && left + width >= to;
    };
    // The start, middle and last px of a chunk: the worst cases for the margin ahead.
    for (const scroll of [250_800, 251_000, 251_399]) {
      for (const jump of [viewportPx, -viewportPx]) {
        act(() => useDawStore.setState({ scrollLeft: scroll }));
        // Before the host sees the jump, the window drawn for `scroll` already covers where it lands.
        const target = scroll + jump;
        expect(covered(target, target + viewportPx)).toBe(true);
        act(() => useDawStore.setState({ scrollLeft: target }));
        expect(covered(target, target + viewportPx)).toBe(true);
      }
    }
  });

  it("holds the window inside the canvas, even when the scroll runs past it", () => {
    useDawStore.setState({ scrollLeft: 5_000 });
    const { container } = render(
      <Ruler sessionSec={9} zoomPxPerSec={40} viewportPx={200} />,
    );
    // 360 px of canvas, 200 px viewport: the last chunk shows 4 s to the end.
    const labels = ticks(container).map((tick) => tick.textContent);
    expect(windowLeft(container)).toBeGreaterThanOrEqual(0);
    expect(labels).toContain("0:08");
    // Before time 0 (a phone's lead pad) it starts at 0.
    act(() => useDawStore.setState({ scrollLeft: -300 }));
    expect(windowLeft(container)).toBe(0);
    expect(ticks(container).map((tick) => tick.textContent)).toContain("0:00");
  });

  it("is a few viewports wide, and never wider than the canvas", () => {
    const { container, rerender } = render(
      <Ruler viewportPx={200} canvasWidthPx={2000} sessionSec={50} />,
    );
    const ruler = () => container.querySelector<HTMLElement>(".sys-ruler");
    expect(ruler()?.style.getPropertyValue("--sys-ruler-width")).toBe("600px");
    rerender(<Ruler viewportPx={900} canvasWidthPx={360} />);
    expect(ruler()?.style.getPropertyValue("--sys-ruler-width")).toBe("360px");
  });

  it("reads its value from the store, in quarter seconds while playing", () => {
    useDawStore.setState({ playheadSec: 3.3, isPlaying: false });
    render(<Ruler />);
    const slider = screen.getByRole("slider", sliderName);
    expect(slider).toHaveAttribute("aria-valuenow", "3.3");
    act(() => useDawStore.setState({ isPlaying: true, playheadSec: 3.6 }));
    expect(slider).toHaveAttribute("aria-valuenow", "3.5");
    act(() => useDawStore.setState({ playheadSec: 3.7 }));
    expect(slider).toHaveAttribute("aria-valuenow", "3.75");
  });

  it("announces the nearest quarter second during playback, not the one below", () => {
    useDawStore.setState({ playheadSec: 0.7, isPlaying: true });
    render(<Ruler zoomPxPerSec={400} canvasWidthPx={3600} />);
    const slider = screen.getByRole("slider", sliderName);
    expect(slider).toHaveAttribute("aria-valuenow", "0.75");
    expect(slider).toHaveAttribute("aria-valuetext", "0:00.8");
  });

  it("ends at the session, not at the canvas padding", () => {
    render(<Ruler sessionSec={8} canvasWidthPx={9 * 40} />);
    expect(screen.getByRole("slider", sliderName)).toHaveAttribute(
      "aria-valuemax",
      "8",
    );
  });

  it("seeks on a click and on a scrub, and a cancelled scrub puts the playhead back", () => {
    vi.useFakeTimers();
    useDawStore.setState({ playheadSec: 2 });
    const onSeek = vi.fn();
    render(<Ruler onSeek={onSeek} />);
    const body = screen.getByRole("slider", sliderName);
    fireEvent.click(body, { clientX: 80 });
    expect(onSeek).toHaveBeenLastCalledWith(2);
    onSeek.mockClear();
    fireEvent.pointerDown(body, {
      pointerId: 1,
      pointerType: "mouse",
      button: 0,
      clientX: 40,
    });
    fireEvent.pointerMove(body, {
      pointerId: 1,
      pointerType: "mouse",
      clientX: 120,
    });
    act(() => {
      vi.advanceTimersToNextFrame();
    });
    expect(onSeek).toHaveBeenLastCalledWith(3);
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(onSeek).toHaveBeenLastCalledWith(2);
  });

  it("fits on a double-click", () => {
    const onFit = vi.fn();
    render(<Ruler onFit={onFit} />);
    fireEvent.doubleClick(screen.getByRole("slider", sliderName));
    expect(onFit).toHaveBeenCalledTimes(1);
  });

  it("fits on a double-click on the strip outside the drawn window, once", () => {
    const onFit = vi.fn();
    useDawStore.setState({ scrollLeft: 1_000_000 });
    const { container } = render(
      <Ruler
        sessionSec={60}
        zoomPxPerSec={12_000}
        canvasWidthPx={720_000}
        viewportPx={1200}
        onFit={onFit}
      />,
    );
    fireEvent.doubleClick(
      container.querySelector<HTMLElement>(".timeline-ruler")!,
    );
    expect(onFit).toHaveBeenCalledTimes(1);
    fireEvent.doubleClick(screen.getByRole("slider", sliderName));
    expect(onFit).toHaveBeenCalledTimes(2);
  });

  it("draws its needle as the store-driven Playhead, and none on the phone", () => {
    useDawStore.setState({ playheadSec: 1.5, zoomPxPerSec: 40 });
    const { container, rerender } = render(<Ruler />);
    expect(container.querySelector(".timeline-ruler .playhead")).toHaveStyle({
      transform: "translateX(60px)",
    });
    expect(container.querySelector(".sys-ruler-playhead")).toBeNull();
    rerender(<Ruler fixedPlayhead />);
    expect(container.querySelector(".playhead")).toBeNull();
    expect(container.querySelector(".sys-ruler-playhead")).toBeNull();
  });

  it("has no a11y violations", async () => {
    const { container } = render(<Ruler />);
    await expectNoA11yViolations(container);
  });

  it("draws again only when the covered labels change, not for a set with the same members", () => {
    let commits = 0;
    const { container } = render(
      <Profiler id="ruler" onRender={() => commits++}>
        <Ruler />
      </Profiler>,
    );
    const first = commits;
    const marked = () =>
      [...container.querySelectorAll("[data-covered]")].map(
        (el) => el.textContent,
      );
    expect(marked()).toEqual([]);
    act(() => useDawStore.getState().setRulerCovered(new Set(["0"])));
    expect(commits).toBe(first + 1);
    expect(marked()).toHaveLength(1);
    act(() => useDawStore.getState().setRulerCovered(new Set(["0"])));
    act(() => useDawStore.getState().setRulerCovered(new Set(["0"])));
    expect(commits).toBe(first + 1);
    act(() => useDawStore.getState().setRulerCovered(new Set()));
    expect(commits).toBe(first + 2);
    expect(marked()).toEqual([]);
  });
});

function Connected() {
  useDawKeymapListener();
  return (
    <TimelineRuler
      canvasWidthPx={1000}
      viewportPx={1000}
      sessionSec={60}
      zoomPxPerSec={5}
      fixedPlayhead={false}
      onSeek={useDawStore.getState().setPlayheadSec}
      onFit={vi.fn()}
    />
  );
}

it("owns ruler steps while preserving the real global arrow command elsewhere", async () => {
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore.getState().hydrate("/tmp/ruler-keys", minimalProject());
  const { unmount } = render(<Connected />);
  try {
    const slider = screen.getByRole("slider", sliderName);
    fireEvent.keyDown(slider, { key: "Home", code: "Home" });
    fireEvent.keyDown(slider, { key: "ArrowRight", code: "ArrowRight" });
    const step = useDawStore.getState().playheadSec;
    expect(step).toBeGreaterThan(1);
    fireEvent.keyDown(slider, { key: "ArrowLeft", code: "ArrowLeft" });
    expect(useDawStore.getState().playheadSec).toBe(0);
    fireEvent.keyDown(slider, { key: "End", code: "End" });
    expect(useDawStore.getState().playheadSec).toBe(60);
    act(() => useDawStore.getState().setPlayheadSec(0));
    fireEvent.keyDown(document.body, { key: "ArrowRight", code: "ArrowRight" });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(useDawStore.getState().playheadSec).toBe(1);
  } finally {
    unmount();
    clearRegisteredCommands();
  }
});

function projectWithRangeClip() {
  return minimalProject({
    tracks: [sampleTrack({ id: "host", duration_sec: 10 })],
    clips: {
      tracks: {
        host: [
          {
            id: "c-host",
            track_id: "host",
            source_id: null,
            source_duration_sec: 10,
            recording_key: null,
            source_start: 0,
            source_end: 10,
            timeline_start: 0,
            timeline_end: 10,
            fade_in_ms: 0,
            fade_out_ms: 0,
            join_in_mode: "fade",
            mute_regions: [],
          },
        ],
      },
      clip_count: 1,
    },
  });
}

describe("TimelineRuler range mirror and handles", () => {
  afterEach(() => {
    useDawStore.setState({
      project: null,
      selection: null,
      rangeArmed: false,
      rangeDraft: null,
      playheadSec: 0,
      isPlaying: false,
    });
  });

  it("mirrors a single-interval range on the ruler and nudges its edges", async () => {
    const project = projectWithRangeClip();
    useDawStore.getState().hydrate("/tmp/ruler-range", project);
    useDawStore.setState({
      isPlaying: true,
      playheadSec: 2.02,
      selection: {
        kind: "range",
        target: {
          kind: "exact_range",
          intervals: [{ start: 1, end: 3 }],
          track_ids: ["host"],
          clips: [],
          media_seals: {},
        },
      },
    });

    let renders = 0;
    const { container } = render(
      <Profiler id="ruler-range" onRender={() => renders++}>
        <Ruler sessionSec={10} zoomPxPerSec={40} canvasWidthPx={400} />
      </Profiler>,
    );
    expect(container.querySelector(".sys-ruler-selection")).not.toBeNull();
    const startHandle = screen.getByRole("slider", { name: "Selection start" });
    const endHandle = screen.getByRole("slider", { name: "Selection end" });
    expect(startHandle).toHaveAttribute("aria-valuenow", "1");
    expect(endHandle).toHaveAttribute("aria-valuenow", "3");

    const beforePlayheadRenders = renders;
    act(() => useDawStore.getState().setPlayheadSec(2.05));
    expect(renders).toBe(beforePlayheadRenders);

    fireEvent.keyDown(endHandle, { key: "ArrowRight", shiftKey: true });
    const sel = useDawStore.getState().selection;
    expect(sel?.kind).toBe("range");
    if (sel?.kind === "range") {
      expect(sel.target.intervals[0]).toEqual({ start: 1, end: 3.1 });
    }
    await expectNoA11yViolations(container);
  });

  it("omits the ruler band for discontinuous multi-interval ranges", () => {
    const project = projectWithRangeClip();
    useDawStore.getState().hydrate("/tmp/ruler-multi", project);
    useDawStore.setState({
      selection: {
        kind: "range",
        target: {
          kind: "exact_range",
          intervals: [
            { start: 1, end: 2 },
            { start: 4, end: 5 },
          ],
          track_ids: ["host"],
          clips: [],
          media_seals: {},
        },
      },
    });
    const { container } = render(
      <Ruler sessionSec={10} zoomPxPerSec={40} canvasWidthPx={400} />,
    );
    expect(container.querySelector(".sys-ruler-selection")).toBeNull();
    expect(
      screen.queryByRole("slider", { name: "Selection start" }),
    ).toBeNull();
  });

  it("restores the prior range selection when a ruler handle drag is aborted", () => {
    const project = projectWithRangeClip();
    const target = makeRangeTarget(project, [{ start: 1, end: 3 }], ["host"])!;
    useDawStore.getState().hydrate("/tmp/ruler-abort", project);
    useDawStore.setState({
      selection: { kind: "range", target },
    });
    render(<Ruler sessionSec={10} zoomPxPerSec={40} canvasWidthPx={400} />);
    const startHandle = screen.getByRole("slider", { name: "Selection start" });
    fireEvent.pointerDown(startHandle, {
      pointerId: 1,
      button: 0,
      clientX: 40,
      clientY: 10,
    });
    const ruler = screen.getByRole("group", { name: "Time ruler" });
    fireEvent.pointerMove(ruler, {
      pointerId: 1,
      clientX: 60,
      clientY: 10,
    });
    const mid = useDawStore.getState().selection;
    expect(mid?.kind).toBe("range");
    if (mid?.kind === "range") {
      expect(mid.target.intervals[0]?.start).toBeGreaterThan(1);
    }
    fireEvent.keyDown(document, { key: "Escape" });
    const restored = useDawStore.getState().selection;
    expect(restored?.kind).toBe("range");
    if (restored?.kind === "range") {
      expect(restored.target.intervals[0]).toEqual({ start: 1, end: 3 });
    }
  });

  it("mirrors a resolved transcriptRange and updates on handle nudge", () => {
    const project = {
      ...projectWithRangeClip(),
      transcript: {
        utterances: [
          {
            track_id: "host",
            speaker: "Host",
            start: 1,
            end: 3.5,
            text: "hello world",
            mappable: true,
            timeline_start: 1,
            timeline_end: 3.5,
            words: [
              {
                text: "hello",
                start: 1,
                end: 2,
                timeline_start: 1,
                timeline_end: 2,
                word_index: 0,
              },
              {
                text: "world",
                start: 2,
                end: 3.5,
                timeline_start: 2,
                timeline_end: 3.5,
                word_index: 1,
              },
            ],
          },
        ],
      },
    };
    useDawStore.getState().hydrate("/tmp/ruler-transcript", project);
    useDawStore.setState({
      selection: {
        kind: "transcriptRange",
        trackId: "host",
        startWordIndex: 0,
        endWordIndex: 1,
      },
    });
    render(<Ruler sessionSec={10} zoomPxPerSec={40} canvasWidthPx={400} />);
    const startHandle = screen.getByRole("slider", { name: "Selection start" });
    const endHandle = screen.getByRole("slider", { name: "Selection end" });
    expect(startHandle).toHaveAttribute("aria-valuenow", "1");
    expect(endHandle).toHaveAttribute("aria-valuenow", "3.5");

    fireEvent.keyDown(startHandle, { key: "ArrowRight", shiftKey: true });
    const sel = useDawStore.getState().selection;
    expect(sel?.kind).toBe("range");
    if (sel?.kind === "range") {
      expect(sel.target.intervals[0]).toEqual({ start: 1.1, end: 3.5 });
      expect(sel.target.track_ids).toEqual(["host"]);
    }
  });

  it.each([
    ["empty scope", [] as string[]],
    ["deleted track scope", ["gone"]],
  ])(
    "keeps a rangeDraft with %s read-only instead of falling back to all tracks",
    (_label, trackIds) => {
      const project = projectWithRangeClip();
      useDawStore.getState().hydrate("/tmp/ruler-draft-empty", project);
      useDawStore.setState({
        selection: { kind: "track", trackId: "host" },
        rangeArmed: true,
        rangeDraft: { start: 1, end: 4, trackIds },
      });
      const { container } = render(
        <Ruler sessionSec={10} zoomPxPerSec={40} canvasWidthPx={400} />,
      );
      expect(container.querySelector(".sys-ruler-selection")).not.toBeNull();
      expect(screen.getByRole("group", { name: "Time ruler" })).toHaveAttribute(
        "data-readonly",
        "true",
      );
      expect(
        screen.queryByRole("slider", { name: "Selection start" }),
      ).toBeNull();
      expect(
        screen.queryByRole("slider", { name: "Selection end" }),
      ).toBeNull();
      expect(useDawStore.getState().selection).toEqual({
        kind: "track",
        trackId: "host",
      });
    },
  );

  it("does not leak prior selection or draft if the project changes mid-drag", () => {
    const projectA = projectWithRangeClip();
    useDawStore.getState().hydrate("/tmp/ruler-a", projectA);
    useDawStore.setState({
      selection: { kind: "track", trackId: "host" },
      rangeArmed: true,
      rangeDraft: { start: 1, end: 3, trackIds: ["host"] },
    });
    render(<Ruler sessionSec={10} zoomPxPerSec={40} canvasWidthPx={400} />);
    const startHandle = screen.getByRole("slider", { name: "Selection start" });
    fireEvent.pointerDown(startHandle, {
      pointerId: 1,
      button: 0,
      clientX: 40,
      clientY: 10,
    });
    const ruler = screen.getByRole("group", { name: "Time ruler" });
    fireEvent.pointerMove(ruler, {
      pointerId: 1,
      clientX: 60,
      clientY: 10,
    });
    expect(useDawStore.getState().selection?.kind).toBe("range");

    const projectB = minimalProject({
      tracks: [sampleTrack({ id: "guest" })],
    });
    act(() => {
      useDawStore.getState().hydrate("/tmp/ruler-b", projectB);
      useDawStore
        .getState()
        .setSelection({ kind: "track", trackId: "guest" }, null);
    });
    expect(useDawStore.getState().selection).toEqual({
      kind: "track",
      trackId: "guest",
    });
    expect(useDawStore.getState().rangeArmed).toBe(false);
    expect(useDawStore.getState().rangeDraft).toBeNull();
  });

  it("drops a stale exact range rather than restoring it after concurrent clip removal on abort", () => {
    const project = projectWithRangeClip();
    const target = makeRangeTarget(project, [{ start: 1, end: 3 }], ["host"])!;
    useDawStore.getState().hydrate("/tmp/ruler-concurrent", project);
    useDawStore.setState({
      selection: { kind: "range", target },
    });
    render(<Ruler sessionSec={10} zoomPxPerSec={40} canvasWidthPx={400} />);
    const startHandle = screen.getByRole("slider", { name: "Selection start" });
    fireEvent.pointerDown(startHandle, {
      pointerId: 1,
      button: 0,
      clientX: 40,
      clientY: 10,
    });
    const ruler = screen.getByRole("group", { name: "Time ruler" });
    fireEvent.pointerMove(ruler, {
      pointerId: 1,
      clientX: 60,
      clientY: 10,
    });
    act(() => {
      useDawStore.setState({
        project: minimalProject({ tracks: [sampleTrack({ id: "host" })] }),
      });
    });
    fireEvent.keyDown(document, { key: "Escape" });
    expect(useDawStore.getState().selection).toBeNull();
  });
});
