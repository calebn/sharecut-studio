import { act, fireEvent, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { makeRangeTarget } from "../edit/rangeSelection";
import { useDawStore } from "../state/dawStore";
import { partial, rule } from "../test/cssRules";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { RangeEdgeTabs } from "./RangeEdgeTabs";

const ZOOM = 40;

function project() {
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

/** The lane's range overlay as TrackLane draws it: tabs follow the selection. */
function Lane() {
  const range = useDawStore((s) =>
    s.selection?.kind === "range" ? s.selection.target.intervals[0] : null,
  );
  return (
    <div className="lane-inner">
      {range ? (
        <div className="range-overlay">
          <RangeEdgeTabs
            start={range.start}
            end={range.end}
            zoomPxPerSec={ZOOM}
          />
        </div>
      ) : null}
    </div>
  );
}

const interval = () => {
  const selection = useDawStore.getState().selection;
  return selection?.kind === "range" ? selection.target.intervals : null;
};

const tab = (container: HTMLElement, edge: "start" | "end") =>
  container.querySelector<HTMLElement>(`.range-tab[data-edge="${edge}"]`)!;

beforeEach(() => {
  const p = project();
  useDawStore.getState().hydrate("/tmp/range-tabs", p);
  const target = makeRangeTarget(p, [{ start: 1, end: 3 }], ["host"])!;
  useDawStore.setState({ selection: { kind: "range", target } });
});

afterEach(() => {
  useDawStore.setState({ selection: null, zoomPxPerSec: 40 });
});

describe("RangeEdgeTabs", () => {
  it("drags the range's end with a mouse and keeps its scope", () => {
    const { container } = render(<Lane />);
    const end = tab(container, "end");
    fireEvent.pointerDown(end, {
      pointerId: 1,
      pointerType: "mouse",
      button: 0,
      clientX: 3 * ZOOM,
    });
    fireEvent.pointerMove(end, {
      pointerId: 1,
      pointerType: "mouse",
      clientX: 5 * ZOOM,
    });
    expect(interval()).toEqual([{ start: 1, end: 5 }]);
    fireEvent.pointerUp(end, {
      pointerId: 1,
      pointerType: "mouse",
      clientX: 5 * ZOOM,
    });
    expect(interval()).toEqual([{ start: 1, end: 5 }]);
    const selection = useDawStore.getState().selection;
    expect(selection?.kind === "range" && selection.target.track_ids).toEqual([
      "host",
    ]);
  });

  it("keeps the minimum length when the start is dragged past the end", () => {
    const { container } = render(<Lane />);
    const start = tab(container, "start");
    fireEvent.pointerDown(start, {
      pointerId: 1,
      pointerType: "pen",
      button: 0,
      clientX: ZOOM,
    });
    fireEvent.pointerMove(start, {
      pointerId: 1,
      pointerType: "pen",
      clientX: 2 * ZOOM,
    });
    fireEvent.pointerMove(start, {
      pointerId: 1,
      pointerType: "pen",
      clientX: 9 * ZOOM,
    });
    const [iv] = interval()!;
    expect(iv!.end).toBe(3);
    expect(iv!.start).toBeLessThan(3);
  });

  it("puts the range back when Escape ends the drag", () => {
    const { container } = render(<Lane />);
    const start = tab(container, "start");
    fireEvent.pointerDown(start, {
      pointerId: 1,
      pointerType: "mouse",
      button: 0,
      clientX: ZOOM,
    });
    fireEvent.pointerMove(start, {
      pointerId: 1,
      pointerType: "mouse",
      clientX: 2 * ZOOM,
    });
    expect(interval()).toEqual([{ start: 2, end: 3 }]);
    act(() => {
      fireEvent.keyDown(document, { key: "Escape" });
    });
    expect(interval()).toEqual([{ start: 1, end: 3 }]);
  });

  it("leaves a finger to the router: no drag, and the press bubbles", () => {
    const { container } = render(<Lane />);
    const end = tab(container, "end");
    let bubbled = false;
    container
      .querySelector(".lane-inner")!
      .addEventListener("pointerdown", () => {
        bubbled = true;
      });
    fireEvent.pointerDown(end, {
      pointerId: 1,
      pointerType: "touch",
      clientX: 3 * ZOOM,
    });
    fireEvent.pointerMove(end, {
      pointerId: 1,
      pointerType: "touch",
      clientX: 5 * ZOOM,
    });
    expect(bubbled).toBe(true);
    expect(interval()).toEqual([{ start: 1, end: 3 }]);
  });

  it("keeps the edge under the pointer when the lanes scroll mid-drag", () => {
    const { container } = render(<Lane />);
    const lane = container.querySelector<HTMLElement>(".lane-inner")!;
    let left = 0;
    lane.getBoundingClientRect = () => ({ left }) as DOMRect;
    const end = tab(container, "end");
    fireEvent.pointerDown(end, {
      pointerId: 1,
      pointerType: "mouse",
      button: 0,
      clientX: 3 * ZOOM,
    });
    fireEvent.pointerMove(end, {
      pointerId: 1,
      pointerType: "mouse",
      clientX: 4 * ZOOM,
    });
    expect(interval()).toEqual([{ start: 1, end: 4 }]);
    // The lanes scroll 2 s to the left under a still pointer: the edge moves on.
    left = -2 * ZOOM;
    fireEvent.pointerMove(end, {
      pointerId: 1,
      pointerType: "mouse",
      clientX: 4 * ZOOM,
    });
    expect(interval()).toEqual([{ start: 1, end: 6 }]);
  });

  it("gives the tabs only the grip's height, and none to a device with no fine pointer", () => {
    const css = rule(partial("layout.css"), ".range-tab");
    expect(css).toMatch(/cursor:\s*ew-resize/);
    expect(css).toMatch(/block-size:\s*var\(--handle-visual-height\)/);
    expect(partial("layout.css")).toMatch(
      /@media not \(any-pointer: fine\) \{\s*\.range-tab \{\s*display: none;/,
    );
  });

  it("lets presses through the range overlay to the clips it tints", () => {
    expect(
      rule(partial("timeline.css"), ".lane-inner > .range-overlay"),
    ).toMatch(/pointer-events:\s*none/);
  });
});
