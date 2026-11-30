import {
  act,
  cleanup,
  createEvent,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Sheet } from "../system/Sheet";
import { stubRaf } from "../test/raf";
import { BottomSheet, type DrawerDetent } from "./BottomSheet";

const ATTR = "data-detent-motion";

type Fake = { transitionProperty: string; finished: Promise<unknown> };

function fakeTransition(): { fake: Fake; finish: () => void } {
  let finish: () => void = () => undefined;
  const finished = new Promise<unknown>((resolve) => {
    finish = () => resolve(undefined);
  });
  return { fake: { transitionProperty: "height", finished }, finish };
}

function stubAnimations(list: () => Fake[]) {
  Object.defineProperty(HTMLElement.prototype, "getAnimations", {
    configurable: true,
    value: () => list(),
  });
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  Reflect.deleteProperty(HTMLElement.prototype, "getAnimations");
  vi.restoreAllMocks();
});

function Host({
  start,
  animateDetent = true,
  open = true,
}: {
  start: DrawerDetent;
  animateDetent?: boolean;
  open?: boolean;
}) {
  const [detent, setDetent] = useState<DrawerDetent>(start);
  return (
    <>
      <button type="button" onClick={() => setDetent("full")}>
        to full
      </button>
      <button type="button" onClick={() => setDetent("half")}>
        to half
      </button>
      <button type="button" onClick={() => setDetent("peek")}>
        to peek
      </button>
      <BottomSheet
        open={open}
        onClose={() => undefined}
        backgroundPolicy="interactive"
        title="Steps"
        animateDetent={animateDetent}
        drawer={{
          detents: ["peek", "half", "full"],
          detent,
          onDetentChange: setDetent,
          label: "Sheet height",
        }}
      >
        <p>body</p>
      </BottomSheet>
    </>
  );
}

const dialog = () => screen.getByRole("dialog", { name: "Steps" });
const press = (name: string) =>
  act(() => {
    fireEvent.click(screen.getByRole("button", { name }));
  });

describe("BottomSheet animateDetent", () => {
  it("arms on a half to full swap and clears on the next frame when nothing animates", () => {
    const raf = stubRaf();
    render(<Host start="half" />);
    expect(dialog()).not.toHaveAttribute(ATTR);
    press("to full");
    expect(dialog()).toHaveAttribute(ATTR);
    act(() => raf.fire(16));
    return Promise.resolve().then(() => {
      expect(dialog()).not.toHaveAttribute(ATTR);
    });
  });

  it("holds the attribute until the height transition has finished", async () => {
    const raf = stubRaf();
    const { fake, finish } = fakeTransition();
    stubAnimations(() => [fake]);
    render(<Host start="full" />);
    press("to half");
    expect(dialog()).toHaveAttribute(ATTR);
    act(() => raf.fire(16));
    await Promise.resolve();
    expect(dialog()).toHaveAttribute(ATTR);
    await act(async () => {
      finish();
      await fake.finished;
    });
    expect(dialog()).not.toHaveAttribute(ATTR);
  });

  it("does not arm on first open or on reopen", () => {
    stubRaf();
    const { rerender } = render(<Host start="half" />);
    expect(dialog()).not.toHaveAttribute(ATTR);
    rerender(<Host start="half" open={false} />);
    rerender(<Host start="half" open />);
    expect(dialog()).not.toHaveAttribute(ATTR);
  });

  it("does not arm for a swap to or from the strip", () => {
    stubRaf();
    render(<Host start="peek" />);
    press("to half");
    expect(dialog()).not.toHaveAttribute(ATTR);
    press("to peek");
    expect(dialog()).not.toHaveAttribute(ATTR);
  });

  it("does not arm while the sheet is dragged or settling", () => {
    stubRaf();
    render(<Host start="half" />);
    dialog().setAttribute("data-drawer-motion", "settle");
    press("to full");
    expect(dialog()).not.toHaveAttribute(ATTR);
  });

  it("does not arm without animateDetent", () => {
    stubRaf();
    render(<Host start="half" animateDetent={false} />);
    press("to full");
    expect(dialog()).not.toHaveAttribute(ATTR);
  });

  it("drops the attribute before a grab measures the detents", () => {
    stubRaf();
    render(<Host start="half" />);
    press("to full");
    expect(dialog()).toHaveAttribute(ATTR);
    const seen: boolean[] = [];
    const replace = dialog().classList.replace.bind(dialog().classList);
    vi.spyOn(dialog().classList, "replace").mockImplementation(
      (from: string, to: string) => {
        seen.push(dialog().hasAttribute(ATTR));
        return replace(from, to);
      },
    );
    const chrome = document.querySelector(".bottom-sheet-chrome") as Element;
    const down = createEvent.pointerDown(chrome, {
      pointerId: 3,
      clientY: 300,
    });
    fireEvent(chrome, down);
    expect(seen.length).toBeGreaterThan(0);
    expect(seen.every((armed) => !armed)).toBe(true);
    expect(dialog()).not.toHaveAttribute(ATTR);
    expect(dialog()).toHaveAttribute("data-drawer-motion", "drag");
  });
});

describe("system Sheet bottom form", () => {
  it("animates a controlled detent swap", () => {
    stubRaf();
    function Controlled() {
      const [detent, setDetent] = useState<DrawerDetent>("full");
      return (
        <Sheet
          form="bottom"
          title="Advanced steps"
          onClose={() => undefined}
          detent={detent}
          onDetentChange={setDetent}
        >
          <button type="button" onClick={() => setDetent("half")}>
            go
          </button>
        </Sheet>
      );
    }
    render(<Controlled />);
    const panel = screen.getByRole("dialog", { name: "Advanced steps" });
    expect(panel).not.toHaveAttribute(ATTR);
    press("go");
    expect(panel).toHaveAttribute(ATTR);
  });
});
