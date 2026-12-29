import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { type ComponentProps, Profiler } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { expectTip } from "../test/expectTip";
import {
  dragInterrupts,
  pageRotations,
  resetViewport,
  trackInterruptSignals,
} from "../test/pageInterrupts";
import { cancelInlineConfirm } from "../utils/inlineConfirmGate";
import { HOLD_TO_STOP_MS, RecordButton } from "./RecordButton";

/** The visible "Hold to stop" caption under a live Stop button. */
function caption(container: HTMLElement) {
  return container.querySelector(".sys-record-hint");
}

/** A pointer press released at once: too short to stop. */
function tap(button: HTMLElement) {
  fireEvent.pointerDown(button, { button: 0 });
  fireEvent.pointerUp(button);
}

type Props = Partial<ComponentProps<typeof RecordButton>>;

/**
 * Mounts a RecordButton and records the caption and status text of every
 * commit. Profiler's onRender runs in the layout phase, after the DOM is
 * updated and before passive effects, so it sees what a screen reader could
 * catch before an effect clears it. `rerender` and fireEvent flush effects, so
 * only this probe can tell a committed flash from a settled state.
 */
function mountProbed(props: Props) {
  const host = document.createElement("div");
  document.body.append(host);
  const seen: string[] = [];
  const onRender = () => {
    const el = host.querySelector(".sys-record-hint");
    const status = host.querySelector("[role=status]");
    if (el) {
      seen.push(
        `${el.hasAttribute("data-nudge") ? "nudge" : "rest"}|${status?.textContent ?? ""}`,
      );
    }
  };
  const tree = (next: Props) => (
    <Profiler id="rb" onRender={onRender}>
      <RecordButton
        face="live"
        onStart={vi.fn()}
        onStop={vi.fn()}
        {...props}
        {...next}
      />
    </Profiler>
  );
  const view = render(tree({}), { container: host });
  return {
    seen,
    rerender: (next: Props) => view.rerender(tree(next)),
    unmount: () => {
      view.unmount();
      host.remove();
    },
  };
}

function stale(seen: string[]) {
  return seen.filter((state) => state !== "rest|");
}

