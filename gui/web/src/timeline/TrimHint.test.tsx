import { act, render } from "@testing-library/react";
import { useRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import { TimelineCoachHint, TrimHint } from "./TrimHint";

const rect = (left: number, top: number, right: number, bottom: number) =>
  ({
    left,
    top,
    right,
    bottom,
    x: left,
    y: top,
    width: right - left,
    height: bottom - top,
  }) as DOMRect;

const boxes = {
  scroller: rect(0, 0, 400, 700),
  clip: rect(100, 300, 400, 352),
  scrollerWidth: 400,
  scrollerHeight: 700,
  corner: rect(0, 0, 0, 0),
  bar: rect(0, 0, 0, 0),
  inHandle: rect(0, 0, 0, 0),
  outHandle: rect(0, 0, 0, 0),
  inFade: rect(0, 0, 0, 0),
  outFade: rect(0, 0, 0, 0),
  tipNarrowHeight: 52,
};

function Harness({
  onRelease,
  withCorner,
  withBar,
  withTrimHandles,
  withFadeCorners,
  point,
  row,
}: {
  onRelease?: () => void;
  withCorner?: boolean;
  withBar?: boolean;
  withTrimHandles?: boolean;
  withFadeCorners?: boolean;
  point?: { x: number; y: number };
  row?: "marker-lane" | "shot-lane";
}) {
  const clip = useRef<HTMLDivElement>(null);
  const hint = {
    text: "Drag the edges to trim",
    shown: true,
    onDismiss: vi.fn(),
    onRelease,
  };
  return (
    <main>
      <div className="phone-edit-lanes edit-workspace">
        {withCorner ? <div className="edit-corner" /> : null}
        {withBar ? <div className="sys-actions--floating" /> : null}
        <div className="timeline-scroll">
          {row ? (
            <div className={row}>
              <div className="marker-lane" />
              <div ref={clip} className="clip-block" />
            </div>
          ) : (
            <div ref={clip} className="clip-block selected">
              {withFadeCorners ? (
                <>
                  <button
                    type="button"
                    className="fade-corner in"
                    aria-label="Fade in"
                  />
                  <button
                    type="button"
                    className="fade-corner out"
                    aria-label="Fade out"
                  />
                </>
              ) : null}
              {withTrimHandles ? (
                <>
                  <button
                    type="button"
                    className="trim-handle in"
                    aria-label="Trim start"
                  />
                  <button
                    type="button"
                    className="trim-handle out"
                    aria-label="Trim end"
                  />
                </>
              ) : null}
            </div>
          )}
        </div>
      </div>
      {point ? (
        <TimelineCoachHint anchor={clip} hint={hint} point={point} />
      ) : (
        <TrimHint anchor={clip} hint={hint} />
      )}
    </main>
  );
}

const note = () => document.querySelector<HTMLElement>("[role=note]")!;
const scroller = () => document.querySelector(".timeline-scroll")!;

describe("TrimHint", () => {
  beforeEach(() => {
    Object.assign(boxes, {
      scroller: rect(0, 0, 400, 700),
      clip: rect(100, 300, 400, 352),
      scrollerWidth: 400,
      scrollerHeight: 700,
      corner: rect(0, 0, 0, 0),
      bar: rect(0, 0, 0, 0),
      inHandle: rect(0, 0, 0, 0),
      outHandle: rect(0, 0, 0, 0),
      inFade: rect(0, 0, 0, 0),
      outFade: rect(0, 0, 0, 0),
      tipNarrowHeight: 52,
    });
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
      function (this: Element) {
        if (this.classList.contains("timeline-scroll")) return boxes.scroller;
        if (this.classList.contains("clip-block")) return boxes.clip;
        if (this.classList.contains("marker-lane")) return rect(0, 0, 400, 42);
        if (this.classList.contains("edit-corner")) return boxes.corner;
        if (this.classList.contains("sys-actions--floating")) return boxes.bar;
        if (this.classList.contains("trim-handle"))
          return this.classList.contains("in")
            ? boxes.inHandle
            : boxes.outHandle;
        if (this.classList.contains("fade-corner"))
          return this.classList.contains("in") ? boxes.inFade : boxes.outFade;
        if (this.classList.contains("sys-coach-tip")) {
          const maxWidth = Number.parseFloat(
            (this as HTMLElement).style.maxInlineSize,
          );
          return rect(
            0,
            0,
            Math.max(82, Math.min(194, maxWidth || 194)),
            maxWidth < 192 ? boxes.tipNarrowHeight : 52,
          );
        }
        return rect(0, 0, 0, 0);
      },
    );
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(
      () => boxes.scrollerWidth,
    );
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(
      () => boxes.scrollerHeight,
    );
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("anchors the shared chooser hint to the tap rather than the clip start", () => {
    render(<Harness point={{ x: 180, y: 20 }} />);
    expect(note().style.left).toBe("198px");
    expect(note().style.top).toBe("264px");
  });

  it.each(["marker-lane", "shot-lane"] as const)(
    "places a hint for the %s below the marker lane rather than hiding it",
    (row) => {
      boxes.clip = rect(100, 0, 120, 42);
      const onRelease = vi.fn();
      render(
        <Harness point={{ x: 10, y: 10 }} row={row} onRelease={onRelease} />,
      );
      expect(note().style.top).toBe("54px");
      expect(onRelease).not.toHaveBeenCalled();
    },
  );

  it("is as wide as 15 rem, or as the window when that is narrower", () => {
    render(<Harness />);
    expect(note().style.maxInlineSize).toBe("240px");
    document.body.innerHTML = "";
    boxes.scrollerWidth = 250;
    render(<Harness />);
    expect(note().style.maxInlineSize).toBe("234px");
  });

  it("goes over the clip a handle's width and a gap past its start when neither side has room", () => {
    boxes.clip = rect(100, 20, 400, 80);
    boxes.scrollerHeight = 100;
    render(<Harness />);
    expect([note().style.left, note().style.top]).toEqual(["112px", "24px"]);
  });

  it("sits flush with the lanes' bottom edge when only the margin keeps it off the last clip", () => {
    boxes.clip = rect(100, 165, 400, 217);
    boxes.scrollerHeight = 217;
    boxes.bar = rect(150, 111, 400, 157);
    render(<Harness withBar />);
    expect([note().style.left, note().style.top]).toEqual(["112px", "165px"]);
  });

  it("is placed again when the lanes scroll or the window resizes", () => {
    render(<Harness />);
    expect(note().style.left).toBe("100px");
    boxes.clip = rect(150, 300, 400, 352);
    act(() => {
      scroller().dispatchEvent(new Event("scroll"));
    });
    expect(note().style.left).toBe("150px");
    boxes.clip = rect(180, 300, 400, 352);
    act(() => {
      window.dispatchEvent(new Event("resize"));
    });
    expect(note().style.left).toBe("180px");
  });

  it("stays hidden and lets go when no spot shows all of it", () => {
    boxes.clip = rect(100, 20, 400, 40);
    boxes.scrollerHeight = 60;
    const onRelease = vi.fn();
    render(<Harness onRelease={onRelease} />);
    expect(note().style.visibility).toBe("hidden");
    expect(onRelease).toHaveBeenCalled();
  });

  it("goes below the clip when the floating corner covers the spot above", () => {
    boxes.corner = rect(110, 240, 300, 296);
    render(<Harness withCorner />);
    expect([note().style.left, note().style.top]).toEqual(["100px", "356px"]);
  });

  it("stays hidden and lets go when the corner covers every spot", () => {
    boxes.corner = rect(0, 0, 400, 700);
    const onRelease = vi.fn();
    render(<Harness withCorner onRelease={onRelease} />);
    expect(note().style.visibility).toBe("hidden");
    expect(onRelease).toHaveBeenCalled();
  });

  it("goes below when the floating Selection actions would be covered", () => {
    boxes.bar = rect(110, 240, 300, 296);
    render(<Harness withBar />);
    expect([note().style.left, note().style.top]).toEqual(["100px", "356px"]);
  });

  it("re-fits the wide tip between the real trim strips when the clip border narrows the available width", () => {
    boxes.clip = rect(0, 20, 210, 80);
    boxes.scrollerWidth = 210;
    boxes.scrollerHeight = 100;
    boxes.inHandle = rect(1, 21, 9, 80);
    boxes.outHandle = rect(201, 21, 209, 80);
    render(<Harness withTrimHandles />);
    expect(note().style.visibility).not.toBe("hidden");
    expect(note().style.left).toBe("9px");
    expect(note().style.maxInlineSize).toBe("192px");
  });

  it("re-fits inside the actual fade corners when the over-clip tip would cover one", () => {
    boxes.clip = rect(100, 20, 400, 80);
    boxes.scrollerHeight = 100;
    boxes.inHandle = rect(100, 21, 108, 80);
    boxes.outHandle = rect(391, 21, 399, 80);
    boxes.inFade = rect(110, 21, 122, 33);
    boxes.outFade = rect(377, 21, 389, 33);
    render(<Harness withTrimHandles withFadeCorners />);
    expect(note().style.visibility).not.toBe("hidden");
    expect(note().style.left).toBe("122px");
  });

  it("uses the full strip-to-strip space below fade corners when the narrower horizontal fit cannot show the note", () => {
    boxes.clip = rect(0, 20, 210, 80);
    boxes.scrollerWidth = 210;
    boxes.scrollerHeight = 100;
    boxes.inHandle = rect(1, 21, 9, 80);
    boxes.outHandle = rect(201, 21, 209, 80);
    boxes.inFade = rect(1, 21, 25, 33);
    boxes.outFade = rect(185, 21, 209, 33);
    // The wrapped note needs 52px at the strip-to-strip width, but
    // cannot fit at the narrower fade-to-fade width.
    boxes.tipNarrowHeight = 92;
    render(<Harness withTrimHandles withFadeCorners />);
    expect(note().style.visibility).not.toBe("hidden");
    expect([note().style.left, note().style.top]).toEqual(["9px", "33px"]);
    expect(note().style.maxInlineSize).toBe("192px");
  });

  it("releases unseen if a re-fit would clip the note or dismiss control", () => {
    boxes.clip = rect(0, 20, 210, 80);
    boxes.scrollerWidth = 210;
    boxes.scrollerHeight = 100;
    boxes.inHandle = rect(1, 21, 9, 80);
    boxes.outHandle = rect(201, 21, 209, 80);
    vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockReturnValue(300);
    const onRelease = vi.fn();
    render(<Harness withTrimHandles onRelease={onRelease} />);
    expect(note().style.visibility).toBe("hidden");
    expect(onRelease).toHaveBeenCalled();
  });

  it("releases unseen rather than covering the entire end trim handle", () => {
    boxes.clip = rect(100, 20, 136, 80);
    boxes.scrollerHeight = 100;
    boxes.inHandle = rect(100, 21, 108, 80);
    boxes.outHandle = rect(127, 21, 135, 80);
    const onRelease = vi.fn();
    render(<Harness withTrimHandles onRelease={onRelease} />);
    expect(note().style.visibility).toBe("hidden");
    expect(onRelease).toHaveBeenCalled();
  });

  it.each([".edit-corner", ".sys-actions--floating"])(
    "places again when %s moves without resizing",
    async (selector) => {
      const key = selector === ".edit-corner" ? "corner" : "bar";
      boxes[key] = rect(110, 44, 300, 100);
      render(<Harness withCorner withBar />);
      expect(note().style.top).toBe("244px");
      await act(async () => {
        boxes[key] = rect(110, 240, 300, 296);
        document.querySelector<HTMLElement>(selector)!.style.top = "240px";
      });
      expect(note().style.top).toBe("356px");
    },
  );

  it("is placed again when the corner is resized", () => {
    stubResizeObserver();
    render(<Harness withCorner />);
    expect(note().style.top).toBe("244px");
    boxes.corner = rect(110, 240, 300, 296);
    const corner = document.querySelector(".edit-corner")!;
    act(() => {
      FakeResizeObserver.of(corner).fire(corner);
    });
    expect(note().style.top).toBe("356px");
  });
});
