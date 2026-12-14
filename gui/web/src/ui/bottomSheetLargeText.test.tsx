import {
  act,
  cleanup,
  createEvent,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import { BottomSheet } from "./BottomSheet";

interface Layout {
  slot: number;
  lift: number;
  chrome: (panel: HTMLElement) => number;
  half?: (slot: number, root: number) => number;
  onPanelHeight?: (panel: HTMLElement) => void;
}

const layout: Layout = { slot: 0, lift: 0, chrome: () => 0 };

function rootPx(): number {
  return Number.parseFloat(document.documentElement.style.fontSize) || 16;
}

function slotOf(root: HTMLElement | null): number {
  const lifted = root?.querySelector(".bottom-sheet[data-over-header]");
  return layout.slot + (lifted ? layout.lift : 0);
}

function heightOf(el: HTMLElement): number {
  if (el.classList.contains("bottom-sheet-root")) return slotOf(el);
  if (el.classList.contains("bottom-sheet-chrome")) {
    const panel = el.closest<HTMLElement>(".bottom-sheet");
    return panel ? layout.chrome(panel) : 0;
  }
  if (!el.classList.contains("bottom-sheet")) return 0;
  layout.onPanelHeight?.(el);
  const slot = slotOf(el.parentElement);
  const root = rootPx();
  if (el.classList.contains("bottom-sheet--full"))
    return Math.min(slot, 56.25 * root);
  if (el.classList.contains("bottom-sheet--half"))
    return (layout.half ?? ((s, r) => Math.min(s / 2, 26.25 * r)))(slot, root);
  return layout.chrome(el);
}

function stubLayout(
  slot: number,
  chrome: Layout["chrome"] = () => 0,
  more: Partial<Layout> = {},
) {
  Object.assign(layout, {
    slot,
    lift: 0,
    chrome,
    half: undefined,
    onPanelHeight: undefined,
    ...more,
  });
}

function stubHeights() {
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(
    function (this: HTMLElement) {
      return heightOf(this);
    },
  );
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockImplementation(
    function (this: HTMLElement) {
      return heightOf(this);
    },
  );
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(
    function (this: HTMLElement) {
      const h = this.classList.contains("bottom-sheet-root") ? slotOf(this) : 0;
      return {
        x: 0,
        y: 0,
        top: 0,
        left: 0,
        right: 390,
        bottom: h,
        width: 390,
        height: h,
        toJSON: () => ({}),
      };
    },
  );
}

function setRoot(px: number) {
  document.documentElement.style.fontSize = `${px}px`;
}

type Detents = readonly ("peek" | "half" | "full")[];

function renderDrawerAt(
  detent: "peek" | "half" | "full",
  detents: Detents = ["peek", "half", "full"],
) {
  const onDetentChange = vi.fn();
  render(
    <BottomSheet
      open
      onClose={() => undefined}
      backgroundPolicy="interactive"
      title="Invite"
      size={detent}
      drawer={{
        detents,
        detent,
        onDetentChange,
        label: "Sheet height",
      }}
    >
      <p>body</p>
    </BottomSheet>,
  );
  const panel = document.querySelector<HTMLElement>(".bottom-sheet");
  if (!panel) throw new Error("no sheet");
  return { panel, onDetentChange };
}

beforeEach(() => {
  stubHeights();
  stubLayout(0);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  document.documentElement.style.fontSize = "";
  delete document.documentElement.dataset.frameShort;
  vi.restoreAllMocks();
});

describe("BottomSheet at large text", () => {
  it.each([
    [32, 290],
    [40, 382],
    [48, 290],
    [40, 212],
  ])(
    "opens a Half drawer at Full at root %ipx in a %ipx slot",
    (root, slot) => {
      setRoot(root);
      stubLayout(slot);
      const { panel, onDetentChange } = renderDrawerAt("half");
      expect(panel).toHaveClass("bottom-sheet--full");
      expect(panel).not.toHaveClass("bottom-sheet--half");
      expect(onDetentChange).not.toHaveBeenCalled();
    },
  );

  it("keeps Half at the default text size when the same slot would squeeze it at large text", () => {
    setRoot(16);
    stubLayout(290, () => 400);
    const { panel } = renderDrawerAt("half");
    expect(panel).toHaveClass("bottom-sheet--half");
    expect(panel).not.toHaveClass("bottom-sheet--full");
  });

  it("keeps Half at large text when the slot is tall enough for a touch row of body", () => {
    setRoot(40);
    stubLayout(2000);
    const { panel } = renderDrawerAt("half");
    expect(panel).toHaveClass("bottom-sheet--half");
  });

  it.each([
    [844, "bottom-sheet--full"],
    [932, "bottom-sheet--half"],
  ])(
    "under the compact short frame a %ipx screen at 200%% text opens at %s",
    (height, detentClass) => {
      vi.stubGlobal("innerHeight", height);
      document.documentElement.dataset.frameShort = "";
      setRoot(32);
      stubLayout(2000);
      const { panel } = renderDrawerAt("half");
      expect(panel).toHaveClass(detentClass);
    },
  );

  it("leaves a Peek drawer at Peek at large text", () => {
    setRoot(40);
    stubLayout(382);
    const { panel } = renderDrawerAt("peek");
    expect(panel).toHaveClass("bottom-sheet--peek");
  });

  it.each([16, 24, 28])(
    "leaves every drawer as it was at root %ipx, whatever the slot",
    (root) => {
      setRoot(root);
      stubLayout(150, () => 400);
      const { panel } = renderDrawerAt("half");
      expect(panel).toHaveClass("bottom-sheet--half");
      expect(panel).not.toHaveAttribute("data-over-header");
      expect(panel).not.toHaveAttribute("data-tight");
      expect(
        document.querySelector(".bottom-sheet-resize-action"),
      ).not.toBeNull();
    },
  );

  it("reads the drawn detent in the slider and offers no Expand at Full", () => {
    setRoot(40);
    stubLayout(382);
    const { panel } = renderDrawerAt("half");
    expect(panel).toHaveClass("bottom-sheet--full");
    const range = document.querySelector<HTMLInputElement>(
      ".bottom-sheet-detent",
    );
    expect(range?.value).toBe("1");
    expect(range).toHaveAttribute("aria-valuetext", "Full height");
    expect(document.querySelector('[aria-label^="Expand"]')).toBeNull();
  });

  it("keeps a squeezed sheet at Full across a grab and gives the drag no Half stop", () => {
    setRoot(40);
    const seen: string[] = [];
    stubLayout(200, () => 0, {
      onPanelHeight: (panel) => seen.push(panel.className),
    });
    const { panel } = renderDrawerAt("half");
    expect(panel).toHaveClass("bottom-sheet--full");
    expect(panel).toHaveAttribute("data-over-header");
    const before = panel.className;
    seen.length = 0;
    const chrome = document.querySelector(".bottom-sheet-chrome") as Element;
    fireEvent(chrome, createEvent.pointerDown(chrome, { pointerId: 2 }));
    expect(panel.className).toBe(before);
    expect(panel).toHaveAttribute("data-over-header");
    expect(seen.some((cls) => cls.includes("bottom-sheet--half"))).toBe(false);
  });

  it("keeps the drawer of a lifted sheet when the slot changes", () => {
    setRoot(40);
    stubResizeObserver();
    stubLayout(150, () => 0, { lift: 80 });
    const { panel } = renderDrawerAt("half");
    expect(panel).toHaveClass("bottom-sheet--full");
    expect(panel).toHaveAttribute("data-over-header");
    expect(document.querySelector(".bottom-sheet-detent")).not.toBeNull();
    layout.slot = 152;
    const slot = document.querySelector(".bottom-sheet-root") as Element;
    act(() => {
      for (const ro of FakeResizeObserver.all) {
        if (ro.targets.includes(slot)) ro.fire(slot);
      }
    });
    expect(panel).toHaveClass("bottom-sheet--full");
    expect(document.querySelector(".bottom-sheet-detent")).not.toBeNull();
  });

  it("measures a drag's Half stop without the lift and puts the lift back", () => {
    setRoot(40);
    const seen: { cls: string; lifted: boolean }[] = [];
    stubLayout(150, () => 0, {
      lift: 80,
      onPanelHeight: (panel) =>
        seen.push({
          cls: panel.className,
          lifted: panel.hasAttribute("data-over-header"),
        }),
    });
    const { panel } = renderDrawerAt("peek", ["peek", "half"]);
    expect(panel).toHaveAttribute("data-over-header");
    seen.length = 0;
    const chrome = document.querySelector(".bottom-sheet-chrome") as Element;
    fireEvent(chrome, createEvent.pointerDown(chrome, { pointerId: 3 }));
    const half = seen.filter((entry) =>
      entry.cls.includes("bottom-sheet--half"),
    );
    expect(half.length).toBeGreaterThan(0);
    expect(half.every((entry) => !entry.lifted)).toBe(true);
    expect(panel).toHaveAttribute("data-over-header");
    expect(panel).toHaveClass("bottom-sheet--peek");
  });

  it("drops the drawer of a slot where every detent is as tall as the slot", () => {
    setRoot(16);
    stubLayout(60, () => 0, { half: (slot) => slot });
    renderDrawerAt("half", ["half", "full"]);
    expect(document.querySelector(".bottom-sheet-detent")).toBeNull();
    expect(document.querySelector(".bottom-sheet-grabber")).toBeNull();
    expect(document.querySelector(".bottom-sheet-resize-action")).toBeNull();
  });

  it("measures Half from the CSS, so a Half that the short-screen rule keeps tall does not squeeze", () => {
    setRoot(40);
    stubLayout(290, () => 0, { half: (slot) => slot * 0.9 });
    const { panel } = renderDrawerAt("half");
    expect(panel).toHaveClass("bottom-sheet--half");
    expect(panel).not.toHaveAttribute("data-tight");
  });

  it("offers a single upper stop when Half and Full have the same height", () => {
    setRoot(32);
    stubLayout(253, () => 130, { half: (slot) => slot });
    const { onDetentChange } = renderDrawerAt("half");

    expect(screen.queryByRole("button", { name: /expand/i })).toBeNull();
    const slider = screen.getByLabelText("Sheet height");
    expect(slider).toHaveAttribute("max", "1");
    expect(slider).toHaveAttribute("aria-valuetext", "Full height");
    fireEvent.click(screen.getByRole("button", { name: "Collapse to strip" }));
    expect(onDetentChange).toHaveBeenCalledWith("peek");
  });

  it("does not lift over the header when the viewport is landscape, but still opens at Full", () => {
    setRoot(40);
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query.includes("landscape"),
    }));
    stubLayout(150, () => 0, { lift: 80 });
    const { panel } = renderDrawerAt("half");
    expect(panel).toHaveClass("bottom-sheet--full");
    expect(panel).toHaveAttribute("data-tight");
    expect(panel).not.toHaveAttribute("data-over-header");
  });

  it("folds Half into Full for the slider and the buttons while Half is squeezed", () => {
    setRoot(40);
    stubLayout(382);
    const { onDetentChange } = renderDrawerAt("half");
    const range = document.querySelector<HTMLInputElement>(
      ".bottom-sheet-detent",
    ) as HTMLInputElement;
    expect(range.max).toBe("1");
    expect(range.value).toBe("1");
    fireEvent.change(range, { target: { value: "0" } });
    expect(onDetentChange).toHaveBeenCalledWith("peek");
  });

  it("keeps the lift and the drawer at Peek, where Expand names the height it opens", () => {
    setRoot(40);
    stubLayout(150, () => 0, { lift: 80 });
    const { panel, onDetentChange } = renderDrawerAt("peek");
    expect(panel).toHaveClass("bottom-sheet--peek");
    expect(panel).toHaveAttribute("data-over-header");
    expect(document.querySelector(".bottom-sheet-detent")).not.toBeNull();
    const expand = document.querySelector<HTMLElement>(
      '[aria-label="Expand to full height"]',
    );
    expect(expand).not.toBeNull();
    fireEvent.click(expand as HTMLElement);
    expect(onDetentChange).toHaveBeenCalledWith("full");
  });

  it("hands focus to Close when the Expand that was pressed leaves", () => {
    setRoot(40);
    stubLayout(382);
    let detent: "peek" | "half" | "full" = "peek";
    const view = (
      <BottomSheet
        open
        onClose={() => undefined}
        backgroundPolicy="interactive"
        title="Invite"
        size={detent}
        drawer={{
          detents: ["peek", "half", "full"],
          detent,
          onDetentChange: (next) => {
            detent = next;
          },
          label: "Sheet height",
        }}
      >
        <p>body</p>
      </BottomSheet>
    );
    const { rerender } = render(view);
    const expand = document.querySelector<HTMLElement>(
      '[aria-label="Expand to full height"]',
    ) as HTMLElement;
    expand.focus();
    expect(document.activeElement).toBe(expand);
    fireEvent.click(expand);
    rerender(
      <BottomSheet
        open
        onClose={() => undefined}
        backgroundPolicy="interactive"
        title="Invite"
        size={detent}
        drawer={{
          detents: ["peek", "half", "full"],
          detent,
          onDetentChange: () => undefined,
          label: "Sheet height",
        }}
      >
        <p>body</p>
      </BottomSheet>,
    );
    expect(document.querySelector(".bottom-sheet-resize-action")).toBeNull();
    expect(document.activeElement).toBe(
      document.querySelector(".dialog-close"),
    );
  });

  describe("tight header with the buttons hidden", () => {
    const TOUCH = 110;
    const shown = 250;
    const chromeHeight = (panel: HTMLElement) =>
      panel.querySelector(".bottom-sheet-resize-action")
        ? shown
        : shown - TOUCH;

    beforeEach(() => stubResizeObserver());

    function fire() {
      const slot = document.querySelector(".bottom-sheet-root") as Element;
      act(() => {
        for (const ro of FakeResizeObserver.all) {
          if (ro.targets.includes(slot)) ro.fire(slot);
        }
      });
    }

    it("stays tight across repeated measures when hiding the buttons shrinks the header", () => {
      setRoot(40);
      stubLayout(660, chromeHeight);
      const { panel } = renderDrawerAt("half");
      const states = new Set<string>();
      for (let i = 0; i < 12; i++) {
        fire();
        states.add(`${panel.className}|${panel.hasAttribute("data-tight")}`);
      }
      expect(states.size).toBe(1);
      expect([...states][0]).toContain("bottom-sheet--full|true");
      expect(document.querySelector(".bottom-sheet-resize-action")).toBeNull();
    });

    it("returns to Half once the slot grows by a touch row", () => {
      setRoot(40);
      stubLayout(660, chromeHeight);
      const { panel } = renderDrawerAt("half");
      expect(panel).toHaveClass("bottom-sheet--full");
      layout.slot = 900;
      fire();
      expect(panel).toHaveClass("bottom-sheet--half");
      expect(panel).not.toHaveAttribute("data-tight");
      for (let i = 0; i < 6; i++) fire();
      expect(panel).toHaveClass("bottom-sheet--half");
    });
  });
});
