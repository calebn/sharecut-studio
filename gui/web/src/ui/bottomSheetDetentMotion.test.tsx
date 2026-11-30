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

describe("BottomSheet animateDetent timing", () => {
  it("keeps the attribute for the second swap when the first one finishes", async () => {
    const raf = stubRaf();
    const first = fakeTransition();
    const second = fakeTransition();
    const queue = [first.fake, second.fake];
    stubAnimations(() => {
      const next = queue.shift();
      return next ? [next] : [];
    });
    render(<Host start="half" />);
    press("to full");
    act(() => raf.fire(16));
    press("to half");
    expect(dialog()).toHaveAttribute(ATTR);
    act(() => raf.fire(32));
    await act(async () => {
      first.finish();
      await first.fake.finished;
    });
    expect(dialog()).toHaveAttribute(ATTR);
    await act(async () => {
      second.finish();
      await second.fake.finished;
    });
    expect(dialog()).not.toHaveAttribute(ATTR);
  });

  it("writes nothing to a sheet that unmounted mid-ease", async () => {
    const raf = stubRaf();
    const { fake, finish } = fakeTransition();
    stubAnimations(() => [fake]);
    const { unmount } = render(<Host start="half" />);
    press("to full");
    const panel = dialog();
    act(() => raf.fire(16));
    expect(() => unmount()).not.toThrow();
    const remove = vi.spyOn(panel, "removeAttribute");
    await act(async () => {
      finish();
      await fake.finished;
    });
    expect(remove).not.toHaveBeenCalled();
  });

  it("cancels the pending frame when the sheet unmounts before it runs", () => {
    const raf = stubRaf();
    const { unmount } = render(<Host start="half" />);
    press("to full");
    expect(raf.pendingCount()).toBeGreaterThan(0);
    unmount();
    expect(raf.cancel).toHaveBeenCalled();
  });

  it("reads the drawn height before a grab clears the attribute", () => {
    stubRaf();
    render(<Host start="half" />);
    press("to full");
    const panel = dialog();
    const seen: boolean[] = [];
    vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockImplementation(
      function (this: HTMLElement) {
        if (this === panel) seen.push(panel.hasAttribute(ATTR));
        return 300;
      },
    );
    const chrome = document.querySelector(".bottom-sheet-chrome") as Element;
    fireEvent(chrome, createEvent.pointerDown(chrome, { pointerId: 3 }));
    expect(seen[0]).toBe(true);
    expect(seen.slice(1).every((armed) => !armed)).toBe(true);
  });
});

describe("system Sheet bottom form", () => {
  function Controlled({ animateDetent }: { animateDetent?: boolean }) {
    const [detent, setDetent] = useState<DrawerDetent>("full");
    return (
      <Sheet
        form="bottom"
        title="Advanced steps"
        onClose={() => undefined}
        detent={detent}
        onDetentChange={setDetent}
        animateDetent={animateDetent}
      >
        <button type="button" onClick={() => setDetent("half")}>
          go
        </button>
      </Sheet>
    );
  }

  it("does not arm a controlled detent swap by default", () => {
    stubRaf();
    render(<Controlled />);
    const panel = screen.getByRole("dialog", { name: "Advanced steps" });
    press("go");
    expect(panel).toHaveClass("bottom-sheet--half");
    expect(panel).not.toHaveAttribute(ATTR);
  });

  it("animates a controlled detent swap when asked", () => {
    stubRaf();
    render(<Controlled animateDetent />);
    const panel = screen.getByRole("dialog", { name: "Advanced steps" });
    expect(panel).not.toHaveAttribute(ATTR);
    press("go");
    expect(panel).toHaveAttribute(ATTR);
  });
});
