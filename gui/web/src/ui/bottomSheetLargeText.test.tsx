import {
  act,
  cleanup,
  createEvent,
  fireEvent,
  render,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import { BottomSheet, LARGE_TEXT_ROOT_PX } from "./BottomSheet";

/**
 * At 250% and 300% text the header (title and three touch-min buttons) fills the
 * Half detent and the body is 0 px tall (#3787). A drawer whose slot cannot leave
 * a touch row of body under the header at Half therefore sits at Full. jsdom has
 * no layout, so the slot height (the `.bottom-sheet-root` box), the header height
 * and the root font size are the inputs this test sets.
 */
interface Layout {
  slot: number;
  chrome: (panel: HTMLElement) => number;
  onPanelHeight?: (panel: HTMLElement) => void;
}

const layout: Layout = { slot: 0, chrome: () => 0 };

function heightOf(el: HTMLElement): number {
  if (el.classList.contains("bottom-sheet-root")) return layout.slot;
  if (el.classList.contains("bottom-sheet-chrome")) {
    const panel = el.closest<HTMLElement>(".bottom-sheet");
    return panel ? layout.chrome(panel) : 0;
  }
  if (el.classList.contains("bottom-sheet")) layout.onPanelHeight?.(el);
  return 0;
}

function stubLayout(
  slot: number,
  chrome: Layout["chrome"] = () => 0,
  onPanelHeight?: Layout["onPanelHeight"],
) {
  layout.slot = slot;
  layout.chrome = chrome;
  layout.onPanelHeight = onPanelHeight;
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
      const h = this.classList.contains("bottom-sheet-root") ? layout.slot : 0;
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

function renderDrawerAt(detent: "peek" | "half" | "full") {
  const onDetentChange = vi.fn();
  render(
    <BottomSheet
      open
      onClose={() => undefined}
      backgroundPolicy="interactive"
      title="Invite"
      size={detent}
      drawer={{
        detents: ["peek", "half", "full"],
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

  it("keeps Half at the default text size in the same slot", () => {
    setRoot(16);
    stubLayout(382);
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

  it("leaves a Peek drawer at Peek at large text", () => {
    setRoot(40);
    stubLayout(382);
    const { panel } = renderDrawerAt("peek");
    expect(panel).toHaveClass("bottom-sheet--peek");
  });

  it("keeps the threshold at 200% of the default root size", () => {
    expect(LARGE_TEXT_ROOT_PX).toBe(32);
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
    expect(range?.value).toBe("2");
    expect(range).toHaveAttribute("aria-valuetext", "Full height");
    expect(document.querySelector('[aria-label^="Expand"]')).toBeNull();
  });

  it("keeps a Half drawer drawn as Full at Full across a grab and measures Half against the real Half rule", () => {
    setRoot(40);
    const seen: { cls: string; lifted: boolean }[] = [];
    stubLayout(
      200,
      () => 0,
      (panel) =>
        seen.push({
          cls: panel.className,
          lifted: panel.hasAttribute("data-over-header"),
        }),
    );
    const { panel } = renderDrawerAt("half");
    expect(panel).toHaveClass("bottom-sheet--full");
    expect(panel).toHaveAttribute("data-over-header");
    const before = panel.className;
    seen.length = 0;
    const chrome = document.querySelector(".bottom-sheet-chrome") as Element;
    fireEvent(chrome, createEvent.pointerDown(chrome, { pointerId: 2 }));
    expect(panel.className).toBe(before);
    expect(panel).toHaveClass("bottom-sheet--full");
    expect(panel).not.toHaveClass("bottom-sheet--half");
    const half = seen.filter((s) => s.cls.includes("bottom-sheet--half"));
    expect(half.length).toBeGreaterThan(0);
    expect(half.every((s) => !s.lifted)).toBe(true);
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