describe("RecordButton", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("a held Enter does not ask to stop, a fresh one does", () => {
    render(<RecordButton face="live" onStart={vi.fn()} onStop={vi.fn()} />);
    const stop = screen.getByRole("button", { name: "Stop take" });
    const keep = { name: "Keep recording" };
    fireEvent.keyDown(stop, { key: "Enter", repeat: true });
    expect(screen.queryByRole("button", keep)).toBeNull();
    fireEvent.keyDown(stop, { key: "Enter" });
    expect(screen.getByRole("button", keep)).toBeInTheDocument();
  });

  it("starts a take on a press when idle, and resumes when paused", () => {
    const onStart = vi.fn();
    const { rerender } = render(
      <RecordButton face="idle" onStart={onStart} onStop={vi.fn()} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Record" }));
    rerender(<RecordButton face="paused" onStart={onStart} onStop={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Resume recording" }));
    expect(onStart).toHaveBeenCalledTimes(2);
  });

  it("stops only after the full hold", () => {
    const onStop = vi.fn();
    render(<RecordButton face="live" onStart={vi.fn()} onStop={onStop} />);
    const button = screen.getByRole("button", { name: "Stop take" });
    fireEvent.pointerDown(button, { button: 0 });
    act(() => {
      vi.advanceTimersByTime(HOLD_TO_STOP_MS - 1);
    });
    expect(onStop).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it("ignores a pointer click whose press began before this button mounted", () => {
    const onStart = vi.fn();
    render(<RecordButton face="idle" onStart={onStart} onStop={vi.fn()} />);
    const button = screen.getByRole("button", { name: "Record" });
    fireEvent.click(button, { detail: 1 });
    expect(onStart).not.toHaveBeenCalled();

    fireEvent.pointerDown(button, { button: 0 });
    fireEvent.pointerUp(button);
    fireEvent.click(button, { detail: 1 });
    expect(onStart).toHaveBeenCalledTimes(1);
  });

  it("ignores the click from a press that began on another face", () => {
    const onStart = vi.fn();
    const { rerender } = render(
      <RecordButton face="live" onStart={onStart} onStop={vi.fn()} />,
    );
    const button = screen.getByRole("button", { name: "Stop take" });
    fireEvent.pointerDown(button, { button: 0 });
    rerender(<RecordButton face="paused" onStart={onStart} onStop={vi.fn()} />);
    fireEvent.pointerUp(button);
    fireEvent.click(button, { detail: 1 });
    expect(onStart).not.toHaveBeenCalled();
  });

  it("starts from a keyboard click, which has no press", () => {
    const onStart = vi.fn();
    render(<RecordButton face="idle" onStart={onStart} onStop={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Record" }), {
      detail: 0,
    });
    expect(onStart).toHaveBeenCalledTimes(1);
  });

  it("does not stop when the button becomes busy mid-hold", () => {
    const onStop = vi.fn();
    const { rerender } = render(
      <RecordButton face="live" onStart={vi.fn()} onStop={onStop} />,
    );
    fireEvent.pointerDown(screen.getByRole("button", { name: "Stop take" }), {
      button: 0,
    });
    rerender(
      <RecordButton face="live" busy onStart={vi.fn()} onStop={onStop} />,
    );
    act(() => {
      vi.advanceTimersByTime(HOLD_TO_STOP_MS);
    });
    expect(onStop).not.toHaveBeenCalled();
  });

  it("a second pointer does not restart the hold", () => {
    const onStop = vi.fn();
    render(<RecordButton face="live" onStart={vi.fn()} onStop={onStop} />);
    const button = screen.getByRole("button", { name: "Stop take" });
    fireEvent.pointerDown(button, { button: 0, pointerId: 1 });
    act(() => {
      vi.advanceTimersByTime(HOLD_TO_STOP_MS - 100);
    });
    fireEvent.pointerDown(button, { button: 0, pointerId: 2 });
    act(() => {
      vi.advanceTimersByTime(100);
    });
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it("a second pointer does not leave a hold running after release", () => {
    const onStop = vi.fn();
    render(<RecordButton face="live" onStart={vi.fn()} onStop={onStop} />);
    const button = screen.getByRole("button", { name: "Stop take" });
    fireEvent.pointerDown(button, { button: 0, pointerId: 1 });
    act(() => {
      vi.advanceTimersByTime(100);
    });
    fireEvent.pointerDown(button, { button: 0, pointerId: 2 });
    act(() => {
      vi.advanceTimersByTime(100);
    });
    fireEvent.pointerUp(button, { pointerId: 2 });
    act(() => {
      vi.advanceTimersByTime(HOLD_TO_STOP_MS * 2);
    });
    expect(onStop).not.toHaveBeenCalled();
  });

  it("an early release cancels, says to hold, then the emphasis goes", () => {
    const onStop = vi.fn();
    const { container } = render(
      <RecordButton face="live" onStart={vi.fn()} onStop={onStop} />,
    );
    const button = screen.getByRole("button", { name: "Stop take" });
    fireEvent.pointerDown(button, { button: 0 });
    act(() => {
      vi.advanceTimersByTime(200);
    });
    fireEvent.pointerUp(button);
    act(() => {
      vi.advanceTimersByTime(HOLD_TO_STOP_MS);
    });
    expect(onStop).not.toHaveBeenCalled();
    expect(caption(container)).toHaveAttribute("data-nudge");
    expect(caption(container)).toHaveTextContent("Hold to stop");
    expect(screen.getByRole("status")).toHaveTextContent("Hold to stop");
    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(caption(container)).not.toHaveAttribute("data-nudge");
    expect(caption(container)).toHaveTextContent("Hold to stop");
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });

  it("shows a Hold to stop caption at rest on the live face, and says nothing", () => {
    const { container } = render(
      <RecordButton face="live" onStart={vi.fn()} onStop={vi.fn()} />,
    );
    expect(screen.getByText("Hold to stop")).toBe(caption(container));
    expect(caption(container)).toHaveAttribute("aria-hidden", "true");
    expect(caption(container)).not.toHaveAttribute("data-nudge");
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });

  it("describes the live Stop button for keyboard and assistive tech", () => {
    render(<RecordButton face="live" onStart={vi.fn()} onStop={vi.fn()} />);
    const button = screen.getByRole("button", { name: "Stop take" });
    const id = button.getAttribute("aria-describedby");
    expect(id).toBeTruthy();
    const description = document.getElementById(id ?? "");
    expect(description).toHaveTextContent("Enter or Space");
    expect(description).toHaveTextContent("confirm");
    expect(description).not.toHaveTextContent("Hold to stop");
  });

  it("drops the emphasis when the take pauses and goes live again inside two seconds", () => {
    const { container, rerender } = render(
      <RecordButton face="live" onStart={vi.fn()} onStop={vi.fn()} />,
    );
    const button = screen.getByRole("button", { name: "Stop take" });
    tap(button);
    expect(screen.getByRole("status")).toHaveTextContent("Hold to stop");
    rerender(<RecordButton face="paused" onStart={vi.fn()} onStop={vi.fn()} />);
    act(() => {
      vi.advanceTimersByTime(500);
    });
    rerender(<RecordButton face="live" onStart={vi.fn()} onStop={vi.fn()} />);
    expect(caption(container)).not.toHaveAttribute("data-nudge");
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
    expect(caption(container)).toHaveTextContent("Hold to stop");
  });

  it.each(["Enter", " "])(
    "%j asks first, confirming stops, and the name stays Stop take",
    (key) => {
      const onStop = vi.fn();
      render(<RecordButton face="live" onStart={vi.fn()} onStop={onStop} />);
      const button = screen.getByRole("button", { name: "Stop take" });
      fireEvent.keyDown(button, { key });
      expect(onStop).not.toHaveBeenCalled();
      const confirm = screen.getByRole("group", { name: /stop this take/i });
      expect(button).toHaveAccessibleName("Stop take");
      fireEvent.click(
        within(confirm).getByRole("button", { name: "Stop take" }),
      );
      expect(onStop).toHaveBeenCalledTimes(1);
      expect(button).toHaveAccessibleName("Stop take");
    },
  );

  it("[GUARD] never commits a stale emphasis when a take pauses and goes live again", () => {
    const view = mountProbed({});
    tap(screen.getByRole("button", { name: "Stop take" }));
    expect(view.seen.at(-1)).toBe("nudge|Hold to stop");
    view.seen.length = 0;
    view.rerender({ face: "paused" });
    view.rerender({ face: "live" });
    expect(view.seen.length).toBeGreaterThan(0);
    expect(stale(view.seen)).toEqual([]);
    view.unmount();
  });

  it("never commits the emphasis in the commit that goes busy", () => {
    const view = mountProbed({});
    tap(screen.getByRole("button", { name: "Stop take" }));
    view.seen.length = 0;
    view.rerender({ busy: true });
    expect(view.seen.length).toBeGreaterThan(0);
    expect(stale(view.seen)).toEqual([]);
    view.unmount();
  });

  it("never commits the emphasis in the commit where busy clears after a release that landed while busy", () => {
    const view = mountProbed({});
    const button = screen.getByRole("button", { name: "Stop take" });
    fireEvent.pointerDown(button, { button: 0 });
    view.rerender({ busy: true });
    fireEvent.pointerUp(button);
    view.seen.length = 0;
    view.rerender({ busy: false });
    expect(view.seen.length).toBeGreaterThan(0);
    expect(stale(view.seen)).toEqual([]);
    view.unmount();
  });

  it("a stopped take does not leave the emphasis on the next one (keyboard path)", () => {
    const onStop = vi.fn();
    const { container, rerender } = render(
      <RecordButton face="live" onStart={vi.fn()} onStop={onStop} />,
    );
    const button = screen.getByRole("button", { name: "Stop take" });
    tap(button);
    expect(screen.getByRole("status")).toHaveTextContent("Hold to stop");
    fireEvent.keyDown(button, { key: "Enter" });
    const confirm = screen.getByRole("group", { name: /stop this take/i });
    fireEvent.click(within(confirm).getByRole("button", { name: "Stop take" }));
    expect(onStop).toHaveBeenCalledTimes(1);
    rerender(<RecordButton face="idle" onStart={vi.fn()} onStop={onStop} />);
    act(() => {
      vi.advanceTimersByTime(300);
    });
    rerender(<RecordButton face="live" onStart={vi.fn()} onStop={onStop} />);
    expect(caption(container)).not.toHaveAttribute("data-nudge");
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });

  it.each([
    ["busy", { busy: true }],
    ["a disabled reason", { disabledReason: "Waiting for Jon to join" }],
  ])("drops the emphasis and the caption when %s", (_name, extra) => {
    const { container, rerender } = render(
      <RecordButton face="live" onStart={vi.fn()} onStop={vi.fn()} />,
    );
    const button = screen.getByRole("button", { name: "Stop take" });
    tap(button);
    expect(screen.getByRole("status")).toHaveTextContent("Hold to stop");
    rerender(
      <RecordButton
        face="live"
        {...extra}
        onStart={vi.fn()}
        onStop={vi.fn()}
      />,
    );
    expect(caption(container)?.textContent).toBe("\u00A0");
    expect(caption(container)).not.toHaveAttribute("data-nudge");
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
    expect(
      screen.getByRole("button", { name: "Stop take" }),
    ).not.toHaveAccessibleDescription(/Hold to stop/);
  });

  it("a release that lands while busy does not bring the emphasis back when busy clears", () => {
    const { container, rerender } = render(
      <RecordButton face="live" onStart={vi.fn()} onStop={vi.fn()} />,
    );
    const button = screen.getByRole("button", { name: "Stop take" });
    fireEvent.pointerDown(button, { button: 0 });
    rerender(
      <RecordButton face="live" busy onStart={vi.fn()} onStop={vi.fn()} />,
    );
    fireEvent.pointerUp(button);
    rerender(<RecordButton face="live" onStart={vi.fn()} onStop={vi.fn()} />);
    act(() => {
      vi.advanceTimersByTime(500);
    });
    expect(caption(container)).not.toHaveAttribute("data-nudge");
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
    expect(caption(container)).toHaveTextContent("Hold to stop");
  });

  it("[GUARD] with a reason set a press never nudges, and idle and paused have no caption", () => {
    const { container, rerender } = render(
      <RecordButton
        face="live"
        disabledReason="Waiting for Jon to join"
        onStart={vi.fn()}
        onStop={vi.fn()}
      />,
    );
    const button = screen.getByRole("button", { name: "Stop take" });
    tap(button);
    expect(caption(container)).not.toHaveAttribute("data-nudge");
    expect(screen.getByRole("status")).not.toHaveTextContent("Hold to stop");
    for (const face of ["idle", "paused"] as const) {
      rerender(<RecordButton face={face} onStart={vi.fn()} onStop={vi.fn()} />);
      expect(caption(container)).toBeNull();
      expect(screen.queryByRole("status")).toBeNull();
      expect(container.querySelector("[aria-describedby]")).toBeNull();
    }
  });

  describe("words", () => {
    const hintOf = (container: HTMLElement) =>
      container.querySelector(".sys-record-hint");

    it("is off by default: idle and paused print nothing", () => {
      const { container, rerender } = render(
        <RecordButton face="idle" onStart={vi.fn()} onStop={vi.fn()} />,
      );
      expect(hintOf(container)).toBeNull();
      rerender(
        <RecordButton face="paused" onStart={vi.fn()} onStop={vi.fn()} />,
      );
      expect(hintOf(container)).toBeNull();
    });

    it("prints Record when idle and Resume when paused", () => {
      const { container, rerender } = render(
        <RecordButton face="idle" words onStart={vi.fn()} onStop={vi.fn()} />,
      );
      expect(hintOf(container)).toHaveTextContent("Record");
      rerender(
        <RecordButton face="paused" words onStart={vi.fn()} onStop={vi.fn()} />,
      );
      expect(hintOf(container)).toHaveTextContent("Resume");
      expect(screen.queryByRole("status")).toBeNull();
      expect(
        screen.getByRole("button", { name: "Resume recording" }),
      ).toBeInTheDocument();
    });

    it("still shows the word on a disabled idle disc", () => {
      const { container } = render(
        <RecordButton
          face="idle"
          words
          disabledReason="Waiting for Jon to join"
          onStart={vi.fn()}
          onStop={vi.fn()}
        />,
      );
      expect(hintOf(container)).toHaveTextContent("Record");
    });
  });

  describe("describedBy", () => {
    it("points the button at the visible note", () => {
      render(
        <RecordButton
          face="idle"
          disabledReason="Waiting for Jon to join"
          describedBy="note-1"
          onStart={vi.fn()}
          onStop={vi.fn()}
        />,
      );
      expect(screen.getByRole("button", { name: "Record" })).toHaveAttribute(
        "aria-describedby",
        "note-1",
      );
    });

    it("joins the note with its own live caption description", () => {
      render(
        <RecordButton
          face="live"
          describedBy="note-1"
          onStart={vi.fn()}
          onStop={vi.fn()}
        />,
      );
      const ids = (
        screen
          .getByRole("button", { name: "Stop take" })
          .getAttribute("aria-describedby") ?? ""
      ).split(" ");
      expect(ids).toHaveLength(2);
      expect(ids).toContain("note-1");
    });

    it("sets nothing when there is no note", () => {
      render(<RecordButton face="idle" onStart={vi.fn()} onStop={vi.fn()} />);
      expect(
        screen.getByRole("button", { name: "Record" }),
      ).not.toHaveAttribute("aria-describedby");
    });
  });

  it("asks first on Enter, focusing Keep recording", async () => {
    vi.useRealTimers();
    const onStop = vi.fn();
    render(<RecordButton face="live" onStart={vi.fn()} onStop={onStop} />);
    screen.getByRole("button", { name: "Stop take" }).focus();
    await userEvent.keyboard("{Enter}");
    expect(onStop).not.toHaveBeenCalled();
    expect(
      screen.getByRole("button", { name: "Keep recording" }),
    ).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(onStop).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Stop take" })).toHaveFocus();
  });

  it("stops from the keyboard question", async () => {
    vi.useRealTimers();
    const onStop = vi.fn();
    render(<RecordButton face="live" onStart={vi.fn()} onStop={onStop} />);
    screen.getByRole("button", { name: "Stop take" }).focus();
    await userEvent.keyboard("{Enter}");
    const confirm = screen.getByRole("group", { name: /stop this take/i });
    await userEvent.click(
      within(confirm).getByRole("button", { name: "Stop take" }),
    );
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it("does nothing when disabled, and says why", () => {
    const onStart = vi.fn();
    render(
      <RecordButton
        face="idle"
        disabledReason="Waiting for Jon to join"
        onStart={onStart}
        onStop={vi.fn()}
      />,
    );
    const button = screen.getByRole("button", { name: "Record" });
    expect(button).toBeGated();
    expectTip(button, "Waiting for Jon to join");
    fireEvent.click(button);
    expect(onStart).not.toHaveBeenCalled();
  });
});

describe("hold-to-stop motion token", () => {
  it("fills the ring over exactly the hold", () => {
    const here = dirname(fileURLToPath(import.meta.url));
    const tokens = readFileSync(
      join(here, "../styles/theme/tokens.css"),
      "utf8",
    );
    expect(tokens).toContain(`--motion-hold-to-stop: ${HOLD_TO_STOP_MS}ms;`);
  });
});

describe("RecordButton hold and a page interrupt", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    resetViewport();
  });

  function live() {
    const onStop = vi.fn();
    const view = render(
      <RecordButton face="live" onStart={vi.fn()} onStop={onStop} />,
    );
    const button = screen.getByRole("button", { name: "Stop take" });
    return { ...view, button, onStop };
  }
  const pass = (ms: number) => {
    act(() => {
      vi.advanceTimersByTime(ms);
    });
  };

  it.each(Object.entries(dragInterrupts))(
    "%s mid-hold ends the hold and never stops the take",
    (_name, interrupt) => {
      const { button, onStop, container } = live();
      fireEvent.pointerDown(button, { button: 0 });
      expect(button).toHaveAttribute("data-holding");
      act(() => {
        interrupt();
      });
      expect(button).not.toHaveAttribute("data-holding");
      pass(HOLD_TO_STOP_MS * 2);
      fireEvent.pointerUp(button);
      pass(HOLD_TO_STOP_MS);
      expect(onStop).not.toHaveBeenCalled();
      expect(
        container.querySelector(".sys-record-hint")?.hasAttribute("data-nudge"),
      ).toBe(false);
    },
  );

  it("guard, passes on develop too: a fresh hold after an interrupt stops once", () => {
    const { button, onStop } = live();
    fireEvent.pointerDown(button, { button: 0 });
    act(() => {
      dragInterrupts.blur();
    });
    fireEvent.pointerUp(button);
    fireEvent.pointerDown(button, { button: 0 });
    pass(HOLD_TO_STOP_MS);
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it("guard, passes on develop too: a height-only resize keeps the hold, which stops once", () => {
    const { button, onStop } = live();
    fireEvent.pointerDown(button, { button: 0 });
    act(() => {
      pageRotations.heightResize();
    });
    expect(button).toHaveAttribute("data-holding");
    pass(HOLD_TO_STOP_MS);
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it("guard, passes on develop too: a full hold with no interrupt stops exactly once", () => {
    const { button, onStop } = live();
    fireEvent.pointerDown(button, { button: 0 });
    pass(HOLD_TO_STOP_MS * 3);
    fireEvent.pointerUp(button);
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it("guard, passes on develop too: an interrupt after the hold already stopped the take is a no-op", () => {
    const { button, onStop, container } = live();
    fireEvent.pointerDown(button, { button: 0 });
    pass(HOLD_TO_STOP_MS);
    act(() => {
      dragInterrupts.blur();
    });
    fireEvent.pointerUp(button);
    expect(onStop).toHaveBeenCalledTimes(1);
    expect(
      container.querySelector(".sys-record-hint")?.hasAttribute("data-nudge"),
    ).toBe(false);
  });

  it("listens only while holding and removes its listeners on release, an interrupt, a completed hold and unmount", () => {
    const tracked = trackInterruptSignals();
    const { button, unmount } = live();
    const idle = tracked.live();
    fireEvent.pointerDown(button, { button: 0 });
    expect(tracked.live()).toBeGreaterThan(idle);
    fireEvent.pointerUp(button);
    expect(tracked.live()).toBe(idle);
    fireEvent.pointerDown(button, { button: 0 });
    act(() => {
      dragInterrupts.blur();
    });
    expect(tracked.live()).toBe(idle);
    fireEvent.pointerDown(button, { button: 0 });
    pass(HOLD_TO_STOP_MS);
    expect(tracked.live()).toBe(idle);
    fireEvent.pointerUp(button);
    fireEvent.pointerDown(button, { button: 0 });
    unmount();
    expect(tracked.live()).toBe(idle);
  });
});

describe("RecordButton countdown face", () => {
  it("is Start now, described as skipping the countdown, with a caption and the numeral hidden", () => {
    const onStart = vi.fn();
    const { container } = render(
      <RecordButton
        face="countdown"
        numeral={2}
        onStart={onStart}
        onStop={vi.fn()}
      />,
    );
    const button = screen.getByRole("button", { name: "Start now, 2" });
    expect(button).toHaveAccessibleDescription("Skips the countdown");
    expect(caption(container)?.textContent).toBe("Tap to start now");
    // out of flow, so the room does not shift when the count starts
    expect(caption(container)).toHaveAttribute("data-countdown");
    const numeral = container.querySelector(".sys-record-numeral");
    expect(numeral?.textContent).toBe("2");
    expect(numeral?.closest("[aria-hidden=true]")).not.toBeNull();
    // label in name: the visible numeral is part of the accessible name
    expect(button.getAttribute("aria-label")).toContain(
      numeral?.textContent ?? "",
    );
    fireEvent.click(button);
    expect(onStart).toHaveBeenCalledTimes(1);
  });

  it("acts on a plain Enter or Space press with no popover or hold", async () => {
    const onStart = vi.fn();
    const onStop = vi.fn();
    const user = userEvent.setup();
    render(
      <RecordButton
        face="countdown"
        numeral={1}
        onStart={onStart}
        onStop={onStop}
      />,
    );
    const button = screen.getByRole("button", { name: "Start now, 1" });
    button.focus();
    await user.keyboard("{Enter}");
    await user.keyboard(" ");
    expect(onStart).toHaveBeenCalledTimes(2);
    expect(onStop).not.toHaveBeenCalled();
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(button).toHaveFocus();
  });

  it("drops the numeral in the hold after 1 and keeps the button", () => {
    const { container } = render(
      <RecordButton
        face="countdown"
        numeral={null}
        onStart={vi.fn()}
        onStop={vi.fn()}
      />,
    );
    expect(container.querySelector(".sys-record-numeral")?.textContent).toBe(
      "",
    );
    screen.getByRole("button", { name: "Start now" });
  });

  it("drains the ring only when the system allows motion, so reduced motion keeps it still", () => {
    const { container } = render(
      <RecordButton
        face="countdown"
        numeral={1}
        onStart={vi.fn()}
        onStop={vi.fn()}
      />,
    );
    expect(container.querySelector(".sys-record-drain")).not.toBeNull();
    const css = readFileSync(
      join(
        dirname(fileURLToPath(import.meta.url)),
        "../styles/partials/system-record.css",
      ),
      "utf8",
    );
    const animated = css.match(
      /@media \(prefers-reduced-motion: no-preference\) \{\s*\.sys-record-drain \{[^}]*animation:/,
    );
    expect(animated).not.toBeNull();
    expect(css).not.toMatch(/^\.sys-record-drain \{[^}]*animation:/m);
  });
});

describe("the start prompt", () => {
  const view = (open: boolean, rest: Partial<Props> = {}) => ({
    face: "idle" as const,
    onStart: vi.fn(),
    onStop: vi.fn(),
    startPrompt: {
      open,
      text: "Ben hasn't joined and won't be recorded.",
      actionLabel: "Start without Ben",
      onWait: vi.fn(),
      onStartWithout: vi.fn(),
    },
    ...rest,
  });

  it("says who in the button's description while it is closed, and shows no prompt", () => {
    render(<RecordButton {...view(false)} />);
    expect(
      screen.getByRole("button", { name: "Record" }),
    ).toHaveAccessibleDescription("Ben hasn't joined and won't be recorded.");
    expect(screen.queryByRole("group")).toBeNull();
  });

  it("opens with Wait focused and a primary action, not a danger one", () => {
    render(<RecordButton {...view(true)} />);
    const group = screen.getByRole("group", {
      name: "Ben hasn't joined and won't be recorded.",
    });
    expect(within(group).getByRole("button", { name: "Wait" })).toHaveFocus();
    const action = within(group).getByRole("button", {
      name: "Start without Ben",
    });
    expect(action.className).not.toMatch(/danger/);
    expect(action.className).toMatch(/primary/);
  });

  it("runs Wait and the action, and Escape means Wait", async () => {
    const props = view(true);
    render(<RecordButton {...props} />);
    await userEvent.click(
      screen.getByRole("button", { name: "Start without Ben" }),
    );
    expect(props.startPrompt.onStartWithout).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole("button", { name: "Wait" }));
    expect(props.startPrompt.onWait).toHaveBeenCalledTimes(1);
    expect(cancelInlineConfirm()).toBe(true);
    expect(props.startPrompt.onWait).toHaveBeenCalledTimes(2);
  });

  it("moves focus off the action to Wait when a new name changes it", () => {
    const props = view(true);
    const { rerender } = render(<RecordButton {...props} />);
    screen.getByRole("button", { name: "Start without Ben" }).focus();
    rerender(
      <RecordButton
        {...props}
        startPrompt={{
          ...props.startPrompt,
          text: "Ben and Cy haven't joined and won't be recorded.",
          actionLabel: "Start without Ben and Cy",
        }}
      />,
    );
    expect(screen.getByRole("button", { name: "Wait" })).toHaveFocus();
    expect(
      screen.getByRole("button", { name: "Start without Ben and Cy" }),
    ).toBeInTheDocument();
  });

  it("leaves focus alone when a name changes while focus is elsewhere", () => {
    const props = view(true);
    const { rerender } = render(
      <>
        <input aria-label="comment" />
        <RecordButton {...props} />
      </>,
    );
    screen.getByLabelText("comment").focus();
    rerender(
      <>
        <input aria-label="comment" />
        <RecordButton
          {...props}
          startPrompt={{
            ...props.startPrompt,
            actionLabel: "Start without them",
          }}
        />
      </>,
    );
    expect(screen.getByLabelText("comment")).toHaveFocus();
  });

  it("returns focus to Record when it closes with focus inside, and not when focus is elsewhere", () => {
    const props = view(true);
    const { rerender } = render(<RecordButton {...props} />);
    rerender(
      <RecordButton
        {...props}
        startPrompt={{ ...props.startPrompt, open: false }}
      />,
    );
    expect(screen.getByRole("button", { name: "Record" })).toHaveFocus();

    const again = view(true);
    const second = render(
      <>
        <input aria-label="comment" />
        <RecordButton {...again} />
      </>,
    );
    second.getByLabelText("comment").focus();
    second.rerender(
      <>
        <input aria-label="comment" />
        <RecordButton
          {...again}
          startPrompt={{ ...again.startPrompt, open: false }}
        />
      </>,
    );
    expect(second.getByLabelText("comment")).toHaveFocus();
  });

  it("does not move focus to Record when the prompt closed after focus had left it for the page", () => {
    const props = view(true);
    const { rerender } = render(<RecordButton {...props} />);
    act(() => screen.getByRole("button", { name: "Wait" }).blur());
    expect(document.body).toHaveFocus();
    rerender(
      <RecordButton
        {...props}
        startPrompt={{ ...props.startPrompt, open: false }}
      />,
    );
    expect(screen.getByRole("button", { name: "Record" })).not.toHaveFocus();
  });

  it("returns focus to Record when Wait is pressed without taking focus, as Safari does", () => {
    const props = view(true);
    const { rerender } = render(<RecordButton {...props} />);
    const wait = screen.getByRole("button", { name: "Wait" });
    act(() => wait.blur());
    fireEvent.click(wait);
    rerender(
      <RecordButton
        {...props}
        startPrompt={{ ...props.startPrompt, open: false }}
      />,
    );
    expect(screen.getByRole("button", { name: "Record" })).toHaveFocus();
  });

  it("closes on Escape while focus is on Record", async () => {
    const props = view(true);
    render(<RecordButton {...props} />);
    screen.getByRole("button", { name: "Record" }).focus();
    await userEvent.keyboard("{Escape}");
    expect(props.startPrompt.onWait).toHaveBeenCalledTimes(1);
    expect(props.onStart).not.toHaveBeenCalled();
  });

  it("returns focus to Record after a keyboard confirm, once the command stops holding it disabled", async () => {
    const props = view(true);
    const { rerender } = render(<RecordButton {...props} />);
    screen.getByRole("button", { name: "Start without Ben" }).focus();
    await userEvent.keyboard("{Enter}");
    expect(props.startPrompt.onStartWithout).toHaveBeenCalledTimes(1);
    const closed = { ...props.startPrompt, open: false };
    rerender(<RecordButton {...props} busy startPrompt={closed} />);
    expect(screen.getByRole("button", { name: "Record" })).toHaveFocus();
    expect(screen.getByRole("button", { name: "Record" })).toBeGated();
    rerender(<RecordButton {...props} face="countdown" startPrompt={closed} />);
    expect(screen.getByRole("button", { name: "Start now" })).toHaveFocus();
  });

  it("does not pull focus back after a confirm once the host has moved on", async () => {
    const props = view(true);
    const tree = (busy: boolean, open: boolean) => (
      <>
        <input aria-label="comment" />
        <RecordButton
          {...props}
          busy={busy}
          startPrompt={{ ...props.startPrompt, open }}
        />
      </>
    );
    const { rerender } = render(tree(false, true));
    await userEvent.click(
      screen.getByRole("button", { name: "Start without Ben" }),
    );
    rerender(tree(true, false));
    screen.getByLabelText("comment").focus();
    rerender(tree(false, false));
    expect(screen.getByLabelText("comment")).toHaveFocus();
  });

  it("shows neither prompt nor note once a take is live", () => {
    render(<RecordButton {...view(true, { face: "live" })} />);
    expect(screen.queryByRole("group")).toBeNull();
  });
});

describe("a gated RecordButton", () => {
  it("takes Tab focus, and neither a hold nor Enter stops the take", async () => {
    const user = userEvent.setup();
    const onStop = vi.fn();
    render(
      <RecordButton
        face="live"
        disabledReason="The room is reconnecting."
        onStart={vi.fn()}
        onStop={onStop}
      />,
    );
    const stop = screen.getByRole("button", { name: "Stop take" });
    await user.tab();
    expect(stop).toHaveFocus();
    expect(stop).toBeGated("The room is reconnecting.");

    await user.keyboard("{Enter}");
    await user.keyboard(" ");
    expect(screen.queryByRole("button", { name: "Keep recording" })).toBeNull();

    vi.useFakeTimers();
    fireEvent.pointerDown(stop, { button: 0 });
    act(() => {
      vi.advanceTimersByTime(HOLD_TO_STOP_MS * 2);
    });
    vi.useRealTimers();
    expect(onStop).not.toHaveBeenCalled();
  });
});

describe("RecordButton while busy and idle", () => {
  it("holds the disc", () => {
    render(
      <RecordButton face="idle" busy onStart={vi.fn()} onStop={vi.fn()} />,
    );
    expect(screen.getByRole("button", { name: "Record" })).toBeGated();
  });
});
