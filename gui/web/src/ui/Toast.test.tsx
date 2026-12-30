import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { userEvent as storyUser } from "storybook/test";
import { afterEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { expectNoA11yViolations } from "../test/a11y";
import { partial, rule } from "../test/cssRules";
import { BUSY_REASON } from "./disabledReason";
import { TOAST_CLIPPED_MAX_MS, TOAST_MS, TOAST_UNDO_MS, Toast } from "./Toast";
import * as stories from "./Toast.stories";

const region = () => document.querySelector(".ui-toast-region")!;

const LARGE_TEXT = "@container ui-toast-region (max-width: 14rem)";

function largeTextBlock(css: string): string {
  const start = css.indexOf(LARGE_TEXT);
  if (start < 0) throw new Error("No large-text toast block");
  let depth = 0;
  for (let i = css.indexOf("{", start); i < css.length; i += 1) {
    if (css[i] === "{") depth += 1;
    if (css[i] === "}") depth -= 1;
    if (depth === 0) return css.slice(start, i + 1);
  }
  throw new Error("Unclosed large-text toast block");
}

function compactRegion(): void {
  const style = document.createElement("style");
  style.textContent = ".ui-toast { --ui-toast-compact: 1; }";
  document.body.append(style);
}

describe("Toast", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    document.body.replaceChildren();
  });

  it("shows the action before Undo, disables it with a reason and keeps the toast up meanwhile", () => {
    vi.useFakeTimers();
    const onAction = vi.fn();
    const onDismiss = vi.fn();
    const { rerender } = render(
      <Toast
        toast={{ id: 1, message: "Cut" }}
        onDismiss={onDismiss}
        onUndo={vi.fn()}
        actionLabel="Cut all"
        onAction={onAction}
      />,
    );
    const names = screen.getAllByRole("button").map((b) => b.textContent);
    expect(names).toEqual(["Cut all", "Undo", "Dismiss"]);
    fireEvent.click(screen.getByRole("button", { name: "Cut all" }));
    expect(onAction).toHaveBeenCalledOnce();
    rerender(
      <Toast
        toast={{ id: 1, message: "Cut" }}
        onDismiss={onDismiss}
        onUndo={vi.fn()}
        actionLabel="Cut all"
        onAction={onAction}
        actionDisabledReason={BUSY_REASON}
      />,
    );
    expect(screen.getByRole("button", { name: "Cut all" })).toBeGated();
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS * 2);
    });
    expect(onDismiss).not.toHaveBeenCalled();
  });

  it("dismisses on Escape with focus inside the card, and keeps the key from the page", async () => {
    const onDismiss = vi.fn();
    const onWindowKey = vi.fn();
    window.addEventListener("keydown", onWindowKey);
    render(<Toast toast={{ id: 1, message: "Cut" }} onDismiss={onDismiss} />);
    screen.getByRole("button", { name: "Dismiss" }).focus();
    await userEvent.keyboard("{Escape}");
    window.removeEventListener("keydown", onWindowKey);
    expect(onDismiss).toHaveBeenCalledOnce();
    expect(onWindowKey).not.toHaveBeenCalled();
  });

  it("shows no action without a handler", () => {
    render(
      <Toast
        toast={{ id: 1, message: "Cut" }}
        onDismiss={vi.fn()}
        actionLabel="Cut all"
      />,
    );
    expect(screen.queryByRole("button", { name: "Cut all" })).toBeNull();
  });

  it("uses the current return target when a surviving card closes", () => {
    const oldTarget = document.createElement("button");
    const currentTarget = document.createElement("button");
    document.body.append(oldTarget, currentTarget);
    const returnFocusRef = { current: oldTarget };
    const { rerender } = render(
      <Toast
        toast={{ id: 1, message: "Saved" }}
        onDismiss={vi.fn()}
        returnFocusRef={returnFocusRef}
      />,
    );
    act(() => screen.getByRole("button", { name: "Dismiss" }).focus());
    oldTarget.remove();
    returnFocusRef.current = currentTarget;
    rerender(
      <Toast
        toast={null}
        onDismiss={vi.fn()}
        returnFocusRef={returnFocusRef}
      />,
    );
    expect(currentTarget).toHaveFocus();
  });

  it.each(["disabled", "inert", "hidden", "disconnected"])(
    "does not focus a return target that is %s",
    (invalid) => {
      const target = document.createElement("button");
      document.body.append(target);
      const returnFocusRef = { current: target };
      const { rerender } = render(
        <Toast
          toast={{ id: 1, message: "Saved" }}
          onDismiss={vi.fn()}
          returnFocusRef={returnFocusRef}
        />,
      );
      act(() => screen.getByRole("button", { name: "Dismiss" }).focus());
      if (invalid === "disabled") target.disabled = true;
      if (invalid === "inert") target.setAttribute("inert", "");
      if (invalid === "hidden") target.style.display = "none";
      if (invalid === "disconnected") target.remove();
      const focus = vi.spyOn(target, "focus");
      rerender(
        <Toast
          toast={null}
          onDismiss={vi.fn()}
          returnFocusRef={returnFocusRef}
        />,
      );
      expect(focus).not.toHaveBeenCalled();
    },
  );

  it("renders the message and wires Undo/Dismiss", async () => {
    const user = userEvent.setup();
    const onUndo = vi.fn();
    const onDismiss = vi.fn();
    render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={onUndo}
        onDismiss={onDismiss}
      />,
    );
    const status = region();
    expect(status).toHaveTextContent("Resolved comment at 00:12");
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(onUndo).toHaveBeenCalledOnce();
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("closes on a tap on the card at large text as an extra way, and Undo still undoes", async () => {
    const user = userEvent.setup();
    compactRegion();
    const onUndo = vi.fn();
    const onDismiss = vi.fn();
    render(
      <Toast
        toast={{ id: 1, message: "Removed Closing thoughts" }}
        onUndo={onUndo}
        onDismiss={onDismiss}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(onUndo).toHaveBeenCalledOnce();
    expect(onDismiss).not.toHaveBeenCalled();
    await user.click(screen.getByText("Removed Closing thoughts"));
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("closes a toast without Undo on a tap at large text", async () => {
    const user = userEvent.setup();
    compactRegion();
    const onDismiss = vi.fn();
    render(
      <Toast
        toast={{ id: 1, message: "Intro already starts at 0:12" }}
        onDismiss={onDismiss}
      />,
    );
    await user.click(document.querySelector(".ui-toast")!);
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("keeps a focusable Dismiss on an Undo-less toast in a 14 rem region, and Escape closes it", async () => {
    const user = userEvent.setup();
    compactRegion();
    const onDismiss = vi.fn();
    render(
      <div style={{ inlineSize: "14rem" }}>
        <Toast
          toast={{ id: 1, message: "Intro already starts at 0:12" }}
          onDismiss={onDismiss}
        />
      </div>,
    );
    const dismiss = screen.getByRole("button", { name: "Dismiss" });
    expect(dismiss).toBeVisible();
    expect(getComputedStyle(dismiss).display).not.toBe("none");
    dismiss.focus();
    expect(dismiss).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("keeps the card open on a tap while Dismiss shows", async () => {
    const user = userEvent.setup();
    const onDismiss = vi.fn();
    render(
      <Toast
        toast={{ id: 1, message: "Removed Closing thoughts" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
      />,
    );
    await user.click(screen.getByText("Removed Closing thoughts"));
    await user.click(document.querySelector(".ui-toast")!);
    expect(onDismiss).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Dismiss" })).toBeVisible();
  });

  it("gives a message that scrolls a keyboard stop, and one that fits none", async () => {
    const user = userEvent.setup();
    const overflows = vi
      .spyOn(Element.prototype, "scrollHeight", "get")
      .mockReturnValue(126);
    vi.spyOn(Element.prototype, "clientHeight", "get").mockReturnValue(107);
    const long = "Could not copy notes. Select it and copy by hand.";
    const { rerender } = render(
      <Toast toast={{ id: 1, message: long }} onDismiss={vi.fn()} />,
    );
    await user.tab();
    expect(screen.getByRole("group", { name: long })).toHaveFocus();
    await user.tab();
    expect(screen.getByRole("button", { name: "Dismiss" })).toHaveFocus();
    await expectNoA11yViolations(region() as HTMLElement);

    overflows.mockReturnValue(107);
    screen.getByRole("button", { name: "Dismiss" }).blur();
    rerender(<Toast toast={{ id: 2, message: "Cut" }} onDismiss={vi.fn()} />);
    expect(screen.queryByRole("group")).toBeNull();
    await user.tab();
    expect(screen.getByRole("button", { name: "Dismiss" })).toHaveFocus();
  });

  it("caps the card and keeps a visible Dismiss inside the large-text container query", () => {
    const base = partial("ui-toast.css");
    const css = partial("toast-progress.css");
    expect(rule(css, ".ui-toast-region")).toMatch(
      /container:\s*ui-toast-region\s*\/\s*inline-size;/,
    );
    const block = largeTextBlock(css);
    expect(block).not.toMatch(/display:\s*none/);
    expect(block).toMatch(/--ui-toast-compact:\s*1/);
    expect(block).toMatch(
      /html:is\(\[data-shell="phone"\], \[data-shell="tablet"\]\)\s+\.ui-toast-region--app\s+\.ui-toast\s*>\s*\[data-toast-dismiss\]\s*\{[^}]*flex:\s*0 0 auto;[^}]*min-block-size:\s*max\(\s*var\(--touch-fixed\),\s*min\(var\(--touch-min\),\s*calc\(25svh - 2 \* var\(--space-1\) - 1lh\)\)\s*\);/,
    );
    expect(block).toMatch(
      /\.ui-toast:not\(:has\(\.ui-toast-message--progress\)\)\s*\{[^}]*max-block-size:\s*25svh;/,
    );
    expect(block).toMatch(
      /\.ui-toast-message:not\(\.ui-toast-message--progress\)\s*\{[^}]*flex:\s*1 0 100%;[^}]*max-block-size:\s*min\(\s*3lh,\s*max\(1lh,\s*calc\(25svh - 2 \* var\(--space-1\) - var\(--touch-min\)\)\)/,
    );
    const outside = css.replace(block, "");
    expect(outside).not.toContain("data-toast-dismiss");
    expect(outside).not.toContain("25svh");
    const card = rule(base, ".ui-toast");
    expect(card).toContain("padding: var(--space-3) var(--space-3);");
    expect(card).not.toContain("max-block-size");
    expect(rule(base, ".ui-toast-message")).toContain("flex: 1 1 auto;");
  });

  it("leads with a decorative icon and names Undo as asked", async () => {
    const user = userEvent.setup();
    const onUndo = vi.fn();
    render(
      <Toast
        toast={{ id: 1, message: "3 cuts" }}
        icon={<svg data-testid="glyph" />}
        undoLabel="Undo all"
        onUndo={onUndo}
        onDismiss={vi.fn()}
      />,
    );
    expect(screen.getByTestId("glyph").closest("[aria-hidden]")).not.toBeNull();
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Undo all" }));
    expect(onUndo).toHaveBeenCalledOnce();
  });

  it("renders an empty region with no buttons when toast is null", () => {
    render(<Toast toast={null} onUndo={vi.fn()} onDismiss={vi.fn()} />);
    expect(region()).toBeEmptyDOMElement();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("lasts six seconds plain and ten with Undo", () => {
    vi.useFakeTimers();
    const plain = vi.fn();
    const withUndo = vi.fn();
    const { rerender } = render(
      <Toast
        toast={{ id: 1, message: "Guest link copied" }}
        onDismiss={plain}
      />,
    );
    act(() => {
      vi.advanceTimersByTime(5999);
    });
    expect(plain).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(plain).toHaveBeenCalledOnce();
    rerender(
      <Toast
        toast={{ id: 2, message: "Removed guest" }}
        onUndo={vi.fn()}
        onDismiss={withUndo}
      />,
    );
    act(() => {
      vi.advanceTimersByTime(9999);
    });
    expect(withUndo).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(withUndo).toHaveBeenCalledOnce();
  });

  it("holds on hover and resumes with the time that was left", () => {
    vi.useFakeTimers();
    const onDismiss = vi.fn();
    render(
      <Toast
        toast={{ id: 1, message: "Removed guest" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
      />,
    );
    const card = region().querySelector(".ui-toast")!;
    act(() => {
      vi.advanceTimersByTime(4000);
    });
    fireEvent.pointerEnter(card, { pointerType: "mouse" });
    act(() => {
      vi.advanceTimersByTime(60_000);
    });
    expect(onDismiss).not.toHaveBeenCalled();
    fireEvent.pointerLeave(card);
    act(() => {
      vi.advanceTimersByTime(5999);
    });
    expect(onDismiss).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("holds on focus and resumes with the time that was left", () => {
    vi.useFakeTimers();
    const onDismiss = vi.fn();
    render(
      <Toast
        toast={{ id: 1, message: "Removed guest" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
      />,
    );
    const undo = screen.getByRole("button", { name: "Undo" });
    act(() => {
      vi.advanceTimersByTime(7000);
    });
    act(() => {
      undo.focus();
    });
    act(() => {
      vi.advanceTimersByTime(60_000);
    });
    expect(onDismiss).not.toHaveBeenCalled();
    act(() => {
      undo.blur();
    });
    act(() => {
      vi.advanceTimersByTime(2999);
    });
    expect(onDismiss).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("auto-dismisses after the timeout", () => {
    vi.useFakeTimers();
    const onDismiss = vi.fn();
    render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
      />,
    );
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS - 1);
    });
    expect(onDismiss).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("pauses the timer while focused and resumes after blur", () => {
    vi.useFakeTimers();
    const onDismiss = vi.fn();
    render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
      />,
    );
    const undoButton = screen.getByRole("button", { name: "Undo" });
    act(() => {
      undoButton.focus();
    });
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS + 1000);
    });
    expect(onDismiss).not.toHaveBeenCalled();
    act(() => {
      undoButton.blur();
    });
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS);
    });
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("pauses the timer while hovered and resumes after pointerleave", () => {
    vi.useFakeTimers();
    const onDismiss = vi.fn();
    render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
      />,
    );
    const card = region().querySelector(".ui-toast");
    expect(card).not.toBeNull();
    fireEvent.pointerEnter(card!, { pointerType: "mouse" });
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS + 1000);
    });
    expect(onDismiss).not.toHaveBeenCalled();
    fireEvent.pointerLeave(card!);
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS);
    });
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("does not pause on touch pointerenter (no persistent hover)", () => {
    vi.useFakeTimers();
    const onDismiss = vi.fn();
    render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
      />,
    );
    fireEvent.pointerEnter(region().querySelector(".ui-toast")!, {
      pointerType: "touch",
    });
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS);
    });
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("restarts the timer when a new id replaces the toast", () => {
    vi.useFakeTimers();
    const onDismiss = vi.fn();
    const { rerender } = render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
      />,
    );
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS - 100);
    });
    rerender(
      <Toast
        toast={{ id: 2, message: "Resolved comment at 00:20" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
      />,
    );
    act(() => {
      vi.advanceTimersByTime(200);
    });
    expect(onDismiss).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS - 200);
    });
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("keeps the hover pause when a new id replaces the toast under the pointer", () => {
    vi.useFakeTimers();
    const onDismiss = vi.fn();
    const { rerender } = render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
      />,
    );
    const card = region().querySelector(".ui-toast");
    expect(card).not.toBeNull();
    fireEvent.pointerEnter(card!, { pointerType: "mouse" });
    rerender(
      <Toast
        toast={{ id: 2, message: "Resolved comment at 00:20" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
      />,
    );
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS + 1000);
    });
    expect(onDismiss).not.toHaveBeenCalled();
    fireEvent.pointerLeave(region().querySelector(".ui-toast")!);
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS);
    });
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("resets the hover pause after the toast closes", () => {
    vi.useFakeTimers();
    const onDismiss = vi.fn();
    const { rerender } = render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
      />,
    );
    fireEvent.pointerEnter(region().querySelector(".ui-toast")!, {
      pointerType: "mouse",
    });
    rerender(<Toast toast={null} onUndo={vi.fn()} onDismiss={onDismiss} />);
    rerender(
      <Toast
        toast={{ id: 2, message: "Resolved comment at 00:20" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
      />,
    );
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS);
    });
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("disables Undo when undoDisabledReason is set", () => {
    render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={vi.fn()}
        undoDisabledReason={BUSY_REASON}
      />,
    );
    const undo = screen.getByRole("button", { name: "Undo" });
    expect(undo).toBeGated();
    expect(undo).toHaveAttribute("data-tip", BUSY_REASON);
  });

  it("keeps Undo pressable and describes why it will not act at once with undoNote, paused while shown", async () => {
    vi.useFakeTimers();
    const onDismiss = vi.fn();
    const { container } = render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
        undoNote="Undo ready after save"
      />,
    );
    const undo = screen.getByRole("button", { name: "Undo" });
    expect(undo).toBeEnabled();
    expect(undo).toHaveAccessibleDescription(
      "Resolved comment at 00:12 Undo ready after save",
    );
    expect(screen.getByText("Undo ready after save")).toBeVisible();
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS + 1000);
    });
    expect(onDismiss).not.toHaveBeenCalled();
    vi.useRealTimers();
    await expectNoA11yViolations(container);
  });

  it("pauses the timer while Undo is disabled and restarts it after", () => {
    vi.useFakeTimers();
    const onDismiss = vi.fn();
    const { rerender } = render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
        undoDisabledReason={BUSY_REASON}
      />,
    );
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS + 1000);
    });
    expect(onDismiss).not.toHaveBeenCalled();
    rerender(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={onDismiss}
      />,
    );
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS - 1);
    });
    expect(onDismiss).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("dismisses a card that stays clipped once its clipped pause is spent", () => {
    vi.useFakeTimers();
    const onDismiss = vi.fn();
    render(
      <Toast
        toast={{ id: 1, message: "Refresh failed" }}
        onDismiss={onDismiss}
        visibility="clipped"
      />,
    );
    act(() => {
      vi.advanceTimersByTime(TOAST_CLIPPED_MAX_MS);
    });
    act(() => {
      vi.advanceTimersByTime(TOAST_MS - 1);
    });
    expect(onDismiss).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("preserves remaining time while clipped and through presentation changes", () => {
    vi.useFakeTimers();
    const onDismiss = vi.fn();
    const toast = { id: 1, message: "Time changed" };
    const { rerender } = render(<Toast toast={toast} onDismiss={onDismiss} />);
    const card = screen.getByText("Time changed").closest(".ui-toast");
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    rerender(
      <Toast toast={toast} onDismiss={onDismiss} visibility="clipped" />,
    );
    act(() => {
      vi.advanceTimersByTime(TOAST_CLIPPED_MAX_MS - 1000);
    });
    expect(onDismiss).not.toHaveBeenCalled();
    rerender(
      <Toast
        toast={toast}
        onDismiss={onDismiss}
        visibility="visible"
        className="flow"
      />,
    );
    expect(screen.getByText("Time changed").closest(".ui-toast")).toBe(card);
    act(() => {
      vi.advanceTimersByTime(2999);
    });
    expect(onDismiss).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("returns focus to returnFocusRef when it closes with focus inside", () => {
    const target = document.createElement("div");
    target.tabIndex = -1;
    document.body.appendChild(target);
    const focus = vi.spyOn(target, "focus");
    const returnFocusRef = { current: target };
    const { rerender } = render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={vi.fn()}
        returnFocusRef={returnFocusRef}
      />,
    );
    act(() => {
      screen.getByRole("button", { name: "Dismiss" }).focus();
    });
    rerender(
      <Toast
        toast={null}
        onUndo={vi.fn()}
        onDismiss={vi.fn()}
        returnFocusRef={returnFocusRef}
      />,
    );
    expect(document.activeElement).toBe(target);
    expect(focus).toHaveBeenCalledExactlyOnceWith({ preventScroll: true });
    target.remove();
  });

  it("does not move focus when it closes with focus elsewhere", () => {
    const target = document.createElement("div");
    target.tabIndex = -1;
    const other = document.createElement("button");
    document.body.append(target, other);
    const returnFocusRef = { current: target };
    const { rerender } = render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={vi.fn()}
        returnFocusRef={returnFocusRef}
      />,
    );
    other.focus();
    rerender(
      <Toast
        toast={null}
        onUndo={vi.fn()}
        onDismiss={vi.fn()}
        returnFocusRef={returnFocusRef}
      />,
    );
    expect(document.activeElement).toBe(other);
  });

  it("returns focus when a disabled Undo was blurred to <body> before closing", () => {
    const target = document.createElement("div");
    target.tabIndex = -1;
    document.body.appendChild(target);
    const returnFocusRef = { current: target };
    const { rerender } = render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={vi.fn()}
        returnFocusRef={returnFocusRef}
      />,
    );
    const undo = screen.getByRole("button", { name: "Undo" });
    act(() => {
      undo.focus();
    });
    rerender(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={vi.fn()}
        undoDisabledReason={BUSY_REASON}
        returnFocusRef={returnFocusRef}
      />,
    );
    // Chromium's focus fixup blurs a focused button once it is disabled
    // (relatedTarget null); jsdom's native .blur() no-ops on a disabled
    // element, so toggle the underlying DOM property off just long enough to
    // fire a real blur with relatedTarget null, then restore it to match the
    // disabled markup React rendered.
    expect(undo).toBeGated();
    act(() => {
      (undo as HTMLButtonElement).disabled = false;
      undo.blur();
      (undo as HTMLButtonElement).disabled = true;
    });
    rerender(
      <Toast
        toast={null}
        onUndo={vi.fn()}
        onDismiss={vi.fn()}
        returnFocusRef={returnFocusRef}
      />,
    );
    expect(document.activeElement).toBe(target);
  });

  it("does not move focus when focus left the toast for another element", () => {
    const target = document.createElement("div");
    target.tabIndex = -1;
    const other = document.createElement("button");
    document.body.append(target, other);
    const returnFocusRef = { current: target };
    const { rerender } = render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={vi.fn()}
        returnFocusRef={returnFocusRef}
      />,
    );
    act(() => {
      screen.getByRole("button", { name: "Dismiss" }).focus();
    });
    act(() => {
      other.focus();
    });
    rerender(
      <Toast
        toast={null}
        onUndo={vi.fn()}
        onDismiss={vi.fn()}
        returnFocusRef={returnFocusRef}
      />,
    );
    expect(document.activeElement).toBe(other);
  });

  it("is axe-clean with a toast shown", async () => {
    const { container } = render(
      <Toast
        toast={{ id: 1, message: "Resolved comment at 00:12" }}
        onUndo={vi.fn()}
        onDismiss={vi.fn()}
      />,
    );
    await expectNoA11yViolations(container);
  });

  it("shows no Undo without onUndo, and auto-dismisses", () => {
    vi.useFakeTimers();
    const onDismiss = vi.fn();
    render(
      <Toast
        toast={{ id: 1, message: "Guest link copied" }}
        onDismiss={onDismiss}
      />,
    );
    expect(region()).toHaveTextContent("Guest link copied");
    expect(
      screen.queryByRole("button", { name: "Undo" }),
    ).not.toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(TOAST_MS);
    });
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("describes Undo by the message it reverses", () => {
    render(
      <Toast
        toast={{ id: 1, message: "Removed guest" }}
        onUndo={vi.fn()}
        onDismiss={vi.fn()}
      />,
    );
    expect(
      screen.getByRole("button", { name: "Undo" }),
    ).toHaveAccessibleDescription("Removed guest");
  });

  it("is never a live region: the shell's one region speaks the message", async () => {
    const { container } = render(
      <Toast
        className="ui-toast-region--app"
        toast={{ id: 1, message: "Reordered track" }}
        onDismiss={vi.fn()}
      />,
    );
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(region()).not.toHaveAttribute("aria-live");
    expect(container.firstElementChild).toHaveClass(
      "ui-toast-region",
      "ui-toast-region--app",
    );
    expect(screen.getByText("Reordered track")).toBeVisible();
    await expectNoA11yViolations(container);
  });

  it("lifts a toast that carries Undo or an action above a modal dialog, and a plain one not", () => {
    const { rerender } = render(
      <Toast toast={{ id: 1, message: "Saved" }} onDismiss={vi.fn()} />,
    );
    expect(region()).not.toHaveClass("ui-toast-region--actionable");
    rerender(
      <Toast
        toast={{ id: 1, message: "Link stopped." }}
        onUndo={vi.fn()}
        onDismiss={vi.fn()}
      />,
    );
    expect(region()).toHaveClass("ui-toast-region--actionable");
    rerender(
      <Toast
        toast={{ id: 2, message: "Cut" }}
        actionLabel="Cut all"
        onAction={vi.fn()}
        onDismiss={vi.fn()}
      />,
    );
    expect(region()).toHaveClass("ui-toast-region--actionable");
    rerender(<Toast toast={null} onUndo={vi.fn()} onDismiss={vi.fn()} />);
    expect(region()).not.toHaveClass("ui-toast-region--actionable");
  });

  it("styles an error apart from a status", () => {
    const { rerender } = render(
      <Toast toast={{ id: 1, message: "Saved" }} onDismiss={vi.fn()} />,
    );
    expect(document.querySelector(".ui-toast")).not.toHaveClass(
      "ui-toast--error",
    );
    rerender(
      <Toast
        toast={{ id: 2, message: "Refresh failed", tone: "error" }}
        onDismiss={vi.fn()}
      />,
    );
    expect(document.querySelector(".ui-toast")).toHaveClass("ui-toast--error");
  });
});

