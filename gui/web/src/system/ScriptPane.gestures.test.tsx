import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { handScrollRegistry } from "../state/handScrollRegistry";
import { dragInterrupts, resetViewport } from "../test/pageInterrupts";
import { ScriptPane, type ScriptPaneProps } from "./ScriptPane";
import {
  CUT,
  patchWords,
  SCRIPT_TURNS,
  spanPatch,
  suggestedMark,
} from "./scriptFixtures";

const words = (anchor: number, head: number) => ({
  kind: "words" as const,
  anchor,
  head,
});

const word = (name: string) => screen.getByRole("button", { name });
const stop = (index: number) =>
  document.querySelector(`[data-stop="${index}"]`) as HTMLElement;

/** The mouse. `isPrimary` is true for the first pointer of a kind. */
const MOUSE = { pointerId: 1, pointerType: "mouse", isPrimary: true } as const;
const FINGER = { pointerId: 7, pointerType: "touch", isPrimary: true } as const;

/** Five places to a line, 60 px apart, lines 26 px apart: jsdom has no layout. */
const rectAt = (at: number) =>
  new DOMRect((at % 5) * 60, Math.floor(at / 5) * 26, 50, 20);
const rectOf = (el: HTMLElement) => {
  if (
    el.classList.contains("sys-script-margin") &&
    el.parentElement?.dataset.turnId === "t2"
  ) {
    return new DOMRect(0, 99, 300, 4);
  }
  const at = Number(el.dataset.stop);
  return Number.isNaN(at) ? new DOMRect(0, 0, 0, 0) : rectAt(at);
};
const centre = (index: number) => {
  const r = rectAt(index);
  return { clientX: r.x + 25, clientY: r.y + 10 };
};

/** The stop at a point in the grid, or none in a gap, as `elementFromPoint` would answer. */
function layout(bodyBox = new DOMRect(0, 0, 300, 200)) {
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(
    function (this: HTMLElement) {
      return this.classList.contains("sys-script-body")
        ? bodyBox
        : rectOf(this);
    },
  );
  vi.spyOn(HTMLElement.prototype, "getClientRects").mockImplementation(
    function (this: HTMLElement) {
      return [rectOf(this)] as unknown as DOMRectList;
    },
  );
  document.elementFromPoint = (x: number, y: number) => {
    const column = Math.floor(x / 60);
    const row = Math.floor(y / 26);
    const at = row * 5 + column;
    if (x % 60 >= 50 || y % 26 >= 20 || column > 4) return null;
    return document.querySelector(`[data-stop="${at}"]`);
  };
}

function setup(over: Partial<ScriptPaneProps> = {}) {
  const calls = {
    onCaret: vi.fn(),
    onSelect: vi.fn(),
    onSeek: vi.fn(),
    onPrimary: vi.fn(),
    onSelectionStart: vi.fn(),
    onSelectionChange: vi.fn(),
    onSelectionEnd: vi.fn(),
    onFixText: vi.fn(),
    onUserScroll: vi.fn(),
  };
  const view = render(<ScriptPane turns={SCRIPT_TURNS} {...calls} {...over} />);
  const body = view.container.querySelector<HTMLElement>(
    ".sys-script-body",
  ) as HTMLElement;
  return { ...calls, ...view, body };
}

const drag = (
  target: HTMLElement,
  from: number,
  to: number,
  init: Record<string, unknown> = MOUSE,
) => {
  fireEvent.pointerDown(target, { ...init, ...centre(from) });
  fireEvent.pointerMove(target, { ...init, ...centre(from), clientX: 100 });
  fireEvent.pointerMove(target, { ...init, ...centre(to) });
};

/** Move the fake clock, and React with it. */
function advance(ms: number) {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
}

beforeEach(() => layout());

afterEach(() => {
  vi.restoreAllMocks();
  resetViewport();
  vi.useRealTimers();
  delete (document as { elementFromPoint?: unknown }).elementFromPoint;
});

