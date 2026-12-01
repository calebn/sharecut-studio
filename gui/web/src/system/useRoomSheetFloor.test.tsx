import { act, render, screen } from "@testing-library/react";
import { useRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import { useRoomSheetFloor } from "./useRoomSheetFloor";

const BOTTOM = "--room-sheet-bottom";
const END = "--room-sheet-end";
const FLOOR = "--room-sheet-floor";
const TOP = "--room-sheet-top";
const root = document.documentElement;

function rect(left: number, top: number, right: number, bottom: number) {
  return {
    x: left,
    y: top,
    left,
    top,
    right,
    bottom,
    width: right - left,
    height: bottom - top,
    toJSON: () => ({}),
  } as DOMRect;
}

function Room({
  open,
  withDock = true,
  revision = 0,
  embedded = false,
  withHeader = false,
}: {
  open: boolean;
  withDock?: boolean;
  revision?: number;
  embedded?: boolean;
  withHeader?: boolean;
}) {
  const roomRef = useRef<HTMLDivElement>(null);
  useRoomSheetFloor(roomRef, open, embedded);
  return (
    <div ref={roomRef} data-revision={revision}>
      {withHeader ? (
        <div className="sys-room-view-header" data-testid="header" />
      ) : null}
      {withDock ? (
        <div className="sys-room-view-dock" data-testid="dock" />
      ) : null}
    </div>
  );
}

function size(width: number, height: number) {
  vi.spyOn(root, "clientWidth", "get").mockReturnValue(width);
  vi.spyOn(root, "clientHeight", "get").mockReturnValue(height);
}

const value = (name: string) => root.style.getPropertyValue(name);

beforeEach(() => {
  stubResizeObserver();
  size(390, 844);
});

afterEach(() => {
  root.style.removeProperty(BOTTOM);
  root.style.removeProperty(END);
  root.style.removeProperty(FLOOR);
  root.style.removeProperty(TOP);
  root.style.removeProperty("--viewport-pan-top");
  root.removeAttribute("data-room-sheet");
  root.removeAttribute("data-viewport-pan");
  root.removeAttribute("dir");
  root.style.removeProperty("font-size");
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("useRoomSheetFloor", () => {
  it("insets the slot from the viewport bottom to the dock top and clears the end token", () => {
    root.style.setProperty(END, "99px");
    const view = render(<Room open={false} />);
    vi.spyOn(
      screen.getByTestId("dock"),
      "getBoundingClientRect",
    ).mockReturnValue(rect(0, 740, 390, 844));
    view.rerender(<Room open revision={1} />);
    expect(value(BOTTOM)).toBe("104px");
    expect(value(END)).toBe("");
    expect(root.getAttribute("data-room-sheet")).toBe("bottom");
  });

  it("insets the slot from the end edge to the dock's start in a column, and clears the bottom token", () => {
    size(844, 390);
    root.style.setProperty(BOTTOM, "99px");
    const view = render(<Room open={false} />);
    vi.spyOn(
      screen.getByTestId("dock"),
      "getBoundingClientRect",
    ).mockReturnValue(rect(724, 0, 844, 390));
    view.rerender(<Room open revision={1} />);
    expect(value(END)).toBe("120px");
    expect(value(BOTTOM)).toBe("");
    expect(root.getAttribute("data-room-sheet")).toBe("end");
  });

  it("publishes the column's foot as the floor for an embedded host only", () => {
    size(568, 320);
    const view = render(<Room open={false} embedded />);
    vi.spyOn(
      screen.getByTestId("dock"),
      "getBoundingClientRect",
    ).mockReturnValue(rect(447, 45, 568, 316));
    view.rerender(<Room open embedded revision={1} />);
    expect(value(END)).toBe("121px");
    expect(value(FLOOR)).toBe("4px");
    expect(root.getAttribute("data-room-sheet")).toBe("end");

    view.rerender(<Room open embedded={false} revision={2} />);
    expect(value(FLOOR)).toBe("");
    expect(value(END)).toBe("121px");
  });

  it("publishes no floor in bottom mode, and clears it when the sheet closes", () => {
    size(568, 320);
    const view = render(<Room open={false} embedded />);
    const dock = screen.getByTestId("dock");
    const box = vi
      .spyOn(dock, "getBoundingClientRect")
      .mockReturnValue(rect(447, 45, 568, 320));
    view.rerender(<Room open embedded revision={1} />);
    expect(value(FLOOR)).toBe("0px");
    box.mockReturnValue(rect(0, 200, 568, 320));
    act(() => FakeResizeObserver.of(dock).fire(dock));
    expect(root.getAttribute("data-room-sheet")).toBe("bottom");
    expect(value(FLOOR)).toBe("");
    box.mockReturnValue(rect(447, 45, 568, 320));
    act(() => FakeResizeObserver.of(dock).fire(dock));
    expect(value(FLOOR)).toBe("0px");
    view.rerender(<Room open={false} embedded revision={2} />);
    expect(value(FLOOR)).toBe("");
  });

  it("measures a column from the dock's right edge in right-to-left", () => {
    size(844, 390);
    root.setAttribute("dir", "rtl");
    const view = render(<Room open={false} />);
    vi.spyOn(
      screen.getByTestId("dock"),
      "getBoundingClientRect",
    ).mockReturnValue(rect(0, 0, 120, 390));
    view.rerender(<Room open revision={1} />);
    expect(value(END)).toBe("120px");
  });

  it("never publishes a negative inset", () => {
    const view = render(<Room open={false} />);
    vi.spyOn(
      screen.getByTestId("dock"),
      "getBoundingClientRect",
    ).mockReturnValue(rect(0, 900, 390, 960));
    view.rerender(<Room open revision={1} />);
    expect(value(BOTTOM)).toBe("0px");
  });

  it("measures again on render, on a dock resize, on window and on visualViewport resize", () => {
    const view = render(<Room open={false} />);
    const dock = screen.getByTestId("dock");
    let box = rect(0, 740, 390, 844);
    vi.spyOn(dock, "getBoundingClientRect").mockImplementation(() => box);
    view.rerender(<Room open revision={1} />);
    expect(value(BOTTOM)).toBe("104px");
    expect(FakeResizeObserver.of(dock)).toBeTruthy();

    box = rect(0, 700, 390, 844);
    act(() => FakeResizeObserver.of(dock).fire(dock));
    expect(value(BOTTOM)).toBe("144px");

    box = rect(0, 720, 390, 844);
    act(() => {
      window.dispatchEvent(new Event("resize"));
    });
    expect(value(BOTTOM)).toBe("124px");

    const viewport = new EventTarget();
    vi.stubGlobal("visualViewport", viewport);
    view.rerender(<Room open={false} revision={2} />);
    view.rerender(<Room open revision={3} />);
    box = rect(0, 760, 390, 844);
    act(() => {
      viewport.dispatchEvent(new Event("resize"));
    });
    expect(value(BOTTOM)).toBe("84px");
  });

  it("removes the tokens and the attribute when the sheet closes", () => {
    const view = render(<Room open={false} />);
    vi.spyOn(
      screen.getByTestId("dock"),
      "getBoundingClientRect",
    ).mockReturnValue(rect(0, 740, 390, 844));
    view.rerender(<Room open revision={1} />);
    expect(value(BOTTOM)).toBe("104px");
    view.rerender(<Room open={false} revision={2} />);
    expect(value(BOTTOM)).toBe("");
    expect(root.hasAttribute("data-room-sheet")).toBe(false);
  });

  it("removes them on unmount", () => {
    const view = render(<Room open={false} />);
    vi.spyOn(
      screen.getByTestId("dock"),
      "getBoundingClientRect",
    ).mockReturnValue(rect(0, 740, 390, 844));
    view.rerender(<Room open revision={1} />);
    view.unmount();
    expect(value(BOTTOM)).toBe("");
    expect(root.hasAttribute("data-room-sheet")).toBe(false);
  });

  it("clears when the dock leaves the room", () => {
    const view = render(<Room open={false} />);
    vi.spyOn(
      screen.getByTestId("dock"),
      "getBoundingClientRect",
    ).mockReturnValue(rect(0, 740, 390, 844));
    view.rerender(<Room open revision={1} />);
    view.rerender(<Room open withDock={false} revision={2} />);
    expect(value(BOTTOM)).toBe("");
    expect(root.hasAttribute("data-room-sheet")).toBe(false);
  });

  it("clears when the dock has no laid-out box", () => {
    const view = render(<Room open={false} />);
    const dock = screen.getByTestId("dock");
    const box = vi
      .spyOn(dock, "getBoundingClientRect")
      .mockReturnValue(rect(0, 740, 390, 844));
    view.rerender(<Room open revision={1} />);
    box.mockReturnValue(rect(0, 0, 0, 0));
    act(() => FakeResizeObserver.of(dock).fire(dock));
    expect(value(BOTTOM)).toBe("");
  });

  it("publishes nothing while the sheet is closed", () => {
    render(<Room open={false} />);
    expect(value(BOTTOM)).toBe("");
    expect(root.hasAttribute("data-room-sheet")).toBe(false);
    expect(FakeResizeObserver.all).toHaveLength(0);
  });

  describe("a stacked header over a bottom dock (#4660)", () => {
    function openStacked(headerBottom: number, dockTop: number) {
      size(360, 480);
      const view = render(<Room open={false} embedded withHeader />);
      vi.spyOn(
        screen.getByTestId("header"),
        "getBoundingClientRect",
      ).mockReturnValue(rect(0, 75, 360, headerBottom));
      vi.spyOn(
        screen.getByTestId("dock"),
        "getBoundingClientRect",
      ).mockReturnValue(rect(0, dockTop, 360, 480));
      view.rerender(<Room open embedded withHeader revision={1} />);
    }

    it("starts the sheet under the header when the slot is 5.5 rem", () => {
      openStacked(235, 323);
      expect(value(TOP)).toBe("235px");
      expect(value(BOTTOM)).toBe("157px");
    });

    it("keeps the usual slot when the header reaches the dock", () => {
      openStacked(323, 323);
      expect(value(TOP)).toBe("");
    });

    it("keeps the usual slot just under the peek's own 4 rem", () => {
      openStacked(260, 323);
      expect(value(TOP)).toBe("");
      expect(value(BOTTOM)).toBe("157px");
    });

    it("starts the sheet under the header at exactly 4 rem", () => {
      openStacked(259, 323);
      expect(value(TOP)).toBe("259px");
    });

    it("measures the floor in the live text size", () => {
      root.style.fontSize = "32px";
      openStacked(235, 323);
      expect(value(TOP)).toBe("");
    });

    it("counts 88 px as enough at the default text size", () => {
      root.style.fontSize = "16px";
      openStacked(235, 323);
      expect(value(TOP)).toBe("235px");
    });
  });

  describe("the embedded host's sheet top (#4660)", () => {
    const coarse = (matches: boolean) =>
      vi.stubGlobal(
        "matchMedia",
        vi.fn((query: string) => ({
          matches: matches && query.includes("pointer: coarse"),
          media: query,
          addEventListener: () => {},
          removeEventListener: () => {},
        })),
      );
    // A 568x320 room, header foot at 139 viewport px, dock column 45..316.
    function open(headerBottom: number) {
      size(568, 320);
      const view = render(<Room open={false} embedded withHeader />);
      vi.spyOn(
        screen.getByTestId("header"),
        "getBoundingClientRect",
      ).mockReturnValue(rect(0, headerBottom - 44, 447, headerBottom));
      vi.spyOn(
        screen.getByTestId("dock"),
        "getBoundingClientRect",
      ).mockReturnValue(rect(447, 45, 568, 316));
      view.rerender(<Room open embedded withHeader revision={1} />);
      return view;
    }

    it("publishes the header's foot relative to the frame, not the viewport, under a coarse pan", () => {
      coarse(true);
      root.setAttribute("data-viewport-pan", "on");
      root.style.setProperty("--viewport-pan-top", "50px");
      open(139);
      expect(value(TOP)).toBe("89px");
    });

    it("publishes the plain foot with no pan, or when the pointer is not coarse", () => {
      coarse(true);
      const view = open(89);
      expect(value(TOP)).toBe("89px");
      view.unmount();
      coarse(false);
      root.setAttribute("data-viewport-pan", "on");
      root.style.setProperty("--viewport-pan-top", "50px");
      open(139);
      expect(value(TOP)).toBe("139px");
    });
  });
});