setProjectAnnotations(preview);

const MESSAGE = "Resolved comment at 00:12";

async function show(
  story: (typeof stories)[Exclude<keyof typeof stories, "default">],
) {
  const Story = composeStory({ ...story, play: undefined }, stories.default);
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return {
    canvasElement,
    args: Story.args as NonNullable<typeof stories.default.args> &
      Record<string, unknown>,
  };
}

describe("Toast stories", () => {
  it("shown story", async () => {
    const { canvasElement } = await show(stories.Shown);
    const status = canvasElement.querySelector(".ui-toast-region")!;
    await waitFor(() => expect(status).toHaveTextContent(MESSAGE));
  });

  it("undo and dismiss story", async () => {
    const { args, canvasElement } = await show(stories.UndoAndDismiss);
    const canvas = within(canvasElement);
    const status = canvasElement.querySelector(".ui-toast-region")!;
    await waitFor(() => expect(status).toHaveTextContent(MESSAGE));
    await storyUser.click(canvas.getByRole("button", { name: "Undo" }));
    expect(args.onUndo).toHaveBeenCalledOnce();
    await waitFor(() => expect(status).toHaveTextContent(""));
    await storyUser.click(canvas.getByRole("button", { name: "Show toast" }));
    await waitFor(() => expect(status).toHaveTextContent(MESSAGE));
    await storyUser.click(canvas.getByRole("button", { name: "Dismiss" }));
    expect(args.onDismiss).toHaveBeenCalledOnce();
  });

  it("undo unavailable story", async () => {
    const { canvasElement } = await show(stories.UndoUnavailable);
    const canvas = within(canvasElement);
    const status = canvasElement.querySelector(".ui-toast-region")!;
    await waitFor(() => expect(status).toHaveTextContent(MESSAGE));
    expect(canvas.getByRole("button", { name: "Undo" })).toBeGated();
  });

  it("undo ready after save story", async () => {
    const { canvasElement } = await show(stories.UndoReadyAfterSave);
    const canvas = within(canvasElement);
    expect(canvas.getByRole("button", { name: "Undo" })).toBeEnabled();
    expect(canvas.getByText("Undo ready after save")).toBeVisible();
  });

  it("phone story", async () => {
    const { canvasElement } = await show(stories.Phone);
    const status = canvasElement.querySelector(".ui-toast-region")!;
    await waitFor(() => expect(status).toHaveTextContent(MESSAGE));
  });

  it("without undo story", async () => {
    const { canvasElement } = await show(stories.WithoutUndo);
    const canvas = within(canvasElement);
    const status = canvasElement.querySelector(".ui-toast-region")!;
    await waitFor(() => expect(status).toHaveTextContent("Guest link copied"));
    expect(canvas.queryByRole("button", { name: "Undo" })).toBeNull();
  });
});
