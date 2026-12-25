import {
  act,
  cleanup,
  createEvent,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Profiler, StrictMode, useLayoutEffect, useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import {
  dragInterrupts,
  pageRotations,
  resetViewport,
  trackInterruptSignals,
} from "../test/pageInterrupts";
import { stubRaf } from "../test/raf";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import { BottomSheet } from "./BottomSheet";
import { Dialog } from "./Dialog";
import { focusInnermostOverlay } from "./modalGate";

describe("BottomSheet", () => {
  it("makes stowed controls inert and restores them when the sheet returns", () => {
    const props = {
      open: true,
      onClose: vi.fn(),
      title: "Inspector",
      backgroundPolicy: "interactive" as const,
    };
    const { rerender } = render(
      <BottomSheet {...props} stowed>
        <button type="button">Undo</button>
      </BottomSheet>,
    );
    const root = document.querySelector(".bottom-sheet-root");
    expect(root).toHaveAttribute("inert");
    expect(root).toHaveTextContent("Undo");
    rerender(
      <BottomSheet {...props} stowed={false}>
        <button type="button">Undo</button>
      </BottomSheet>,
    );
    expect(root).not.toHaveAttribute("inert");
    expect(root).toHaveTextContent("Undo");
    rerender(
      <BottomSheet {...props}>
        <button type="button">Undo</button>
      </BottomSheet>,
    );
    expect(root).not.toHaveAttribute("inert");
  });

  it("renders its resize and close controls in the header", async () => {
    render(
      <BottomSheet
        open
        onClose={() => undefined}
        backgroundPolicy="interactive"
        title="Trim start"
        drawer={{
          detents: ["peek", "half"],
          detent: "peek",
          onDetentChange: vi.fn(),
          label: "Sheet height",
        }}
      >
        <p>Body</p>
      </BottomSheet>,
    );
    expectTip(
      screen.getByRole("button", { name: "Expand to half height" }),
      "Expand to half height",
    );
    expect(screen.getByRole("button", { name: "Close" })).toBeVisible();
    await expectNoA11yViolations(document.body);
  });

  it("opens from its trigger, toggles controlled sizing, and restores focus on close and Escape", async () => {
    const user = userEvent.setup();
    const onExpandedChange = vi.fn();
    function ControlledSheet() {
      const [open, setOpen] = useState(false);
      const [expanded, setExpanded] = useState(false);
      return (
        <>
          <button type="button" onClick={() => setOpen(true)}>
            Open inspector
          </button>
          <BottomSheet
            open={open}
            onClose={() => setOpen(false)}
            backgroundPolicy="interactive"
            title="Inspector"
            expanded={expanded}
            onExpandedChange={(next) => {
              onExpandedChange(next);
              setExpanded(next);
            }}
          >
            <p>Inspector details</p>
          </BottomSheet>
        </>
      );
    }

    render(<ControlledSheet />);
    const trigger = screen.getByRole("button", { name: "Open inspector" });
    await user.click(trigger);
    const dialog = screen.getByRole("dialog", { name: "Inspector" });
    const close = screen.getByRole("button", { name: "Close" });
    await waitFor(() => expect(close).toHaveFocus());
    expect(dialog).toHaveClass("bottom-sheet--half");
    expect(dialog.querySelector(".bottom-sheet-grab")).toBeNull();

    await user.click(screen.getByRole("button", { name: "Expand" }));
    expect(onExpandedChange).toHaveBeenLastCalledWith(true);
    expect(dialog).toHaveClass("bottom-sheet--full");
    await expectNoA11yViolations(dialog);
    await user.click(screen.getByRole("button", { name: "Collapse" }));
    expect(onExpandedChange).toHaveBeenLastCalledWith(false);
    expect(dialog).toHaveClass("bottom-sheet--half");
    await expectNoA11yViolations(dialog);

    await user.click(close);
    await waitFor(() => expect(trigger).toHaveFocus());
    expect(screen.queryByRole("dialog", { name: "Inspector" })).toBeNull();

    await user.click(trigger);
    await user.keyboard("{Escape}");
    await waitFor(() => expect(trigger).toHaveFocus());
    expect(screen.queryByRole("dialog", { name: "Inspector" })).toBeNull();
  });

  it("renders nothing when closed", () => {
    const { container } = render(
      <BottomSheet
        open={false}
        onClose={() => undefined}
        backgroundPolicy="interactive"
        title="Details"
      >
        <p>Body</p>
      </BottomSheet>,
    );
    expect(container.querySelector(".bottom-sheet")).toBeNull();
    expect(document.querySelector(".bottom-sheet")).toBeNull();
  });

  it("shows dialog with close and is axe-clean", async () => {
    const onClose = vi.fn();
    render(
      <BottomSheet
        open
        onClose={onClose}
        backgroundPolicy="interactive"
        title="Details"
      >
        <p>Body content</p>
      </BottomSheet>,
    );
    const dialog = screen.getByRole("dialog", { name: "Details" });
    expect(dialog).toBeTruthy();
    await expectNoA11yViolations(dialog);
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(onClose).toHaveBeenCalled();
  });

  it("dismisses on Escape", async () => {
    const onClose = vi.fn();
    render(
      <BottomSheet
        open
        onClose={onClose}
        backgroundPolicy="interactive"
        title="Details"
      >
        <p>Body</p>
      </BottomSheet>,
    );
    await userEvent.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalled();
  });

  it("lets the canvas receive input with an interactive background", async () => {
    const onClose = vi.fn();
    const onCanvasClick = vi.fn();
    render(
      <>
        <button type="button" onClick={onCanvasClick}>
          Timeline canvas
        </button>
        <BottomSheet
          open
          onClose={onClose}
          backgroundPolicy="interactive"
          title="Inspector"
        >
          <p>Inspector body</p>
        </BottomSheet>
      </>,
    );
    const scrim = document.querySelector(
      ".bottom-sheet-scrim--interactive",
    ) as HTMLElement;
    expect(scrim.getAttribute("aria-hidden")).toBe("true");
    expect(scrim.classList).toContain("bottom-sheet-scrim--interactive");
    await userEvent.click(
      screen.getByRole("button", { name: "Timeline canvas" }),
    );
    expect(onCanvasClick).toHaveBeenCalledOnce();
    expect(onClose).not.toHaveBeenCalled();
    await expectNoA11yViolations(
      screen.getByRole("dialog", { name: "Inspector" }),
    );
  });

  it("leaves the timeline undimmed at the strip and dims it at half and full", () => {
    const scrimClear = () =>
      document
        .querySelector(".bottom-sheet-scrim--interactive")
        ?.classList.contains("bottom-sheet-scrim--clear");
    const sheet = (size: "peek" | "half" | "full") => (
      <BottomSheet
        open
        onClose={() => undefined}
        backgroundPolicy="interactive"
        title="Inspector"
        size={size}
      >
        <p>Inspector body</p>
      </BottomSheet>
    );
    const { rerender } = render(sheet("peek"));
    expect(scrimClear()).toBe(true);
    rerender(sheet("half"));
    expect(scrimClear()).toBe(false);
    rerender(sheet("full"));
    expect(scrimClear()).toBe(false);
  });

  it("keeps the dismiss scrim interactive for confirmations", async () => {
    const onClose = vi.fn();
    render(
      <BottomSheet
        open
        onClose={onClose}
        backgroundPolicy="dismiss"
        title="Confirm blade cut"
      >
        <p>Confirm this cut?</p>
      </BottomSheet>,
    );
    await expectNoA11yViolations(
      screen.getByRole("dialog", { name: "Confirm blade cut" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("keeps fixed sheets closable without a resize action or drag cue", async () => {
    render(
      <BottomSheet
        open
        onClose={() => undefined}
        backgroundPolicy="dismiss"
        title="Fixed confirmation"
      >
        <p>Confirm this action?</p>
      </BottomSheet>,
    );
    const dialog = screen.getByRole("dialog", { name: "Fixed confirmation" });
    expect(screen.getByRole("button", { name: "Close" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Expand" })).toBeNull();
    expect(dialog.querySelector(".bottom-sheet-grab")).toBeNull();
    await expectNoA11yViolations(dialog);
  });

  describe("as a swipeable drawer (#1051 round 4b)", () => {
    let commits = 0;
    function Drawer({ start = "peek" }: { start?: "peek" | "half" | "full" }) {
      const [detent, setDetent] = useState<"peek" | "half" | "full">(start);
      return (
        <Profiler id="sheet" onRender={() => (commits += 1)}>
          <BottomSheet
            open
            onClose={() => undefined}
            backgroundPolicy="interactive"
            title="Trim start"
            drawer={{
              detents: ["peek", "half", "full"],
              detent,
              onDetentChange: setDetent,
              label: "Inspector height",
            }}
          >
            <p>{detent}</p>
          </BottomSheet>
        </Profiler>
      );
    }
    const chrome = () =>
      document.querySelector(".bottom-sheet-chrome") as HTMLElement;
    const dialog = () => screen.getByRole("dialog", { name: "Trim start" });
    it("shows the top of the strip again when collapsed, not the scroll it had open (#1762)", async () => {
      const user = userEvent.setup();
      render(<Drawer start="full" />);
      const body = document.querySelector(".bottom-sheet-body") as HTMLElement;
      body.scrollTop = 184;
      await user.click(
        screen.getByRole("button", { name: "Collapse to strip" }),
      );
      expect(screen.getByText("peek")).toBeInTheDocument();
      expect(body.scrollTop).toBe(0);
    });
    it("keeps the scroll when the detents shrink to full under a sheet already at full", () => {
      function Shrink({ detents }: { detents: ("half" | "full")[] }) {
        return (
          <BottomSheet
            open
            onClose={() => undefined}
            backgroundPolicy="interactive"
            title="Trim start"
            drawer={{
              detents,
              detent: "full",
              onDetentChange: () => undefined,
              label: "Inspector height",
            }}
          >
            <p>body</p>
          </BottomSheet>
        );
      }
      const { rerender } = render(<Shrink detents={["half", "full"]} />);
      const body = document.querySelector(".bottom-sheet-body") as HTMLElement;
      body.scrollTop = 184;
      rerender(<Shrink detents={["full"]} />);
      expect(body.scrollTop).toBe(184);
    });
    /** A 600px slot: strip 100, half 300, full 600; the header is 50. */
    function layOut() {
      const height = (el: HTMLElement) => {
        if (el.classList.contains("bottom-sheet-chrome")) return 50;
        if (!el.classList.contains("bottom-sheet")) return 0;
        if (el.style.height === "100%") return 600;
        if (el.classList.contains("bottom-sheet--full")) return 600;
        return el.classList.contains("bottom-sheet--half") ? 300 : 100;
      };
      const offset = vi
        .spyOn(HTMLElement.prototype, "offsetHeight", "get")
        .mockImplementation(function (this: HTMLElement) {
          return height(this);
        });
      const rect = vi
        .spyOn(Element.prototype, "getBoundingClientRect")
        .mockImplementation(function (this: Element) {
          const tall = this.classList.contains("bottom-sheet-root") ? 600 : 0;
          return DOMRect.fromRect({ width: 390, height: tall });
        });
      return () => {
        offset.mockRestore();
        rect.mockRestore();
      };
    }
    /** A pointer event at `t` ms: jsdom stamps events with the wall clock. */
    const pointer = (
      type: "pointerDown" | "pointerMove" | "pointerUp",
      y: number,
      t: number,
      pointerId = 5,
    ) => {
      const event = createEvent[type](chrome(), { pointerId, clientY: y });
      Object.defineProperty(event, "timeStamp", { value: t });
      fireEvent(chrome(), event);
    };
    const press = (y: number, t: number, pointerId = 5) =>
      pointer("pointerDown", y, t, pointerId);
    const move = (y: number, t: number) => pointer("pointerMove", y, t);
    const lift = (y: number, t: number) => pointer("pointerUp", y, t);

    it("follows the finger by transform, a frame at a time, with no render", () => {
      const raf = stubRaf();
      const restore = layOut();
      try {
        render(<Drawer />);
        commits = 0;
        press(500, 1000);
        // The strip (100px) fills its 600px slot, drawn 500px down.
        expect(dialog().style.transform).toBe("translateY(500px)");
        move(470, 1016);
        move(440, 1032);
        expect(dialog().style.transform).toBe("translateY(500px)");
        raf.fire(1033);
        expect(dialog().style.transform).toBe("translateY(440px)");
        expect(commits).toBe(0);
      } finally {
        restore();
        vi.unstubAllGlobals();
      }
    });

    it("opens fully on a quick flick and lands a slow drag at the nearest detent", () => {
      const raf = stubRaf();
      const restore = layOut();
      try {
        render(<Drawer />);
        // 40px up in 30 ms: 1.33 px/ms coasts the 140px strip past full.
        press(500, 1000);
        move(490, 1010);
        move(470, 1020);
        move(460, 1030);
        lift(460, 1035);
        expect(dialog()).toHaveClass("bottom-sheet--full");
        raf.fire(1050);
        expect(dialog().style.transform).toBe("");

        // Down to 220px, held, then lifted: half (300) is nearest.
        cleanup();
        render(<Drawer />);
        press(500, 2000);
        move(450, 2200);
        move(400, 2400);
        move(380, 2600);
        lift(380, 2900);
        expect(dialog()).toHaveClass("bottom-sheet--half");
        raf.fire(2920);
        expect(dialog().style.transform).toBe("");
        expect(dialog().style.height).toBe("");
      } finally {
        restore();
        vi.unstubAllGlobals();
      }
    });

    describe("a page interrupt mid-swipe", () => {
      afterEach(() => {
        vi.restoreAllMocks();
        resetViewport();
      });

      const dragUp = (raf: ReturnType<typeof stubRaf>) => {
        render(<Drawer />);
        press(500, 1000);
        move(420, 1200);
        move(340, 1400);
        raf.fire(1401);
      };

      it.each(Object.entries(dragInterrupts))(
        "%s snaps the sheet back to its detent, and a later release does nothing",
        (_name, interrupt) => {
          const raf = stubRaf();
          const restore = layOut();
          try {
            dragUp(raf);
            expect(dialog().style.transform).toBe("translateY(340px)");
            interrupt();
            raf.fire(1450);
            expect(dialog().style.transform).toBe("");
            expect(dialog()).toHaveClass("bottom-sheet--peek");
            lift(340, 1500);
            raf.fire(1550);
            expect(dialog()).toHaveClass("bottom-sheet--peek");
            expect(dialog().style.transform).toBe("");
          } finally {
            restore();
            vi.unstubAllGlobals();
          }
        },
      );

      it("keeps the swipe through a height-only resize", () => {
        const raf = stubRaf();
        const restore = layOut();
        try {
          dragUp(raf);
          pageRotations.heightResize();
          lift(340, 2900);
          expect(dialog()).not.toHaveClass("bottom-sheet--peek");
        } finally {
          restore();
          vi.unstubAllGlobals();
        }
      });

      it("settles once on a normal release and leaves no live listeners", () => {
        const raf = stubRaf();
        const restore = layOut();
        try {
          const tracked = trackInterruptSignals();
          dragUp(raf);
          expect(tracked.registered()).toBeGreaterThan(0);
          lift(340, 2900);
          expect(dialog()).not.toHaveClass("bottom-sheet--peek");
          expect(tracked.live()).toBe(0);
        } finally {
          restore();
          vi.unstubAllGlobals();
        }
      });
    });

    it("drops a swipe a second finger joins", () => {
      const raf = stubRaf();
      const restore = layOut();
      try {
        render(<Drawer />);
        press(500, 1000);
        move(420, 1020);
        raf.fire(1021);
        expect(dialog().style.transform).toBe("translateY(420px)");
        press(300, 1030, 6);
        lift(420, 1040);
        raf.fire(1041);
        expect(dialog().style.transform).toBe("");
        expect(dialog()).toHaveClass("bottom-sheet--peek");
      } finally {
        restore();
        vi.unstubAllGlobals();
      }
    });

    describe("when the sheet stops being a drawer", () => {
      const sheet = (drawer: boolean, open = true) => (
        <BottomSheet
          open={open}
          onClose={() => undefined}
          backgroundPolicy="interactive"
          title="Trim start"
          drawer={
            drawer
              ? {
                  detents: ["peek", "half", "full"],
                  detent: "peek",
                  onDetentChange: () => undefined,
                  label: "Inspector height",
                }
              : undefined
          }
        >
          <p>Fields</p>
        </BottomSheet>
      );
      const dragStyles = () => ({
        motion: dialog().getAttribute("data-drawer-motion"),
        height: dialog().style.height,
        transform: dialog().style.transform,
      });
      const atRest = { motion: null, height: "", transform: "" };

      it("clears the drag styles a finger left on it", () => {
        const raf = stubRaf();
        const restore = layOut();
        try {
          const view = render(sheet(true));
          press(500, 1000);
          move(420, 1020);
          raf.fire(1021);
          expect(dragStyles()).toEqual({
            motion: "drag",
            height: "100%",
            transform: "translateY(420px)",
          });
          view.rerender(sheet(false));
          raf.fire(1100);
          expect(dragStyles()).toEqual(atRest);
        } finally {
          restore();
          vi.unstubAllGlobals();
        }
      });

      it("clears the drag styles when the sheet closes mid-drag, though it still has a drawer", () => {
        const raf = stubRaf();
        const restore = layOut();
        try {
          const view = render(sheet(true));
          const panel = dialog();
          press(500, 1000);
          move(420, 1020);
          raf.fire(1021);
          expect(panel.getAttribute("data-drawer-motion")).toBe("drag");
          view.rerender(sheet(true, false));
          raf.fire(1100);
          expect({
            motion: panel.getAttribute("data-drawer-motion"),
            height: panel.style.height,
            transform: panel.style.transform,
          }).toEqual(atRest);
        } finally {
          restore();
          vi.unstubAllGlobals();
        }
      });
    });

    it("keeps Expand and Collapse, and a named range for keys and screen readers", async () => {
      render(<Drawer start="half" />);
      expect(
        screen.getByRole("button", { name: "Expand to full height" }),
      ).toBeVisible();
      const range = screen.getByRole("slider", { name: "Inspector height" });
      expect(range).toHaveAttribute("aria-valuetext", "Half height");
      fireEvent.change(range, { target: { value: "2" } });
      expect(dialog()).toHaveClass("bottom-sheet--full");
      expect(screen.queryByRole("button", { name: /^Expand/ })).toBeNull();
      await userEvent.click(
        screen.getByRole("button", { name: "Collapse to strip" }),
      );
      expect(dialog()).toHaveClass("bottom-sheet--peek");
      await expectNoA11yViolations(dialog());
    });
  });

  it("peeks as a strip, expands one size up with named actions, and stows without keeping focus inside the inert sheet", async () => {
    const user = userEvent.setup();
    function Strip({ stowed }: { stowed: boolean }) {
      const [expanded, setExpanded] = useState(false);
      return (
        <BottomSheet
          open
          onClose={() => undefined}
          backgroundPolicy="interactive"
          title="Fade in"
          size="peek"
          expandedSize="half"
          expanded={expanded}
          onExpandedChange={setExpanded}
          resizeLabels={{
            expand: "Expand to the full inspector",
            collapse: "Collapse to the strip",
          }}
          stowed={stowed}
        >
          <p>300 ms</p>
        </BottomSheet>
      );
    }
    const { rerender } = render(<Strip stowed={false} />);
    const dialog = screen.getByRole("dialog", { name: "Fade in" });
    expect(dialog).toHaveClass("bottom-sheet--peek");
    await expectNoA11yViolations(dialog);
    await user.click(
      screen.getByRole("button", { name: "Expand to the full inspector" }),
    );
    expect(dialog).toHaveClass("bottom-sheet--half");
    const collapse = screen.getByRole("button", {
      name: "Collapse to the strip",
    });
    collapse.focus();
    rerender(<Strip stowed />);
    expect(dialog.closest(".bottom-sheet-root")).toHaveClass("is-stowed");
    expect(collapse).not.toHaveFocus();
    rerender(<Strip stowed={false} />);
    expect(dialog.closest(".bottom-sheet-root")).not.toHaveClass("is-stowed");
    await user.click(collapse);
    expect(dialog).toHaveClass("bottom-sheet--peek");
  });

  describe("with a confirm inside", () => {
    function Inspector({
      onCloseSheet = vi.fn(),
      onCloseConfirm = vi.fn(),
    }: {
      onCloseSheet?: () => void;
      onCloseConfirm?: () => void;
    }) {
      return (
        <BottomSheet
          open
          onClose={onCloseSheet}
          backgroundPolicy="interactive"
          title="Inspector"
        >
          <Dialog open onClose={onCloseConfirm} title="Remove the guest track?">
            <p>Its clips go too.</p>
          </Dialog>
        </BottomSheet>
      );
    }

    it("gives entry focus to a confirm rendered in the same commit", async () => {
      render(<Inspector />);
      const confirm = screen.getByRole("dialog", {
        name: "Remove the guest track?",
      });
      await waitFor(() =>
        expect(
          within(confirm).getByRole("button", { name: "Close" }),
        ).toHaveFocus(),
      );
    });

    it("closes only the confirm on Escape", () => {
      const onCloseSheet = vi.fn();
      const onCloseConfirm = vi.fn();
      render(
        <Inspector
          onCloseSheet={onCloseSheet}
          onCloseConfirm={onCloseConfirm}
        />,
      );
      fireEvent.keyDown(window, { key: "Escape" });
      expect(onCloseConfirm).toHaveBeenCalledOnce();
      expect(onCloseSheet).not.toHaveBeenCalled();
    });

    it("hands focus to a sheet that remounted behind the confirm once it closes", async () => {
      const user = userEvent.setup();
      let rotate = () => {};
      function RotatingInspector() {
        const [epoch, setEpoch] = useState(0);
        const [confirming, setConfirming] = useState(false);
        useLayoutEffect(() => {
          rotate = () => setEpoch((n) => n + 1);
        });
        return (
          <>
            <BottomSheet
              key={epoch}
              open
              onClose={vi.fn()}
              backgroundPolicy="interactive"
              title="Inspector"
            >
              <button type="button" onClick={() => setConfirming(true)}>
                Remove track
              </button>
            </BottomSheet>
            <Dialog
              open={confirming}
              onClose={() => setConfirming(false)}
              title="Remove the guest track?"
            >
              <p>Its clips go too.</p>
            </Dialog>
          </>
        );
      }
      render(<RotatingInspector />);
      await user.click(screen.getByRole("button", { name: "Remove track" }));
      const confirm = screen.getByRole("dialog", {
        name: "Remove the guest track?",
      });
      const confirmClose = within(confirm).getByRole("button", {
        name: "Close",
      });
      await waitFor(() => expect(confirmClose).toHaveFocus());
      act(() => rotate());
      expect(confirmClose).toHaveFocus();
      await user.keyboard("{Escape}");
      const sheet = screen.getByRole("dialog", { name: "Inspector" });
      expect(
        within(sheet).getByRole("button", { name: "Close" }),
      ).toHaveFocus();
    });
  });

  describe("as a column", () => {
    const drawer = {
      detents: ["peek", "half", "full"] as const,
      detent: "half" as const,
      onDetentChange: vi.fn(),
      label: "Inspector height",
    };

    it("renders in the shell's grid with no scrim, drawer or resize buttons", () => {
      const onExpandedChange = vi.fn();
      const shell = document.body.appendChild(
        Object.assign(document.createElement("div"), {
          className: "stage-frame",
          innerHTML: "<main></main>",
        }),
      );
      render(
        <BottomSheet
          open
          placement="column"
          onClose={vi.fn()}
          backgroundPolicy="interactive"
          title="Inspector"
          drawer={drawer}
          onExpandedChange={onExpandedChange}
        >
          <p>Fields</p>
        </BottomSheet>,
      );
      const dialog = screen.getByRole("dialog", { name: "Inspector" });
      expect(dialog.parentElement?.parentElement).toBe(shell);
      expect(dialog.parentElement?.previousElementSibling?.tagName).toBe(
        "MAIN",
      );
      expect(dialog).toHaveAttribute("aria-modal", "false");
      expect(dialog).toHaveClass("bottom-sheet", "bottom-sheet--column");
      expect(dialog.className).not.toMatch(/bottom-sheet--(half|full|peek)/);
      expect(document.querySelector(".bottom-sheet-root")).toBeNull();
      expect(document.querySelector(".bottom-sheet-scrim")).toBeNull();
      expect(screen.queryByRole("slider")).toBeNull();
      expect(
        screen.queryByRole("button", { name: /expand|collapse/i }),
      ).toBeNull();
      expect(within(dialog).getByText("Fields")).toBeVisible();
      shell.remove();
    });

    it("keeps the header, Close and Escape", async () => {
      const onClose = vi.fn();
      render(
        <BottomSheet
          open
          placement="column"
          onClose={onClose}
          backgroundPolicy="interactive"
          title="Inspector"
        >
          <p>Fields</p>
        </BottomSheet>,
      );
      expect(
        screen.getByRole("heading", { name: "Inspector" }),
      ).toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: "Close" }));
      expect(onClose).toHaveBeenCalledTimes(1);
      fireEvent.keyDown(window, { key: "Escape" });
      expect(onClose).toHaveBeenCalledTimes(2);
    });

    describe("across a placement flip", () => {
      function Draft() {
        const [value, setValue] = useState("");
        return (
          <label>
            Gain
            <input value={value} onChange={(e) => setValue(e.target.value)} />
          </label>
        );
      }
      const sheet = (
        placement: "sheet" | "column",
        onClose: () => void = vi.fn(),
      ) => (
        <BottomSheet
          open
          placement={placement}
          onClose={onClose}
          backgroundPolicy="interactive"
          title="Inspector"
        >
          <Draft />
        </BottomSheet>
      );
      const shell = () =>
        document.body.appendChild(
          Object.assign(document.createElement("div"), {
            className: "stage-frame",
            innerHTML: "<main></main>",
          }),
        );

      it("keeps one portal host through StrictMode replay and removes it after a placement flip", async () => {
        const grid = shell();
        const { rerender, unmount } = render(
          <StrictMode>{sheet("sheet")}</StrictMode>,
        );
        try {
          const input = screen.getByLabelText("Gain");
          const host = document.querySelector(".bottom-sheet-root");
          expect(document.querySelectorAll(".bottom-sheet-root")).toHaveLength(
            1,
          );
          await waitFor(() =>
            expect(screen.getByRole("button", { name: "Close" })).toHaveFocus(),
          );
          await userEvent.type(input, "-6");
          rerender(<StrictMode>{sheet("column")}</StrictMode>);
          expect(screen.getByLabelText("Gain")).toBe(input);
          expect(input).toHaveValue("-6");
          expect(document.querySelector(".bottom-sheet-column-host")).toBe(
            host,
          );
          unmount();
          expect(
            document.querySelector(
              ".bottom-sheet-root, .bottom-sheet-column-host",
            ),
          ).toBeNull();
        } finally {
          unmount();
          grid.remove();
        }
      });

      it("keeps the draft, the elements and the focus when the phone rotates and back", async () => {
        const grid = shell();
        const { rerender } = render(sheet("sheet"));
        const input = screen.getByLabelText("Gain");
        const dialog = screen.getByRole("dialog");
        await waitFor(() =>
          expect(screen.getByRole("button", { name: "Close" })).toHaveFocus(),
        );
        await userEvent.type(input, "-6");
        expect(input).toHaveFocus();

        rerender(sheet("column"));
        expect(screen.getByLabelText("Gain")).toBe(input);
        expect(screen.getByRole("dialog")).toBe(dialog);
        expect(input).toHaveValue("-6");
        expect(input).toHaveFocus();
        expect(dialog.parentElement?.parentElement).toBe(grid);
        expect(document.querySelector(".bottom-sheet-root")).toBeNull();
        expect(document.querySelector(".bottom-sheet-scrim")).toBeNull();

        rerender(sheet("sheet"));
        expect(screen.getByLabelText("Gain")).toBe(input);
        expect(input).toHaveValue("-6");
        expect(input).toHaveFocus();
        expect(dialog.parentElement).toBe(
          document.querySelector(".bottom-sheet-root"),
        );
        expect(
          document.querySelector(".bottom-sheet-root")?.parentElement,
        ).toBe(document.body);
        expect(document.querySelector(".bottom-sheet-scrim")).not.toBeNull();
        grid.remove();
      });

      it("keeps the body's scroll offset and the focus across a flip", async () => {
        const grid = shell();
        const { rerender } = render(sheet("sheet"));
        const input = screen.getByLabelText("Gain");
        const body = document.querySelector<HTMLElement>(".bottom-sheet-body");
        if (!body) throw new Error("no sheet body");
        let top = 0;
        Object.defineProperty(body, "scrollTop", {
          configurable: true,
          get: () => top,
          set: (value: number) => {
            top = value;
          },
        });
        const resetOnMove = (original: (...nodes: Node[]) => void) =>
          function (this: Element, ...nodes: Node[]) {
            original.apply(this, nodes);
            if (nodes.includes(body.parentElement?.parentElement as Node))
              top = 0;
          };
        const after = Element.prototype.after;
        const append = Element.prototype.append;
        Element.prototype.after = resetOnMove(after);
        Element.prototype.append = resetOnMove(append);
        try {
          await waitFor(() =>
            expect(screen.getByRole("button", { name: "Close" })).toHaveFocus(),
          );
          input.focus();
          top = 140;

          rerender(sheet("column"));
          expect(input).toHaveFocus();
          expect(top).toBe(140);

          rerender(sheet("sheet"));
          expect(input).toHaveFocus();
          expect(top).toBe(140);
        } finally {
          Element.prototype.after = after;
          Element.prototype.append = append;
          grid.remove();
        }
      });

      it("returns focus to the opener on Close after a flip", async () => {
        const grid = shell();
        function Host({ placement }: { placement: "sheet" | "column" }) {
          const [open, setOpen] = useState(false);
          return (
            <>
              <button type="button" onClick={() => setOpen(true)}>
                Open
              </button>
              <BottomSheet
                open={open}
                placement={placement}
                onClose={() => setOpen(false)}
                backgroundPolicy="interactive"
                title="Inspector"
              >
                <Draft />
              </BottomSheet>
            </>
          );
        }
        const { rerender } = render(<Host placement="sheet" />);
        const opener = screen.getByRole("button", { name: "Open" });
        await userEvent.click(opener);
        await screen.findByRole("dialog");
        rerender(<Host placement="column" />);
        act(() => {
          (document.activeElement as HTMLElement | null)?.blur();
          focusInnermostOverlay();
        });
        expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
        await userEvent.click(screen.getByRole("button", { name: "Close" }));
        await waitFor(() => expect(opener).toHaveFocus());
        expect(screen.queryByRole("dialog")).toBeNull();
        grid.remove();
      });
    });

    it("has no accessibility violations", async () => {
      const { container } = render(
        <BottomSheet
          open
          placement="column"
          onClose={vi.fn()}
          backgroundPolicy="interactive"
          title="Inspector"
        >
          <label>
            Gain
            <input type="number" />
          </label>
        </BottomSheet>,
      );
      await expectNoA11yViolations(container);
    });
  });
});

describe("BottomSheet in a slot with one real height (#4660)", () => {
  type Heights = { slot: number; peek: number; half: number; full: number };
  /** Stubs the layout jsdom lacks: the slot's height and each detent class's resting height. */
  function layOut(initial: Heights) {
    const heights = { ...initial };
    const spy = vi
      .spyOn(HTMLElement.prototype, "offsetHeight", "get")
      .mockImplementation(function (this: HTMLElement) {
        if (this.classList.contains("bottom-sheet-root")) return heights.slot;
        if (this.classList.contains("bottom-sheet--peek")) return heights.peek;
        if (this.classList.contains("bottom-sheet--half")) return heights.half;
        if (this.classList.contains("bottom-sheet--full")) return heights.full;
        return 0;
      });
    return {
      /** The slot changes size and its observer reports it. */
      resize(next: Partial<Heights>) {
        Object.assign(heights, next);
        const slot = document.querySelector(".bottom-sheet-root") as Element;
        act(() => FakeResizeObserver.of(slot).fire(slot));
      },
      restore: () => spy.mockRestore(),
    };
  }
  const ONE_STRIP: Heights = { slot: 88, peek: 88, half: 88, full: 88 };
  const THREE: Heights = { slot: 600, peek: 100, half: 300, full: 600 };

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  function Sheet({
    onDetentChange = vi.fn(),
    detent = "half",
  }: {
    onDetentChange?: (d: "peek" | "half" | "full") => void;
    detent?: "peek" | "half" | "full";
  }) {
    return (
      <BottomSheet
        open
        onClose={() => undefined}
        backgroundPolicy="interactive"
        title="Comments and takes"
        drawer={{
          detents: ["peek", "half", "full"],
          detent,
          onDetentChange,
          label: "Sheet height",
        }}
      >
        <p>Body</p>
      </BottomSheet>
    );
  }
  const controls = () =>
    document.querySelectorAll(
      ".bottom-sheet-resize-action, .bottom-sheet-detent, .bottom-sheet-grabber",
    );
  const dialog = () =>
    screen.getByRole("dialog", { name: "Comments and takes" });

  it("removes the resize buttons, the slider and the grabber when every detent is as tall as the slot", async () => {
    const onDetentChange = vi.fn();
    const lay = layOut(ONE_STRIP);
    try {
      render(<Sheet onDetentChange={onDetentChange} />);
      expect(controls()).toHaveLength(0);
      expect(screen.queryByRole("slider")).toBeNull();
      expect(screen.getByRole("button", { name: "Close" })).toBeVisible();
      expect(
        screen.getByRole("heading", { name: "Comments and takes" }),
      ).toBeVisible();
      // The parent's detent is untouched: the class still names it.
      expect(dialog()).toHaveClass("bottom-sheet--half");
      expect(onDetentChange).not.toHaveBeenCalled();
      expect(document.querySelector(".bottom-sheet-chrome--drawer")).toBeNull();
      await expectNoA11yViolations(dialog());
    } finally {
      lay.restore();
    }
  });

  it("keeps the controls when the detents differ", async () => {
    const lay = layOut(THREE);
    try {
      render(<Sheet />);
      expect(
        screen.getByRole("button", { name: "Collapse to strip" }),
      ).toBeVisible();
      expect(
        screen.getByRole("button", { name: "Expand to full height" }),
      ).toBeVisible();
      expect(
        screen.getByRole("slider", { name: "Sheet height" }),
      ).toBeVisible();
      await expectNoA11yViolations(dialog());
    } finally {
      lay.restore();
    }
  });

  it("keeps the controls when one detent is at least 1px different, however many are equal", () => {
    const lay = layOut({ slot: 88, peek: 60, half: 88, full: 88 });
    try {
      render(<Sheet />);
      expect(controls().length).toBeGreaterThan(0);
    } finally {
      lay.restore();
    }
    cleanup();
    const sub = layOut({ slot: 88, peek: 88, half: 88.4, full: 88 });
    try {
      render(<Sheet />);
      expect(controls()).toHaveLength(0);
    } finally {
      sub.restore();
    }
  });

  it("counts a difference of exactly 1px as different, and less than 1px as equal", () => {
    const one = layOut({ slot: 88, peek: 88, half: 89, full: 88 });
    try {
      render(<Sheet />);
      expect(controls().length).toBeGreaterThan(0);
    } finally {
      one.restore();
    }
    cleanup();
    const under = layOut({ slot: 88, peek: 88, half: 88.9, full: 88 });
    try {
      render(<Sheet />);
      expect(controls()).toHaveLength(0);
    } finally {
      under.restore();
    }
  });

  it("keeps the controls when nothing is laid out (a measure of 0 is unknown)", () => {
    const lay = layOut({ slot: 0, peek: 0, half: 0, full: 0 });
    try {
      render(<Sheet />);
      expect(controls().length).toBeGreaterThan(0);
    } finally {
      lay.restore();
    }
    cleanup();
    const noSlot = layOut({ slot: 0, peek: 88, half: 88, full: 88 });
    try {
      render(<Sheet />);
      expect(controls().length).toBeGreaterThan(0);
    } finally {
      noSlot.restore();
    }
  });

  it("moves focus to Close before removing the control that had it", async () => {
    stubResizeObserver();
    const lay = layOut(THREE);
    try {
      render(<Sheet />);
      const expand = screen.getByRole("button", {
        name: "Expand to full height",
      });
      expand.focus();
      expect(expand).toHaveFocus();
      lay.resize({ slot: 88, peek: 88, half: 88, full: 88 });
      expect(controls()).toHaveLength(0);
      expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
    } finally {
      lay.restore();
    }
  });

  it("moves focus to Close from the slider too, and leaves focus elsewhere alone", () => {
    stubResizeObserver();
    const lay = layOut(THREE);
    try {
      render(<Sheet />);
      screen.getByRole("slider", { name: "Sheet height" }).focus();
      lay.resize(ONE_STRIP);
      expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
    } finally {
      lay.restore();
    }
    cleanup();
    stubResizeObserver();
    const again = layOut(THREE);
    try {
      render(
        <>
          <input aria-label="Outside" />
          <Sheet />
        </>,
      );
      const outside = screen.getByLabelText("Outside");
      outside.focus();
      again.resize(ONE_STRIP);
      expect(outside).toHaveFocus();
    } finally {
      again.restore();
    }
  });

  it("brings the controls back, at the same detent, when the slot grows", () => {
    stubResizeObserver();
    const onDetentChange = vi.fn();
    const lay = layOut(ONE_STRIP);
    try {
      render(<Sheet onDetentChange={onDetentChange} />);
      expect(controls()).toHaveLength(0);
      lay.resize(THREE);
      expect(
        screen.getByRole("slider", { name: "Sheet height" }),
      ).toHaveAttribute("aria-valuetext", "Half height");
      expect(dialog()).toHaveClass("bottom-sheet--half");
      expect(
        screen.getByRole("button", { name: "Expand to full height" }),
      ).toBeVisible();
      expect(onDetentChange).not.toHaveBeenCalled();
    } finally {
      lay.restore();
    }
  });

  it("settles when the strip's height depends on the controls it would drop", () => {
    stubResizeObserver();
    // The strip is as tall as its content: with the controls its header is
    // tall enough to fill the 88px slot, without them it is 60px. Deciding on a
    // measure taken without them would bring them back, and so on.
    const spy = vi
      .spyOn(HTMLElement.prototype, "offsetHeight", "get")
      .mockImplementation(function (this: HTMLElement) {
        if (this.classList.contains("bottom-sheet-root")) return 88;
        if (this.classList.contains("bottom-sheet--peek")) {
          return this.querySelector(".bottom-sheet-resize-action") ? 88 : 60;
        }
        return this.classList.contains("bottom-sheet") ? 88 : 0;
      });
    try {
      let commits = 0;
      render(
        <Profiler id="sheet" onRender={() => (commits += 1)}>
          <Sheet />
        </Profiler>,
      );
      expect(controls()).toHaveLength(0);
      const settled = commits;
      const slot = document.querySelector(".bottom-sheet-root") as Element;
      // The slot reports the size it already had: nothing is decided again.
      act(() => FakeResizeObserver.of(slot).fire(slot));
      expect(commits).toBe(settled);
      expect(controls()).toHaveLength(0);
      expect(settled).toBeLessThan(6);
    } finally {
      spy.mockRestore();
    }
  });

  it("measures a slot that changed while fixed with the controls shown again", () => {
    stubResizeObserver();
    let slot = 88;
    const spy = vi
      .spyOn(HTMLElement.prototype, "offsetHeight", "get")
      .mockImplementation(function (this: HTMLElement) {
        if (this.classList.contains("bottom-sheet-root")) return slot;
        if (this.classList.contains("bottom-sheet--peek")) {
          return this.querySelector(".bottom-sheet-resize-action") ? slot : 60;
        }
        return this.classList.contains("bottom-sheet") ? slot : 0;
      });
    try {
      render(<Sheet />);
      expect(controls()).toHaveLength(0);
      slot = 100;
      const root = document.querySelector(".bottom-sheet-root") as Element;
      act(() => FakeResizeObserver.of(root).fire(root));
      expect(controls()).toHaveLength(0);
    } finally {
      spy.mockRestore();
    }
  });

  it("does not swipe when the sheet is fixed", () => {
    const onDetentChange = vi.fn();
    const lay = layOut(ONE_STRIP);
    try {
      render(<Sheet onDetentChange={onDetentChange} />);
      const chrome = document.querySelector(".bottom-sheet-chrome") as Element;
      for (const [type, y] of [
        ["pointerDown", 500],
        ["pointerMove", 300],
        ["pointerUp", 100],
      ] as const) {
        fireEvent(
          chrome,
          createEvent[type](chrome, { pointerId: 3, clientY: y }),
        );
      }
      expect(dialog()).not.toHaveAttribute("data-drawer-motion");
      expect(dialog().style.transform).toBe("");
      expect(onDetentChange).not.toHaveBeenCalled();
    } finally {
      lay.restore();
    }
  });

  it("measures the detents without leaving the trial class or height on the panel", () => {
    const lay = layOut(THREE);
    try {
      render(<Sheet detent="peek" />);
      expect(dialog()).toHaveClass("bottom-sheet--peek");
      expect(dialog().className).not.toMatch(/bottom-sheet--(half|full)/);
      expect(dialog().style.height).toBe("");
    } finally {
      lay.restore();
    }
  });
});
