import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../../test/a11y";
import { FixTextField } from "./FixTextField";

function setup(value = "small room", over = {}) {
  const onDone = vi.fn();
  const view = render(
    <>
      <FixTextField
        value={value}
        label="Fix text, 2 words"
        onDone={onDone}
        {...over}
      />
      <button type="button">Elsewhere</button>
    </>,
  );
  return { onDone, ...view, field: screen.getByRole("textbox") };
}

describe("FixTextField", () => {
  it("takes focus with its words selected, named for the host's label", async () => {
    const { field, container } = setup();
    expect(field).toHaveAccessibleName("Fix text, 2 words");
    expect(field).toHaveFocus();
    expect(
      (field as HTMLInputElement).value.slice(
        (field as HTMLInputElement).selectionStart ?? 0,
        (field as HTMLInputElement).selectionEnd ?? 0,
      ),
    ).toBe("small room");
    await expectNoA11yViolations(container);
  });

  it("commits the new words on Enter, once", async () => {
    const user = userEvent.setup();
    const { onDone } = setup();
    await user.keyboard("tiny space{Enter}");
    screen.getByRole("button", { name: "Elsewhere" }).focus();
    expect(onDone.mock.calls).toEqual([["tiny space", "enter", "small room"]]);
  });

  it("squeezes spaces and trims the ends", async () => {
    const user = userEvent.setup();
    const { onDone } = setup();
    await user.keyboard("  big   quiet room {Enter}");
    expect(onDone.mock.calls).toEqual([
      ["big quiet room", "enter", "small room"],
    ]);
  });

  it("reverts on Esc and does not commit when focus then leaves", async () => {
    const user = userEvent.setup();
    const { onDone } = setup();
    await user.keyboard("other{Escape}");
    await user.click(screen.getByRole("button", { name: "Elsewhere" }));
    expect(onDone.mock.calls).toEqual([[null, "escape", "small room"]]);
  });

  it("keeps Esc from reaching the pane or a sheet around the field", () => {
    const { field } = setup();
    expect(fireEvent.keyDown(field, { key: "Escape" })).toBe(false);
  });

  it("commits on a click outside", async () => {
    const user = userEvent.setup();
    const { onDone } = setup();
    await user.keyboard("tiny space");
    await user.click(screen.getByRole("button", { name: "Elsewhere" }));
    expect(onDone.mock.calls).toEqual([["tiny space", "blur", "small room"]]);
  });

  it("commits when a connected input blurs", async () => {
    const { field, onDone } = setup();
    fireEvent.change(field, { target: { value: "tiny space" } });
    await act(async () => {
      fireEvent.blur(field);
      await Promise.resolve();
    });
    expect(onDone.mock.calls).toEqual([["tiny space", "blur", "small room"]]);
  });

  it("commits once when a connected blur coincides with a harmless rerender", async () => {
    const onDone = vi.fn();
    const previousOnDone = (
      text: string | null,
      via: "enter" | "tab" | "blur" | "escape",
      original: string,
    ) => onDone(text, via, original);
    const currentOnDone = (
      text: string | null,
      via: "enter" | "tab" | "blur" | "escape",
      original: string,
    ) => onDone(text, via, original);
    const { rerender } = render(
      <FixTextField value="small room" label="Fix" onDone={previousOnDone} />,
    );
    const field = screen.getByRole("textbox");
    fireEvent.change(field, { target: { value: "tiny space" } });

    act(() => {
      field.dispatchEvent(new FocusEvent("blur"));
      rerender(
        <FixTextField value="small room" label="Fix" onDone={currentOnDone} />,
      );
    });
    await act(async () => {
      await Promise.resolve();
    });

    expect(onDone.mock.calls).toEqual([["tiny space", "blur", "small room"]]);
  });

  it("commits on Tab and says so, so the host can step to the next unsure word", async () => {
    const user = userEvent.setup();
    const { onDone } = setup();
    await user.keyboard("tiny space{Tab}");
    expect(onDone.mock.calls).toEqual([["tiny space", "tab", "small room"]]);
    expect(screen.getByRole("textbox")).toHaveFocus();
  });

  it("changes nothing for the same words or an empty field", async () => {
    const user = userEvent.setup();
    const same = setup();
    await user.keyboard("{Enter}");
    expect(same.onDone.mock.calls).toEqual([[null, "enter", "small room"]]);
    same.unmount();
    const empty = setup();
    await user.keyboard("{Backspace}");
    await user.click(screen.getByRole("button", { name: "Elsewhere" }));
    expect(empty.onDone.mock.calls).toEqual([[null, "blur", "small room"]]);
  });

  it("refuses an empty field at Enter and Tab with the reason, and stays open", async () => {
    const user = userEvent.setup();
    const { onDone } = setup();
    const field = screen.getByRole("textbox");
    await user.clear(field);
    await user.keyboard("{Enter}");
    expect(onDone).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Text cannot be empty.",
    );
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(field).toHaveFocus();
    await user.keyboard("{Tab}");
    expect(onDone).not.toHaveBeenCalled();
    await user.keyboard("ok{Enter}");
    expect(onDone.mock.calls).toEqual([["ok", "enter", "small room"]]);
  });

  it("waits while an input method is composing", () => {
    const { field, onDone } = setup();
    fireEvent.keyDown(field, { key: "Enter", isComposing: true });
    fireEvent.keyDown(field, { key: "Enter", keyCode: 229 });
    fireEvent.keyDown(field, { key: "Escape", keyCode: 229 });
    expect(onDone).not.toHaveBeenCalled();
  });

  it("restores and reports the raw draft without losing focus", async () => {
    const user = userEvent.setup();
    const onDraftChange = vi.fn();
    render(
      <FixTextField
        value="original"
        initialDraft={{ text: "  draft ", selected: [4, 4] }}
        label="Fix"
        onDone={vi.fn()}
        onDraftChange={onDraftChange}
      />,
    );
    const field = screen.getByRole("textbox");
    expect(field).toHaveValue("  draft ");
    expect(field).toHaveFocus();
    await user.keyboard("m");
    expect(field).toHaveValue("  drmaft ");
    expect(onDraftChange).toHaveBeenLastCalledWith({
      text: "  drmaft ",
      selected: [5, 5],
    });
    expect(field).toHaveFocus();
  });

  it("hands the host the words it opened with, even after the value prop moves on", async () => {
    const user = userEvent.setup();
    const onDone = vi.fn();
    const { rerender } = render(
      <FixTextField value="small room" label="Fix" onDone={onDone} />,
    );
    rerender(<FixTextField value="tiny space" label="Fix" onDone={onDone} />);
    await user.keyboard("big hall{Enter}");
    expect(onDone.mock.calls).toEqual([["big hall", "enter", "small room"]]);
  });

  it("stays open with the typing and the reason when the host answers with a message", async () => {
    const user = userEvent.setup();
    const onDone = vi
      .fn()
      .mockResolvedValueOnce("The transcript changed. Try again.")
      .mockResolvedValueOnce(undefined);
    render(<FixTextField value="small room" label="Fix" onDone={onDone} />);
    await user.keyboard("tiny space{Enter}");
    const field = screen.getByRole("textbox");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The transcript changed. Try again.",
    );
    expect(field).toHaveValue("tiny space");
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(field).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(onDone).toHaveBeenCalledTimes(2);
    expect(onDone.mock.calls[1]).toEqual(["tiny space", "enter", "small room"]);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("stays open when the host's promise rejects, and is read only while it works", async () => {
    const user = userEvent.setup();
    let fail: (reason: Error) => void = () => undefined;
    const onDone = vi.fn(
      () => new Promise<void>((_, reject) => (fail = reject)),
    );
    render(<FixTextField value="small room" label="Fix" onDone={onDone} />);
    await user.keyboard("tiny space{Enter}{Enter}");
    const field = screen.getByRole("textbox");
    expect(field).toHaveAttribute("readonly");
    expect(onDone).toHaveBeenCalledTimes(1);
    await act(async () => fail(new Error("Offline.")));
    expect(screen.getByRole("alert")).toHaveTextContent("Offline.");
    expect(field).not.toHaveAttribute("readonly");
    expect(field).toHaveValue("tiny space");
  });

  it("closes for good when the host takes the words", async () => {
    const user = userEvent.setup();
    const onDone = vi.fn().mockResolvedValue(undefined);
    render(<FixTextField value="small room" label="Fix" onDone={onDone} />);
    await user.keyboard("tiny space{Enter}{Enter}");
    expect(onDone).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("holds a commit the host's validation refuses and says why", async () => {
    const user = userEvent.setup();
    const validate = vi.fn((text: string) =>
      text === "" ? "Enter a name." : undefined,
    );
    const { onDone } = setup("small room", { validate });
    await user.keyboard("{Backspace}{Enter}");
    expect(screen.getByRole("alert")).toHaveTextContent("Enter a name.");
    expect(onDone).not.toHaveBeenCalled();
    await user.keyboard("tiny{Enter}");
    expect(onDone.mock.calls).toEqual([["tiny", "enter", "small room"]]);
  });

  it("cancels instead of committing when leaving is off", async () => {
    const user = userEvent.setup();
    const { onDone } = setup("small room", { commitOnBlur: false });
    await user.keyboard("tiny space");
    await user.click(screen.getByRole("button", { name: "Elsewhere" }));
    expect(onDone.mock.calls).toEqual([[null, "blur", "small room"]]);
  });

  it("lets Tab leave a field that applies on Enter only, without committing", async () => {
    const user = userEvent.setup();
    const { onDone } = setup("small room", { commitOnBlur: false });
    await user.keyboard("tiny space{Tab}");
    expect(screen.getByRole("button", { name: "Elsewhere" })).toHaveFocus();
    expect(onDone.mock.calls).toEqual([[null, "blur", "small room"]]);
  });

  it("saves no draft when the field is removed rather than left", async () => {
    const user = userEvent.setup();
    const { onDone, field } = setup();
    await user.keyboard("tiny space");
    const parent = field.parentElement as HTMLElement;
    field.remove();
    field.dispatchEvent(new FocusEvent("blur"));
    parent.append(field);
    expect(onDone).not.toHaveBeenCalled();
  });

  it("does not save when a connected blur is followed by same-turn removal", async () => {
    const { field, onDone, unmount } = setup();
    fireEvent.change(field, { target: { value: "tiny space" } });

    act(() => {
      field.dispatchEvent(new FocusEvent("blur"));
      unmount();
    });
    await act(async () => {
      await Promise.resolve();
    });

    expect(onDone).not.toHaveBeenCalled();
  });
  describe("Cancel button", () => {
    const withCancel = (over = {}) =>
      setup("small room", { cancelLabel: "Cancel fix", ...over });

    it("renders no Cancel unless the host names it", () => {
      setup();
      expect(screen.queryByRole("button", { name: "Cancel fix" })).toBeNull();
    });

    it("discards the draft on a click and never commits", async () => {
      const user = userEvent.setup();
      const { onDone } = withCancel();
      await user.keyboard("tiny space");
      await user.click(screen.getByRole("button", { name: "Cancel fix" }));
      await act(async () => {
        await Promise.resolve();
      });
      expect(onDone.mock.calls).toEqual([[null, "escape", "small room"]]);
    });

    it("discards when the input blurs before the click lands", async () => {
      const { field, onDone } = withCancel();
      fireEvent.change(field, { target: { value: "tiny space" } });
      const cancel = screen.getByRole("button", { name: "Cancel fix" });
      fireEvent.pointerDown(cancel);
      await act(async () => {
        field.blur();
        await Promise.resolve();
      });
      fireEvent.click(cancel);
      expect(onDone.mock.calls).toEqual([[null, "escape", "small room"]]);
    });

    it("commits on blur again once the press is abandoned", async () => {
      const { field, onDone } = withCancel();
      fireEvent.change(field, { target: { value: "tiny space" } });
      const cancel = screen.getByRole("button", { name: "Cancel fix" });
      fireEvent.pointerDown(cancel);
      fireEvent.pointerCancel(cancel);
      await act(async () => {
        fireEvent.blur(field);
        await Promise.resolve();
      });
      expect(onDone.mock.calls).toEqual([["tiny space", "blur", "small room"]]);
    });

    it("commits on blur once the armed press goes stale without a click", async () => {
      vi.useFakeTimers();
      try {
        const { field, onDone } = withCancel();
        fireEvent.change(field, { target: { value: "tiny space" } });
        fireEvent.pointerDown(
          screen.getByRole("button", { name: "Cancel fix" }),
        );
        await act(async () => {
          await vi.advanceTimersByTimeAsync(1000);
        });
        await act(async () => {
          fireEvent.blur(field);
          await Promise.resolve();
        });
        expect(onDone.mock.calls).toEqual([
          ["tiny space", "blur", "small room"],
        ]);
      } finally {
        vi.useRealTimers();
      }
    });

    it("still discards on a blur that lands inside the arm window", async () => {
      vi.useFakeTimers();
      try {
        const { field, onDone } = withCancel();
        fireEvent.change(field, { target: { value: "tiny space" } });
        fireEvent.pointerDown(
          screen.getByRole("button", { name: "Cancel fix" }),
        );
        await act(async () => {
          await vi.advanceTimersByTimeAsync(100);
          field.blur();
          await Promise.resolve();
        });
        expect(onDone.mock.calls).toEqual([[null, "escape", "small room"]]);
      } finally {
        vi.useRealTimers();
      }
    });

    it("does not arm a press made while a save is in flight", async () => {
      const user = userEvent.setup();
      let settle: (reason: string) => void = () => undefined;
      const onDone = vi.fn(
        () =>
          new Promise<string>((resolve) => {
            settle = resolve;
          }),
      );
      render(
        <>
          <FixTextField
            value="small room"
            label="Fix"
            cancelLabel="Cancel fix"
            onDone={onDone}
          />
          <button type="button">Elsewhere</button>
        </>,
      );
      await user.keyboard("tiny space{Enter}");
      fireEvent.pointerDown(screen.getByRole("button", { name: "Cancel fix" }));
      await act(async () => {
        settle("Offline.");
        await Promise.resolve();
      });
      expect(await screen.findByRole("alert")).toHaveTextContent("Offline.");
      await act(async () => {
        screen.getByRole("textbox").blur();
        await Promise.resolve();
      });
      expect(onDone.mock.calls).toEqual([
        ["tiny space", "enter", "small room"],
        ["tiny space", "blur", "small room"],
      ]);
    });

    it("stays out of the tab order and keeps focus in the input on press", () => {
      const { field } = withCancel();
      const cancel = screen.getByRole("button", { name: "Cancel fix" });
      expect(cancel).toHaveAttribute("tabindex", "-1");
      expect(fireEvent.mouseDown(cancel)).toBe(false);
      expect(field).toHaveFocus();
    });

    it("does nothing while the host is saving", async () => {
      const user = userEvent.setup();
      let finish!: (reason: string) => void;
      const onDone = vi.fn(
        () =>
          new Promise<string>((resolve) => {
            finish = resolve;
          }),
      );
      render(
        <FixTextField
          value="small room"
          label="Fix"
          cancelLabel="Cancel fix"
          onDone={onDone}
        />,
      );
      const field = screen.getByRole("textbox", { name: "Fix" });
      expect(field).not.toHaveAccessibleDescription();
      await user.keyboard("tiny space{Enter}");
      expect(field).toHaveAccessibleDescription("Saving this change…");
      expect(field).toHaveFocus();
      expect(field).toHaveValue("tiny space");
      expect(field).toHaveAttribute("readonly");
      expect(screen.getByText("Saving this change…")).toHaveClass("sr-only");
      expect(screen.queryByRole("status")).toBeNull();
      const cancel = screen.getByRole("button", { name: "Cancel fix" });
      expect(cancel).toHaveAttribute("aria-disabled", "true");
      expect(cancel).toHaveAccessibleDescription("Saving this change…");
      await user.click(cancel);
      await user.keyboard("{Enter}{Escape}");
      expect(onDone).toHaveBeenCalledTimes(1);
      await act(async () => finish("Offline."));
      expect(field).not.toHaveAttribute("readonly");
      expect(field).toHaveAccessibleDescription("Offline.");
      expect(field).toHaveValue("tiny space");
      expect(cancel).toHaveAccessibleDescription("Cancel fix (Esc)");
      expect(screen.queryByText("Saving this change…")).toBeNull();
    });

    it("discards after a refused commit", async () => {
      const user = userEvent.setup();
      const onDone = vi.fn().mockResolvedValueOnce("Offline.");
      render(
        <FixTextField
          value="small room"
          label="Fix"
          cancelLabel="Cancel fix"
          onDone={onDone}
        />,
      );
      await user.keyboard("tiny space{Enter}");
      expect(await screen.findByRole("alert")).toHaveTextContent("Offline.");
      await user.click(screen.getByRole("button", { name: "Cancel fix" }));
      await act(async () => {
        await Promise.resolve();
      });
      expect(onDone.mock.calls).toEqual([
        ["tiny space", "enter", "small room"],
        [null, "escape", "small room"],
      ]);
    });

    it("leaves a plain blur committing", async () => {
      const user = userEvent.setup();
      const { onDone } = withCancel();
      await user.keyboard("tiny space");
      await user.click(screen.getByRole("button", { name: "Elsewhere" }));
      expect(onDone.mock.calls).toEqual([["tiny space", "blur", "small room"]]);
    });
  });
});