describe("ScriptPane mouse drag", () => {
  it("selects from the pressed word across turns, previews while it runs and commits once on release", () => {
    const {
      body,
      onSelect,
      onSelectionStart,
      onSelectionChange,
      onSelectionEnd,
    } = setup();
    drag(stop(12), 12, 22);
    const gesture = {
      source: "mouse",
      intent: "drag",
      shift: false,
      alt: false,
      mod: false,
    };
    expect(onSelectionStart.mock.calls).toEqual([[12, gesture]]);
    expect(onSelectionChange.mock.calls.at(-1)).toEqual([12, 22, gesture]);
    expect(onSelect).not.toHaveBeenCalled();
    expect(
      [...body.querySelectorAll("[data-selected].sys-script-word")].length,
    ).toBe(11);
    expect(body).toHaveAttribute("data-selecting");
    expect(screen.getByRole("status")).toHaveTextContent("");
    fireEvent.pointerUp(body, { ...MOUSE, ...centre(22) });
    expect(onSelect.mock.calls).toEqual([[words(12, 22)]]);
    expect(onSelectionEnd.mock.calls).toEqual([
      [12, 22, { ...gesture, committed: true }],
    ]);
    expect(body).not.toHaveAttribute("data-selecting");
    expect(screen.getByRole("status")).toHaveTextContent("");
  });

  it("selects backwards and shrinks when the pointer comes back", () => {
    const { body, onSelect } = setup();
    drag(stop(13), 13, 8);
    fireEvent.pointerMove(body, { ...MOUSE, ...centre(11) });
    fireEvent.pointerUp(body, { ...MOUSE, ...centre(11) });
    expect(onSelect.mock.calls).toEqual([[words(13, 11)]]);
  });

  it("takes a cut pill and a suggested run whole when the drag reaches into them", () => {
    const turns = patchWords(SCRIPT_TURNS, {
      ...spanPatch(2, 4, { mark: CUT }),
      ...spanPatch(7, 8, { mark: suggestedMark("s1") }),
    });
    const { body, onSelect } = setup({ turns });
    drag(stop(1), 1, 3);
    fireEvent.pointerUp(body, { ...MOUSE, ...centre(3) });
    expect(onSelect.mock.calls).toEqual([[words(1, 4)]]);
    onSelect.mockClear();
    drag(stop(5), 5, 7);
    fireEvent.pointerUp(body, { ...MOUSE, ...centre(7) });
    expect(onSelect.mock.calls).toEqual([[words(5, 8)]]);
  });

  it("does not start from a pill, a run, a margin control or a grip", () => {
    const turns = patchWords(SCRIPT_TURNS, spanPatch(2, 4, { mark: CUT }));
    const { onSelectionStart } = setup({ turns, onSeekTurn: vi.fn() });
    drag(screen.getByRole("button", { name: /^Cut, / }), 2, 8);
    drag(screen.getByRole("button", { name: "Go to 12:04" }), 0, 8);
    expect(onSelectionStart).not.toHaveBeenCalled();
  });

  it("is a click when the pointer stays inside the slop: the caret lands on the word and the playhead seeks", () => {
    const { onSelect, onSeek, onCaret, onSelectionStart, body } = setup();
    const target = word("small");
    fireEvent.pointerDown(target, { ...MOUSE, ...centre(12) });
    const near = {
      clientX: centre(12).clientX + 2,
      clientY: centre(12).clientY,
    };
    fireEvent.pointerMove(target, { ...MOUSE, ...near });
    fireEvent.pointerUp(target, { ...MOUSE, ...near });
    fireEvent.click(target, { detail: 1 });
    expect(onSelectionStart).not.toHaveBeenCalled();
    expect(onCaret.mock.calls).toEqual([[12, "tap"]]);
    expect(onSeek.mock.calls).toEqual([[12]]);
    expect(onSelect).not.toHaveBeenCalled();
    expect(body).not.toHaveAttribute("data-selecting");
  });

  it("swallows the click that follows a drag, once", () => {
    const { body, onSelect, onCaret } = setup();
    drag(stop(12), 12, 14);
    fireEvent.pointerUp(body, { ...MOUSE, ...centre(14) });
    onSelect.mockClear();
    fireEvent.click(stop(14), { detail: 1 });
    expect(onCaret).not.toHaveBeenCalled();
    expect(onSelect).not.toHaveBeenCalled();
    fireEvent.click(stop(14), { detail: 1 });
    expect(onCaret).toHaveBeenCalledTimes(1);
  });

  it("never carries the swallow over: a click that arrives later with no pointerdown places the caret", () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const { body, onSelect, onCaret } = setup();
    drag(stop(12), 12, 14);
    fireEvent.pointerUp(body, { ...MOUSE, ...centre(14) });
    onSelect.mockClear();
    advance(200);
    fireEvent.click(stop(20), { detail: 0 });
    expect(onCaret.mock.calls).toEqual([[20, "tap"]]);
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("drops a pending swallow when the gestures switch off and back on", () => {
    const { body, onSelect, onCaret, rerender } = setup();
    drag(stop(12), 12, 14);
    fireEvent.pointerUp(body, { ...MOUSE, ...centre(14) });
    rerender(<ScriptPane turns={SCRIPT_TURNS} onCaret={onCaret} />);
    rerender(
      <ScriptPane turns={SCRIPT_TURNS} onCaret={onCaret} onSelect={onSelect} />,
    );
    onSelect.mockClear();
    onCaret.mockClear();
    fireEvent.click(stop(20), { detail: 1 });
    expect(onCaret.mock.calls).toEqual([[20, "tap"]]);
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("after an Escape the swallow waits for the real release, then ends with it", () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const { body, onSelect, onCaret } = setup();
    drag(stop(12), 12, 14);
    fireEvent.keyDown(document.body, { key: "Escape" });
    advance(500);
    fireEvent.pointerUp(body, { ...MOUSE, ...centre(14) });
    fireEvent.click(stop(14), { detail: 1 });
    expect(onCaret).not.toHaveBeenCalled();
    advance(200);
    fireEvent.click(stop(14), { detail: 0 });
    expect(onCaret.mock.calls).toEqual([[14, "tap"]]);
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("puts focus on the word the drag ended on, so the keyboard goes on from the head", () => {
    const { body } = setup();
    drag(stop(12), 12, 14);
    fireEvent.pointerUp(body, { ...MOUSE, ...centre(14) });
    expect(stop(14)).toHaveFocus();
  });

  it("Shift-click extends from the caret and Shift-drag from the selection's own anchor", () => {
    const { onSelect, body } = setup({ selection: words(12, 13) });
    fireEvent.pointerDown(word("room (selected)"), {
      ...MOUSE,
      ...centre(13),
      shiftKey: true,
    });
    fireEvent.pointerMove(body, { ...MOUSE, ...centre(17), shiftKey: true });
    fireEvent.pointerUp(body, { ...MOUSE, ...centre(17), shiftKey: true });
    expect(onSelect.mock.calls).toEqual([[words(12, 17)]]);
    onSelect.mockClear();
    fireEvent.click(word("room (selected)"), { shiftKey: true, detail: 1 });
    expect(onSelect.mock.calls).toEqual([]);
  });

  it("reports Shift as the extend intent", () => {
    const { onSelectionStart } = setup({ selection: words(12, 13) });
    fireEvent.pointerDown(word("room (selected)"), {
      ...MOUSE,
      ...centre(13),
      shiftKey: true,
    });
    fireEvent.pointerMove(word("room (selected)"), {
      ...MOUSE,
      ...centre(17),
      shiftKey: true,
    });
    expect(onSelectionStart.mock.calls[0]).toEqual([
      12,
      {
        source: "mouse",
        intent: "extend",
        shift: true,
        alt: false,
        mod: false,
      },
    ]);
  });

  it("ignores a right button and a Ctrl press", () => {
    const { onSelectionStart } = setup();
    for (const extra of [{ button: 2 }, { ctrlKey: true }]) {
      drag(stop(12), 12, 14, { ...MOUSE, ...extra });
    }
    expect(onSelectionStart).not.toHaveBeenCalled();
  });

  it("is refused when the host returns false, and the click stays a click", () => {
    const { body, onSelect, onSelectionEnd } = setup({
      onSelectionStart: vi.fn(() => false),
    });
    drag(stop(12), 12, 14);
    fireEvent.pointerUp(body, { ...MOUSE, ...centre(14) });
    expect(onSelect).not.toHaveBeenCalled();
    expect(onSelectionEnd).not.toHaveBeenCalled();
    expect(body).not.toHaveAttribute("data-selecting");
  });

  it("does nothing without onSelect, as a guest's pane without selection", () => {
    const { onSelectionStart } = setup({ onSelect: undefined });
    drag(stop(12), 12, 14);
    expect(onSelectionStart).not.toHaveBeenCalled();
  });
});

describe("ScriptPane drag ends without a commit", () => {
  const ended = (fn: ReturnType<typeof vi.fn>) =>
    fn.mock.calls.map(([anchor, head, g]) => [anchor, head, g.committed]);

  it("Escape cancels and does not reach the window keymap", () => {
    const onClearSelection = vi.fn();
    const { onSelect, onSelectionEnd, body } = setup({
      selection: words(0, 1),
      onClearSelection,
    });
    const window_ = vi.fn();
    window.addEventListener("keydown", window_);
    drag(stop(12), 12, 14);
    const prevented = !fireEvent.keyDown(document.body, { key: "Escape" });
    window.removeEventListener("keydown", window_);
    expect(prevented).toBe(true);
    expect(window_).not.toHaveBeenCalled();
    expect(onClearSelection).not.toHaveBeenCalled();
    expect(ended(onSelectionEnd)).toEqual([[12, 14, false]]);
    expect(onSelect).not.toHaveBeenCalled();
    expect(body).not.toHaveAttribute("data-selecting");
    expect(
      [...body.querySelectorAll("[data-selected].sys-script-word")].map(
        (el) => el.textContent,
      ),
    ).toEqual(["Welcome", "back"]);
    fireEvent.pointerUp(body, { ...MOUSE, ...centre(14) });
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("a pointercancel, a lost capture, a window blur and unmounting each end it uncommitted", () => {
    for (const end of ["cancel", "lost", "blur", "unmount"] as const) {
      const { body, onSelect, onSelectionEnd, unmount } = setup();
      drag(stop(12), 12, 14);
      if (end === "cancel") fireEvent.pointerCancel(body, MOUSE);
      if (end === "lost") fireEvent.lostPointerCapture(body, MOUSE);
      if (end === "blur") fireEvent.blur(window);
      unmount();
      expect(ended(onSelectionEnd), end).toEqual([[12, 14, false]]);
      expect(onSelect, end).not.toHaveBeenCalled();
    }
  });

  it.each(["pagehide", "hidden tab"] as const)(
    "%s ends a running drag uncommitted at once, and the release after it selects nothing",
    (interruption) => {
      const { body, onSelect, onSelectionEnd } = setup();
      drag(stop(12), 12, 14);
      if (interruption === "pagehide")
        window.dispatchEvent(new Event("pagehide"));
      else {
        const hidden = vi
          .spyOn(document, "visibilityState", "get")
          .mockReturnValue("hidden");
        document.dispatchEvent(new Event("visibilitychange"));
        hidden.mockRestore();
      }
      expect(ended(onSelectionEnd)).toEqual([[12, 14, false]]);
      fireEvent.pointerUp(body, { ...MOUSE, ...centre(14) });
      expect(ended(onSelectionEnd)).toEqual([[12, 14, false]]);
      expect(onSelect).not.toHaveBeenCalled();
    },
  );

  it("ignores a second pointer while a mouse drag runs", () => {
    const { body, onSelect, onSelectionStart } = setup();
    drag(stop(12), 12, 14);
    fireEvent.pointerDown(word("sound"), {
      pointerId: 9,
      pointerType: "touch",
      isPrimary: false,
      ...centre(16),
    });
    fireEvent.pointerMove(body, {
      pointerId: 9,
      pointerType: "touch",
      ...centre(20),
    });
    fireEvent.pointerUp(body, { pointerId: 9, pointerType: "touch" });
    expect(onSelectionStart).toHaveBeenCalledTimes(1);
    fireEvent.pointerUp(body, { ...MOUSE, ...centre(14) });
    expect(onSelect.mock.calls).toEqual([[words(12, 14)]]);
  });
});

describe("ScriptPane touch", () => {
  beforeEach(() => {
    vi.useFakeTimers({
      toFake: [
        "setTimeout",
        "clearTimeout",
        "Date",
        "requestAnimationFrame",
        "cancelAnimationFrame",
      ],
    });
  });

  it("a long press selects the word and a drag extends it, committing on lift", () => {
    const {
      body,
      onSelect,
      onSelectionStart,
      onSelectionChange,
      onSelectionEnd,
    } = setup();
    fireEvent.pointerDown(word("small"), { ...FINGER, ...centre(12) });
    advance(499);
    expect(onSelectionStart).not.toHaveBeenCalled();
    advance(1);
    const gesture = {
      source: "touch",
      intent: "hold",
      shift: false,
      alt: false,
      mod: false,
    };
    expect(onSelectionStart.mock.calls).toEqual([[12, gesture]]);
    expect(onSelectionChange.mock.calls).toEqual([[12, 12, gesture]]);
    expect(word("small (selected)")).toBeInTheDocument();
    fireEvent.pointerMove(body, { ...FINGER, ...centre(14) });
    expect(onSelectionChange.mock.calls.at(-1)).toEqual([12, 14, gesture]);
    expect(onSelect).not.toHaveBeenCalled();
    fireEvent.pointerUp(body, { ...FINGER, ...centre(14) });
    expect(onSelect.mock.calls).toEqual([[words(12, 14)]]);
    expect(onSelectionEnd.mock.calls).toEqual([
      [12, 14, { ...gesture, committed: true }],
    ]);
  });

  it("cancels the touchend of a lifted long press, so it cannot click a bar mounted under the finger", () => {
    const { body } = setup();
    fireEvent.pointerDown(word("small"), { ...FINGER, ...centre(12) });
    advance(500);
    fireEvent.pointerUp(body, { ...FINGER, ...centre(12) });
    expect(fireEvent.touchEnd(stop(12))).toBe(false);
    expect(fireEvent.touchEnd(body)).toBe(true);
  });

  it("Esc puts the selection back while an end grip is dragged, and the rest of the drag does nothing", () => {
    layout();
    const { onSelect, container } = setup({ selection: words(12, 12) });
    const grip = container.querySelector<HTMLElement>(
      '.sys-handle[data-edge="end"]',
    );
    if (!grip) throw new Error("no end grip");
    fireEvent.pointerDown(grip, { ...FINGER, clientX: 0, clientY: 0 });
    fireEvent.pointerMove(grip, { ...FINGER, ...centre(14) });
    expect(onSelect).toHaveBeenCalled();
    onSelect.mockClear();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onSelect.mock.calls).toEqual([[words(12, 12)]]);
    fireEvent.pointerMove(grip, { ...FINGER, ...centre(13) });
    expect(onSelect).toHaveBeenCalledTimes(1);
  });

  it.each(Object.entries(dragInterrupts))(
    "%s puts the selection back like Esc while an end grip is dragged, and the rest of the drag does nothing",
    (_name, interrupt) => {
      layout();
      const { onSelect, container } = setup({ selection: words(12, 12) });
      const grip = container.querySelector<HTMLElement>(
        '.sys-handle[data-edge="end"]',
      );
      if (!grip) throw new Error("no end grip");
      fireEvent.pointerDown(grip, { ...FINGER, clientX: 0, clientY: 0 });
      fireEvent.pointerMove(grip, { ...FINGER, ...centre(14) });
      expect(onSelect).toHaveBeenCalled();
      onSelect.mockClear();
      interrupt();
      expect(onSelect.mock.calls).toEqual([[words(12, 12)]]);
      fireEvent.pointerMove(grip, { ...FINGER, ...centre(13) });
      fireEvent.pointerUp(grip, { ...FINGER, ...centre(13) });
      expect(onSelect).toHaveBeenCalledTimes(1);
    },
  );

  it("an end grip dragged and let go keeps the dragged selection", () => {
    layout();
    const { onSelect, container } = setup({ selection: words(12, 12) });
    const grip = container.querySelector<HTMLElement>(
      '.sys-handle[data-edge="end"]',
    );
    if (!grip) throw new Error("no end grip");
    fireEvent.pointerDown(grip, { ...FINGER, clientX: 0, clientY: 0 });
    fireEvent.pointerMove(grip, { ...FINGER, ...centre(14) });
    fireEvent.pointerUp(grip, { ...FINGER, ...centre(14) });
    expect(onSelect.mock.calls.at(-1)).toEqual([words(12, 14)]);
    dragInterrupts.blur();
    expect(onSelect.mock.calls.at(-1)).toEqual([words(12, 14)]);
  });

  it("a hold that never moves selects just that word, with its grips", () => {
    const { body, onSelect } = setup();
    fireEvent.pointerDown(word("small"), { ...FINGER, ...centre(12) });
    advance(500);
    fireEvent.pointerUp(body, { ...FINGER, ...centre(12) });
    expect(onSelect.mock.calls).toEqual([[words(12, 12)]]);
    fireEvent.click(stop(12), { detail: 1 });
    expect(onSelect).toHaveBeenCalledTimes(1);
  });

  it("a finger that drifts before the hold keeps the drag when Chrome moves its capture from the word to the body", () => {
    const { body, onSelect, onSelectionEnd } = setup();
    fireEvent.pointerDown(word("small"), { ...FINGER, ...centre(12) });
    const at = centre(12);
    fireEvent.pointerMove(body, { ...FINGER, ...at, clientX: at.clientX + 3 });
    advance(500);
    fireEvent.lostPointerCapture(stop(12), FINGER);
    fireEvent.pointerMove(body, { ...FINGER, ...centre(14) });
    expect(onSelectionEnd).not.toHaveBeenCalled();
    fireEvent.pointerUp(body, { ...FINGER, ...centre(14) });
    expect(onSelect.mock.calls).toEqual([[words(12, 14)]]);
  });

  it("a finger that moves before the hold scrolls and selects nothing", () => {
    const { body, onSelect, onSelectionStart } = setup();
    fireEvent.pointerDown(word("small"), { ...FINGER, ...centre(12) });
    fireEvent.pointerMove(body, { ...FINGER, clientX: 100, clientY: 130 });
    advance(1000);
    fireEvent.pointerCancel(body, FINGER);
    expect(onSelectionStart).not.toHaveBeenCalled();
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("a finger that drifts under the touch slop still holds", () => {
    const { onSelectionStart, body } = setup();
    fireEvent.pointerDown(word("small"), { ...FINGER, ...centre(12) });
    const at = centre(12);
    fireEvent.pointerMove(body, {
      ...FINGER,
      clientX: at.clientX + 6,
      clientY: at.clientY + 6,
    });
    advance(500);
    expect(onSelectionStart).toHaveBeenCalledTimes(1);
  });

  it("stops the page from scrolling under the finger only once the hold has armed", () => {
    const { body } = setup();
    fireEvent.pointerDown(word("small"), { ...FINGER, ...centre(12) });
    expect(fireEvent.touchMove(body, { cancelable: true })).toBe(true);
    advance(500);
    expect(fireEvent.touchMove(body, { cancelable: true })).toBe(false);
    fireEvent.pointerUp(body, { ...FINGER, ...centre(12) });
    expect(fireEvent.touchMove(body, { cancelable: true })).toBe(true);
  });

  it("keeps the system menu and text selection away while a finger is down", () => {
    const { body } = setup();
    expect(fireEvent.contextMenu(body)).toBe(true);
    fireEvent.pointerDown(word("small"), { ...FINGER, ...centre(12) });
    expect(fireEvent.contextMenu(body)).toBe(false);
    expect(
      fireEvent(body, new Event("selectstart", { cancelable: true })),
    ).toBe(false);
  });

  it("a second finger cancels the drag and leaves the earlier selection", () => {
    const { body, onSelect, onSelectionEnd } = setup({
      selection: words(0, 1),
    });
    fireEvent.pointerDown(word("small"), { ...FINGER, ...centre(12) });
    advance(500);
    fireEvent.pointerMove(body, { ...FINGER, ...centre(14) });
    fireEvent.pointerDown(body, {
      pointerId: 8,
      pointerType: "touch",
      isPrimary: false,
      ...centre(30),
    });
    expect(
      onSelectionEnd.mock.calls.map(([a, h, g]) => [a, h, g.committed]),
    ).toEqual([[12, 14, false]]);
    fireEvent.pointerUp(body, { ...FINGER, ...centre(14) });
    expect(onSelect).not.toHaveBeenCalled();
    expect(
      [...body.querySelectorAll("[data-selected].sys-script-word")].map(
        (el) => el.textContent,
      ),
    ).toEqual(["Welcome", "back"]);
  });

  it("a tap places the caret, and a second tap on it soon after is a double tap", () => {
    const { onCaret, onSelect, onFixText } = setup();
    const tap = () => {
      fireEvent.pointerDown(word("small"), { ...FINGER, ...centre(12) });
      fireEvent.pointerUp(word("small"), { ...FINGER, ...centre(12) });
      fireEvent.click(word("small"), { detail: 1 });
    };
    tap();
    expect(onCaret.mock.calls).toEqual([[12, "tap"]]);
    expect(onSelect).not.toHaveBeenCalled();
    expect(onFixText).not.toHaveBeenCalled();
    advance(349);
    tap();
    expect(onFixText.mock.calls).toEqual([
      [{ start: 12, end: 12 }, "double-tap"],
    ]);
    tap();
    expect(onFixText).toHaveBeenCalledTimes(1);
  });

  it("starts a fresh tap after the selected word is cleared", () => {
    const { onCaret, onFixText, rerender } = setup();
    const tap = () => {
      fireEvent.pointerDown(stop(12), { ...FINGER, ...centre(12) });
      fireEvent.pointerUp(stop(12), { ...FINGER, ...centre(12) });
      fireEvent.click(stop(12), { detail: 1 });
    };
    const pane = (selection: ScriptPaneProps["selection"]) => (
      <ScriptPane
        turns={SCRIPT_TURNS}
        selection={selection}
        onCaret={onCaret}
        onFixText={onFixText}
      />
    );

    tap();
    rerender(pane(words(12, 12)));
    advance(100);
    rerender(pane(null));
    tap();

    expect(onCaret.mock.calls).toEqual([
      [12, "tap"],
      [12, "tap"],
    ]);
    expect(onFixText).not.toHaveBeenCalled();
  });

  it("a double tap selects the word when no Fix text is offered", () => {
    const { onSelect, onCaret } = setup({ onFixText: undefined });
    const tap = () => {
      fireEvent.pointerDown(word("small"), { ...FINGER, ...centre(12) });
      fireEvent.pointerUp(word("small"), { ...FINGER, ...centre(12) });
      fireEvent.click(word("small"), { detail: 1 });
    };
    tap();
    expect(onSelect).not.toHaveBeenCalled();
    advance(100);
    tap();
    expect(onCaret).toHaveBeenCalledTimes(2);
    expect(onSelect.mock.calls).toEqual([[words(12, 12)]]);
  });

  it("a pen double tap starts Fix text like a finger's, and a pen click does not", () => {
    const { onFixText } = setup();
    const PEN = { pointerId: 9, pointerType: "pen", isPrimary: true } as const;
    const tap = () => {
      fireEvent.pointerDown(word("small"), { ...PEN, ...centre(12) });
      fireEvent.pointerUp(word("small"), { ...PEN, ...centre(12) });
      fireEvent.click(word("small"), { detail: 1 });
    };
    tap();
    expect(onFixText).not.toHaveBeenCalled();
    advance(100);
    tap();
    expect(onFixText.mock.calls).toEqual([
      [{ start: 12, end: 12 }, "double-tap"],
    ]);
  });

  it("a second tap too late, or on another word, is only a tap", () => {
    const { onFixText } = setup();
    const tap = (at: number) => {
      fireEvent.pointerDown(stop(at), { ...FINGER, ...centre(at) });
      fireEvent.pointerUp(stop(at), { ...FINGER, ...centre(at) });
      fireEvent.click(stop(at), { detail: 1 });
    };
    tap(12);
    advance(350);
    tap(12);
    tap(13);
    expect(onFixText).not.toHaveBeenCalled();
  });
});

describe("ScriptPane touch tap snap", () => {
  const GAP = { clientX: 177, clientY: 62 };
  const PEN = { pointerId: 9, pointerType: "pen", isPrimary: true } as const;

  beforeEach(() => {
    vi.useFakeTimers({
      toFake: [
        "setTimeout",
        "clearTimeout",
        "Date",
        "requestAnimationFrame",
        "cancelAnimationFrame",
      ],
    });
  });

  const tapAt = (
    target: HTMLElement,
    at: { clientX: number; clientY: number },
    init: Record<string, unknown> = FINGER,
  ) => {
    fireEvent.pointerDown(target, { ...init, ...at });
    fireEvent.pointerUp(target, { ...init, ...at });
  };

  const fling = (body: HTMLElement) => {
    fireEvent.pointerDown(stop(12), { ...FINGER, ...centre(12) });
    fireEvent.pointerMove(body, {
      ...FINGER,
      clientX: centre(12).clientX,
      clientY: centre(12).clientY + 15,
    });
    fireEvent.pointerCancel(body, FINGER);
    fireEvent.scroll(body);
  };

  it("a tap in a gap takes the nearest word: caret and seek once, no selection, and the click after it is swallowed", () => {
    const { body, onCaret, onSeek, onSelect } = setup();
    tapAt(body, GAP);
    expect(onCaret.mock.calls).toEqual([[13, "tap"]]);
    expect(onSeek.mock.calls).toEqual([[13]]);
    expect(onSelect).not.toHaveBeenCalled();
    fireEvent.click(stop(13), { detail: 1 });
    expect(onCaret).toHaveBeenCalledTimes(1);
    expect(onSeek).toHaveBeenCalledTimes(1);
  });

  it("a tap nearer a turn's speaker row than its last word takes nothing, and one nearer the word takes the word", () => {
    const { body, onCaret, onSeek } = setup();
    tapAt(body, { clientX: 295, clientY: 100 });
    expect(onCaret).not.toHaveBeenCalled();
    expect(onSeek).not.toHaveBeenCalled();
    tapAt(body, { clientX: 295, clientY: 96 });
    expect(onCaret.mock.calls).toEqual([[19, "tap"]]);
  });

  it("a tap right of a line end takes its last word", () => {
    const { body, onCaret } = setup();
    tapAt(body, { clientX: 298, clientY: 62 });
    expect(onCaret.mock.calls).toEqual([[14, "tap"]]);
  });

  it("a tap beyond the caps takes nothing", () => {
    const { body, onCaret, onSeek } = setup();
    tapAt(body, { clientX: 304, clientY: 62 });
    tapAt(body, { clientX: 300, clientY: 400 });
    expect(onCaret).not.toHaveBeenCalled();
    expect(onSeek).not.toHaveBeenCalled();
  });

  it("makes no selection draft and arms no hold while it waits", () => {
    const { body, onSelectionStart } = setup();
    fireEvent.pointerDown(body, { ...FINGER, ...GAP });
    advance(499);
    expect(body).not.toHaveAttribute("data-selecting");
    expect(onSelectionStart).not.toHaveBeenCalled();
  });

  it("mouse and pen at the same point take nothing", () => {
    const { body, onCaret, onSeek } = setup();
    tapAt(body, GAP, MOUSE);
    tapAt(body, GAP, PEN);
    expect(onCaret).not.toHaveBeenCalled();
    expect(onSeek).not.toHaveBeenCalled();
  });

  it("a touch that moves 11 px is a scroll and takes nothing", () => {
    const { body, onCaret } = setup();
    fireEvent.pointerDown(body, { ...FINGER, ...GAP });
    fireEvent.pointerMove(body, { ...FINGER, clientX: 177, clientY: 73 });
    fireEvent.pointerUp(body, { ...FINGER, clientX: 177, clientY: 73 });
    expect(onCaret).not.toHaveBeenCalled();
  });

  it("a touch that drifts 10 px still taps", () => {
    const { body, onCaret } = setup();
    fireEvent.pointerDown(body, { ...FINGER, ...GAP });
    fireEvent.pointerMove(body, { ...FINGER, clientX: 177, clientY: 72 });
    fireEvent.pointerUp(body, { ...FINGER, ...GAP });
    expect(onCaret.mock.calls).toEqual([[13, "tap"]]);
  });

  it("a pointercancel takes nothing", () => {
    const { body, onCaret } = setup();
    fireEvent.pointerDown(body, { ...FINGER, ...GAP });
    fireEvent.pointerCancel(body, { ...FINGER, ...GAP });
    fireEvent.pointerUp(body, { ...FINGER, ...GAP });
    expect(onCaret).not.toHaveBeenCalled();
  });

  it("a lift after 500 ms takes nothing and starts no hold", () => {
    const { body, onCaret, onSelectionStart } = setup();
    fireEvent.pointerDown(body, { ...FINGER, ...GAP });
    advance(500);
    fireEvent.pointerUp(body, { ...FINGER, ...GAP });
    expect(onCaret).not.toHaveBeenCalled();
    expect(onSelectionStart).not.toHaveBeenCalled();
    expect(body).not.toHaveAttribute("data-selecting");
  });

  it("a lift at 499 ms still taps", () => {
    const { body, onCaret } = setup();
    fireEvent.pointerDown(body, { ...FINGER, ...GAP });
    advance(499);
    fireEvent.pointerUp(body, { ...FINGER, ...GAP });
    expect(onCaret).toHaveBeenCalledTimes(1);
  });

  it("a tap within 100 ms of the scroll a fling left takes nothing", () => {
    const { body, onCaret } = setup();
    fling(body);
    advance(100);
    tapAt(body, GAP);
    expect(onCaret).not.toHaveBeenCalled();
  });

  it("a tap 101 ms after that scroll takes the word", () => {
    const { body, onCaret } = setup();
    fling(body);
    advance(101);
    tapAt(body, GAP);
    expect(onCaret.mock.calls).toEqual([[13, "tap"]]);
  });

  it("a scroll that no fling left does not hold a tap back", () => {
    const { body, onCaret } = setup();
    fireEvent.scroll(body);
    tapAt(body, GAP);
    expect(onCaret).toHaveBeenCalledTimes(1);
  });

  it("a tap on a word is not held back by a fling's scroll, and keeps its click", () => {
    const { body, onCaret } = setup();
    fling(body);
    tapAt(stop(12), centre(12));
    fireEvent.click(stop(12), { detail: 1 });
    expect(onCaret.mock.calls).toEqual([[12, "tap"]]);
  });

  it("a fling ends at the next touch: after a word tap and a scroll, a gap tap snaps", () => {
    const { body, onCaret } = setup();
    fling(body);
    advance(200);
    tapAt(stop(12), centre(12));
    onCaret.mockClear();
    fireEvent.scroll(body);
    tapAt(body, GAP);
    expect(onCaret.mock.calls).toEqual([[13, "tap"]]);
  });

  it("a refused tap clears the fling: the next scroll and gap tap snap", () => {
    const { body, onCaret } = setup();
    fling(body);
    tapAt(body, GAP);
    expect(onCaret).not.toHaveBeenCalled();
    fireEvent.scroll(body);
    tapAt(body, GAP);
    expect(onCaret.mock.calls).toEqual([[13, "tap"]]);
  });

  it("after a gap press that never lifts, a same-id touch on a word still starts a hold", () => {
    const { body, onSelectionStart } = setup();
    fireEvent.pointerDown(body, { ...FINGER, ...GAP });
    fireEvent.pointerDown(stop(12), { ...FINGER, ...centre(12) });
    advance(500);
    expect(onSelectionStart).toHaveBeenCalledTimes(1);
  });

  it("after a gap press that never lifts, a mouse drag on words selects", () => {
    const { body, onSelect } = setup();
    fireEvent.pointerDown(body, { ...FINGER, ...GAP });
    drag(stop(12), 12, 14);
    fireEvent.pointerUp(body, { ...MOUSE, ...centre(14) });
    expect(onSelect.mock.calls).toEqual([[words(12, 14)]]);
  });

  it("after a gap press that never lifts and 500 ms, a new touch on a word taps it", () => {
    const { body, onCaret } = setup();
    fireEvent.pointerDown(body, { ...FINGER, ...GAP });
    advance(500);
    const other = { pointerId: 8, pointerType: "touch", isPrimary: true };
    fireEvent.pointerDown(stop(12), { ...other, ...centre(12) });
    fireEvent.pointerUp(stop(12), { ...other, ...centre(12) });
    fireEvent.click(stop(12), { detail: 1 });
    expect(onCaret.mock.calls).toEqual([[12, "tap"]]);
  });

  it("a tap on a button takes nothing, wherever it is", () => {
    const { onCaret, onSeek } = setup({
      turns: patchWords(SCRIPT_TURNS, spanPatch(2, 4, { mark: CUT })),
    });
    tapAt(screen.getByRole("button", { name: /^Cut, / }), GAP);
    expect(onCaret).not.toHaveBeenCalled();
    expect(onSeek).not.toHaveBeenCalled();
  });

  it("a tap inside the Fix text editor's own box takes nothing", () => {
    const { onCaret, onSeek } = setup({
      selection: words(12, 12),
      editing: { start: 12, end: 12 },
      renderEditor: () => <div>Fix text</div>,
    });
    tapAt(screen.getByText("Fix text"), GAP);
    expect(onCaret).not.toHaveBeenCalled();
    expect(onSeek).not.toHaveBeenCalled();
  });

  it("two snapped taps within 349 ms start Fix text on the snapped word, once", () => {
    const { body, onFixText } = setup();
    tapAt(body, GAP);
    expect(onFixText).not.toHaveBeenCalled();
    advance(349);
    tapAt(body, GAP);
    expect(onFixText.mock.calls).toEqual([
      [{ start: 13, end: 13 }, "double-tap"],
    ]);
    tapAt(body, GAP);
    expect(onFixText).toHaveBeenCalledTimes(1);
  });

  it("a snapped tap then a tap on that word is a double tap", () => {
    const { body, onFixText } = setup();
    tapAt(body, GAP);
    advance(100);
    tapAt(stop(13), centre(13));
    fireEvent.click(stop(13), { detail: 1 });
    expect(onFixText.mock.calls).toEqual([
      [{ start: 13, end: 13 }, "double-tap"],
    ]);
  });

  it("cancels the touchend of a snapped tap, and leaves other touchends alone", () => {
    const { body } = setup();
    tapAt(body, GAP);
    expect(fireEvent.touchEnd(body)).toBe(false);
    expect(fireEvent.touchEnd(body)).toBe(true);
    tapAt(stop(12), centre(12));
    expect(fireEvent.touchEnd(stop(12))).toBe(true);
  });

  it("a tap on the time button or the speaker row takes nothing", () => {
    const onSeekTurn = vi.fn();
    const { onCaret, onSeek, body } = setup({ onSeekTurn });
    tapAt(screen.getByRole("button", { name: "Go to 12:04" }), GAP);
    const margin = body.querySelector<HTMLElement>(".sys-script-margin");
    if (!margin) throw new Error("no margin");
    tapAt(margin, GAP);
    expect(onCaret).not.toHaveBeenCalled();
    expect(onSeek).not.toHaveBeenCalled();
    expect(onSeekTurn).not.toHaveBeenCalled();
  });

  it("a tap inside the Fix text editor takes nothing", () => {
    const { onCaret, onSeek } = setup({
      selection: words(12, 12),
      editing: { start: 12, end: 12 },
      renderEditor: () => <input aria-label="Fix text" defaultValue="small" />,
    });
    tapAt(screen.getByRole("textbox", { name: "Fix text" }), GAP);
    expect(onCaret).not.toHaveBeenCalled();
    expect(onSeek).not.toHaveBeenCalled();
  });

  it("a second finger drops the tap", () => {
    const { body, onCaret } = setup();
    fireEvent.pointerDown(body, { ...FINGER, ...GAP });
    fireEvent.pointerDown(body, {
      pointerId: 8,
      pointerType: "touch",
      isPrimary: false,
      clientX: 20,
      clientY: 62,
    });
    fireEvent.pointerUp(body, { ...FINGER, ...GAP });
    expect(onCaret).not.toHaveBeenCalled();
  });

  it("a press on a grip takes no snap", () => {
    const { container, onCaret } = setup({ selection: words(12, 12) });
    const grip = container.querySelector<HTMLElement>(
      '.sys-handle[data-edge="end"]',
    );
    if (!grip) throw new Error("no end grip");
    onCaret.mockClear();
    tapAt(grip, GAP);
    expect(onCaret).not.toHaveBeenCalled();
  });
});

describe("ScriptPane edge scrolling", () => {
  it("scrolls the body while a drag sits in the bottom band, re-reading the head, and stops at the end", () => {
    vi.useFakeTimers({
      toFake: ["requestAnimationFrame", "cancelAnimationFrame", "setTimeout"],
    });
    const { body, onUserScroll, onSelectionChange } = setup();
    let top = 0;
    Object.defineProperty(body, "scrollTop", {
      configurable: true,
      get: () => top,
      set: (value: number) => {
        top = Math.min(value, 60);
      },
    });
    handScrollRegistry.clear();
    drag(stop(12), 12, 14);
    const inBand = { ...MOUSE, clientX: 10, clientY: 190 };
    fireEvent.pointerMove(body, inBand);
    advance(16);
    expect(top).toBeGreaterThan(0);
    expect(handScrollRegistry.recent("script", performance.now())).toBe(true);
    expect(handScrollRegistry.recent("timeline", performance.now())).toBe(
      false,
    );
    advance(16 * 40);
    expect(top).toBe(60);
    expect(onUserScroll).toHaveBeenCalledTimes(1);
    const calls = onSelectionChange.mock.calls.length;
    advance(16 * 10);
    expect(onSelectionChange.mock.calls.length).toBe(calls);
    fireEvent.pointerUp(body, inBand);
  });

  it("does not scroll when the pointer is in the middle", () => {
    vi.useFakeTimers({
      toFake: ["requestAnimationFrame", "cancelAnimationFrame"],
    });
    const { body } = setup();
    let top = 0;
    Object.defineProperty(body, "scrollTop", {
      configurable: true,
      get: () => top,
      set: (value: number) => {
        top = value;
      },
    });
    drag(stop(12), 12, 14);
    advance(200);
    expect(top).toBe(0);
  });
});

describe("ScriptPane Fix text triggers", () => {
  it("a double-click selects the word and never starts Fix text", () => {
    const { onFixText, onSelect } = setup();
    fireEvent.click(word("small"), { detail: 1 });
    expect(onSelect).not.toHaveBeenCalled();
    fireEvent.click(word("small"), { detail: 2 });
    expect(onFixText).not.toHaveBeenCalled();
    expect(onSelect.mock.calls).toEqual([[words(12, 12)]]);
  });

  it("a triple-click selects the sentence around the word and nothing more", () => {
    const { onFixText, onSelect } = setup();
    fireEvent.click(word("small"), { detail: 3 });
    expect(onSelect.mock.calls.at(-1)).toEqual([words(5, 19)]);
    expect(onFixText).not.toHaveBeenCalled();
    fireEvent.click(word("show."), { detail: 3 });
    expect(onSelect.mock.calls.at(-1)).toEqual([words(0, 4)]);
  });

  it("Enter on a selected word starts Fix text on the whole selection; on another word it selects that word", async () => {
    const user = userEvent.setup();
    const { onFixText, onSelect, onPrimary } = setup({
      selection: words(12, 14),
    });
    word("room (selected)").focus();
    await user.keyboard("{Enter}");
    expect(onFixText.mock.calls).toEqual([[{ start: 12, end: 14 }, "enter"]]);
    expect(onPrimary).not.toHaveBeenCalled();
    word("sound").focus();
    await user.keyboard("{Enter}");
    expect(onSelect.mock.calls).toEqual([[words(15, 15)]]);
    expect(onFixText).toHaveBeenCalledTimes(1);
  });

  it("F2 starts Fix text on the selection when the word is in it, else on that word, and is the pane's key", () => {
    const { onFixText, onSelect } = setup({ selection: words(12, 14) });
    const window_ = vi.fn();
    window.addEventListener("keydown", window_);
    expect(fireEvent.keyDown(word("room (selected)"), { key: "F2" })).toBe(
      false,
    );
    fireEvent.keyDown(word("sound"), { key: "F2" });
    window.removeEventListener("keydown", window_);
    expect(window_).not.toHaveBeenCalled();
    expect(onFixText.mock.calls).toEqual([
      [{ start: 12, end: 14 }, "f2"],
      [{ start: 15, end: 15 }, "f2"],
    ]);
    expect(onSelect.mock.calls).toEqual([[words(15, 15)]]);
  });

  it("without onFixText, Enter runs the primary and F2 goes on to the keymap", () => {
    const { onPrimary } = setup({
      selection: words(12, 14),
      onFixText: undefined,
    });
    fireEvent.keyDown(word("room (selected)"), { key: "Enter" });
    expect(onPrimary).toHaveBeenCalledTimes(1);
    expect(fireEvent.keyDown(word("room (selected)"), { key: "F2" })).toBe(
      true,
    );
  });

  it("F2 on a cut pill is not Fix text", () => {
    const turns = patchWords(SCRIPT_TURNS, spanPatch(2, 4, { mark: CUT }));
    const { onFixText } = setup({ turns });
    expect(
      fireEvent.keyDown(screen.getByRole("button", { name: /^Cut, / }), {
        key: "F2",
      }),
    ).toBe(true);
    expect(onFixText).not.toHaveBeenCalled();
  });

  it("typing never edits: letters on a selected word reach the keymap untouched", async () => {
    const user = userEvent.setup();
    const { onFixText, onSelect, onPrimary } = setup({
      selection: words(12, 14),
    });
    const seen: string[] = [];
    const record = (event: KeyboardEvent) => {
      seen.push(`${event.key}:${event.defaultPrevented}`);
    };
    window.addEventListener("keydown", record);
    word("room (selected)").focus();
    await user.keyboard("cxim.a");
    window.removeEventListener("keydown", record);
    expect(seen).toEqual([
      "c:false",
      "x:false",
      "i:false",
      "m:false",
      ".:false",
      "a:false",
    ]);
    expect(onFixText).not.toHaveBeenCalled();
    expect(onSelect).not.toHaveBeenCalled();
    expect(onPrimary).not.toHaveBeenCalled();
  });
});

describe("ScriptPane text selection and copy", () => {
  it("copies the selected words as text, a line to a turn, with the collapsed cut left out", () => {
    const turns = patchWords(SCRIPT_TURNS, spanPatch(14, 14, { mark: CUT }));
    const { body } = setup({ turns, selection: words(12, 22) });
    const data = new Map<string, string>();
    const event = new Event("copy", { bubbles: true, cancelable: true });
    Object.assign(event, {
      clipboardData: { setData: (k: string, v: string) => data.set(k, v) },
    });
    expect(body.dispatchEvent(event)).toBe(false);
    expect([...data]).toEqual([
      ["text/plain", "small room sound like a large one.\nThanks for having"],
    ]);
  });

  it("leaves a copy from the Fix text field to the browser", () => {
    const setData = vi.fn();
    setup({
      selection: words(12, 12),
      editing: { start: 12, end: 12 },
      renderEditor: () => <input aria-label="Fix text" defaultValue="small" />,
    });
    const event = new Event("copy", { bubbles: true, cancelable: true });
    Object.assign(event, { clipboardData: { setData } });
    expect(
      screen.getByRole("textbox", { name: "Fix text" }).dispatchEvent(event),
    ).toBe(true);
    expect(setData).not.toHaveBeenCalled();
  });

  it("leaves a copy with a cut or nothing selected to the browser", () => {
    const { body } = setup({ selection: { kind: "cut", id: "x" } });
    const event = new Event("copy", { bubbles: true, cancelable: true });
    Object.assign(event, { clipboardData: { setData: vi.fn() } });
    expect(body.dispatchEvent(event)).toBe(true);
  });

  it("exposes anchors for the host: the word's key and the turn's id", () => {
    setup();
    expect(word("small")).toHaveAttribute("data-word-key", "episode:12");
    expect(screen.getAllByRole("group")[0]).toHaveAttribute(
      "data-turn-id",
      "t1",
    );
  });

  it("carries the host's presence anchor on a word, and none where the host gave none", () => {
    setup({
      turns: patchWords(SCRIPT_TURNS, {
        12: { anchor: "transcript:word:abc" },
      }),
    });
    expect(word("small")).toHaveAttribute(
      "data-presence-anchor",
      "transcript:word:abc",
    );
    expect(
      screen.getAllByRole("button", { name: /^\w/ })[0],
    ).not.toHaveAttribute("data-presence-anchor");
  });
});
