import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { createRef, useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { stubMatchMedia } from "../test/matchMedia";
import { Composer, type ComposerProps } from "./Composer";
import * as stories from "./Composer.stories";
import { composerBlock } from "./composerBlock";

function Harness(props: Partial<ComposerProps> & { start?: string }) {
  const { start = "", onBodyChange, ...rest } = props;
  const [body, setBody] = useState(start);
  return (
    <Composer
      body={body}
      onSubmit={() => undefined}
      {...rest}
      onBodyChange={(value, edit) => {
        setBody(value);
        onBodyChange?.(value, edit);
      }}
    />
  );
}

const field = () => screen.getByRole("textbox", { name: "Comment" });
const submit = (name = "Post") => screen.getByRole("button", { name });
const noop = () => undefined;

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Composer", () => {
  it("draws a Close button only with a handler, and runs it", async () => {
    const onClose = vi.fn();
    const { rerender } = render(<Harness />);
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
    rerender(<Harness onClose={onClose} />);
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("tells the caller when a body change happens during an IME composition", () => {
    const onBodyChange = vi.fn();
    render(<Harness onBodyChange={onBodyChange} start="a" />);
    fireEvent.input(field(), { target: { value: "" }, isComposing: true });
    fireEvent.change(field(), { target: { value: "b" } });
    expect(onBodyChange).toHaveBeenNthCalledWith(1, "", {
      composing: true,
      undo: false,
    });
    expect(onBodyChange).toHaveBeenNthCalledWith(2, "b", {
      composing: false,
      undo: false,
    });
  });

  it("reports the settled value when a composition ends, so a cancelled one that left the field empty is not missed", () => {
    const onBodyChange = vi.fn();
    render(<Harness onBodyChange={onBodyChange} start="a" />);
    fireEvent.compositionStart(field());
    fireEvent.input(field(), { target: { value: "" }, isComposing: true });
    fireEvent.compositionEnd(field());
    expect(onBodyChange).toHaveBeenLastCalledWith("", {
      composing: false,
      undo: false,
    });
  });

  it("does not flag a redo as an undo", () => {
    const onBodyChange = vi.fn();
    render(<Harness onBodyChange={onBodyChange} />);
    fireEvent.input(field(), {
      target: { value: "a" },
      inputType: "historyRedo",
    });
    expect(onBodyChange).toHaveBeenCalledWith("a", {
      composing: false,
      undo: false,
    });
  });

  it("flags a change the browser's undo made", () => {
    const onBodyChange = vi.fn();
    render(<Harness onBodyChange={onBodyChange} />);
    fireEvent.input(field(), {
      target: { value: "a" },
      inputType: "historyUndo",
    });
    expect(onBodyChange).toHaveBeenCalledWith("a", {
      composing: false,
      undo: true,
    });
  });

  it("shows why Post is off beside it, wired as its description, until there is text", async () => {
    render(<Harness explainEmpty />);
    const note = screen.getByText("Write a comment to post.");
    expect(note).toBeVisible();
    expect(submit()).toHaveAccessibleDescription("Write a comment to post.");
    await userEvent.type(field(), "Cut this");
    expect(screen.queryByText("Write a comment to post.")).toBeNull();
    expect(submit()).not.toHaveAttribute("aria-describedby");
  });

  it("keeps the empty-field reason off reply and Ask fields, which still show the busy reason", () => {
    const { rerender } = render(<Harness compact />);
    expect(screen.queryByText("Write a comment to post.")).toBeNull();
    expectTip(submit(), "Write a comment to post.");
    rerender(<Harness compact start="Hi" state="posting" />);
    expect(
      screen.getByText("Wait for the current action to finish."),
    ).toBeVisible();
  });

  it("says who posts when the name is saved, and Change name brings the field back focused", async () => {
    const user = userEvent.setup();
    render(<Harness name={{ value: "Maya", onChange: noop, saved: true }} />);
    expect(screen.queryByRole("textbox", { name: "Your name" })).toBeNull();
    expect(screen.getByText("Maya")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Change name/ }));
    const who = screen.getByRole("textbox", { name: "Your name" });
    expect(who).toHaveValue("Maya");
    expect(who).toHaveFocus();
    expect(screen.queryByRole("button", { name: /Change name/ })).toBeNull();
  });

  it("folds back to Posting as when a post goes through", async () => {
    const user = userEvent.setup();
    const props = { onBodyChange: noop, onSubmit: noop };
    const { rerender } = render(
      <Composer
        body="Hi"
        {...props}
        name={{ value: "Dana", onChange: noop, saved: true, postedRev: 0 }}
      />,
    );
    await user.click(screen.getByRole("button", { name: /Change name/ }));
    expect(
      screen.getByRole("textbox", { name: "Your name" }),
    ).toBeInTheDocument();
    rerender(
      <Composer
        body=""
        {...props}
        name={{ value: "Dana", onChange: noop, saved: true, postedRev: 1 }}
      />,
    );
    expect(screen.queryByRole("textbox", { name: "Your name" })).toBeNull();
    expect(
      screen.getByRole("button", { name: /Change name/ }),
    ).toBeInTheDocument();
  });

  it("puts focus back on the comment field when a post from the name field folds the row", async () => {
    const user = userEvent.setup();
    const props = { onBodyChange: noop, onSubmit: noop };
    const { rerender } = render(
      <Composer
        body="Hi"
        {...props}
        name={{ value: "Dana", onChange: noop, saved: true, postedRev: 0 }}
      />,
    );
    await user.click(screen.getByRole("button", { name: /Change name/ }));
    expect(screen.getByRole("textbox", { name: "Your name" })).toHaveFocus();
    rerender(
      <Composer
        body=""
        {...props}
        name={{ value: "Dana", onChange: noop, saved: true, postedRev: 1 }}
      />,
    );
    expect(field()).toHaveFocus();
  });

  it("does not take focus when it mounts after an earlier post", () => {
    render(
      <Composer
        body=""
        onBodyChange={noop}
        onSubmit={noop}
        name={{ value: "Dana", onChange: noop, saved: true, postedRev: 3 }}
      />,
    );
    expect(field()).not.toHaveFocus();
  });

  it("asks for the name when none is saved", () => {
    render(<Harness name={{ value: "", onChange: noop }} />);
    expect(
      screen.getByRole("textbox", { name: "Your name" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Change name/ })).toBeNull();
  });

  it("does not report a composition that ends with text", () => {
    const onBodyChange = vi.fn();
    render(<Harness onBodyChange={onBodyChange} />);
    fireEvent.input(field(), { target: { value: "に" }, isComposing: true });
    onBodyChange.mockClear();
    fireEvent.compositionEnd(field());
    expect(onBodyChange).not.toHaveBeenCalled();
  });

  it("shows the busy reason while a post is in flight", () => {
    render(<Harness start="Hi" state="posting" />);
    expect(
      screen.getByText("Wait for the current action to finish."),
    ).toBeVisible();
  });

  it("calls onEscape from the name, the comment, the chip and Post, but not during an IME composition", async () => {
    const onEscape = vi.fn();
    render(
      <Harness
        start="x"
        onEscape={onEscape}
        name={{ value: "Host", onChange: noop }}
        anchor={{ kind: "pinned", start: 4 }}
        onAnchor={noop}
      />,
    );
    const controls = [
      screen.getByRole("textbox", { name: "Your name" }),
      field(),
      screen.getByRole("button", { name: /^Pinned/ }),
      submit(),
    ];
    for (const control of controls)
      fireEvent.keyDown(control, { key: "Escape" });
    expect(onEscape).toHaveBeenCalledTimes(4);
    fireEvent.keyDown(field(), { key: "Escape", isComposing: true });
    fireEvent.keyDown(field(), { key: "Escape", keyCode: 229 });
    expect(onEscape).toHaveBeenCalledTimes(4);
  });

  it("keeps Post off until the body has text, and says why", async () => {
    render(<Harness />);
    expect(submit()).toBeGated();
    expectTip(submit(), "Write a comment to post.");
    await userEvent.type(field(), "  ");
    expect(submit()).toBeGated();
    await userEvent.type(field(), "Cut this");
    expect(submit()).toBeEnabled();
  });

  describe("keys on a fine pointer", () => {
    it.each([
      { label: "Comment", chord: "Enter", ctrlKey: false, metaKey: false },
      { label: "Comment", chord: "Ctrl+Enter", ctrlKey: true, metaKey: false },
      { label: "Comment", chord: "Cmd+Enter", ctrlKey: false, metaKey: true },
      {
        label: "Your name",
        chord: "Ctrl+Enter",
        ctrlKey: true,
        metaKey: false,
      },
      { label: "Your name", chord: "Cmd+Enter", ctrlKey: false, metaKey: true },
    ])(
      "submits once per press and consumes repeated $chord in $label",
      ({ label, ctrlKey, metaKey }) => {
        const onSubmit = vi.fn();
        const onBubble = vi.fn();
        render(
          <div role="presentation" onKeyDown={onBubble}>
            <Harness
              start="Hi"
              onSubmit={onSubmit}
              name={
                label === "Your name"
                  ? { value: "Rosa", onChange: noop }
                  : undefined
              }
            />
          </div>,
        );
        const input = screen.getByRole("textbox", { name: label });
        fireEvent.keyDown(input, {
          key: "Enter",
          ctrlKey,
          metaKey,
          repeat: false,
        });
        expect(onSubmit).toHaveBeenCalledOnce();

        const repeat = new KeyboardEvent("keydown", {
          key: "Enter",
          ctrlKey,
          metaKey,
          repeat: true,
          bubbles: true,
          cancelable: true,
        });
        fireEvent(input, repeat);
        expect(repeat.defaultPrevented).toBe(true);
        expect(onBubble).not.toHaveBeenCalled();
        expect(onSubmit).toHaveBeenCalledOnce();

        fireEvent.keyUp(input, { key: "Enter", ctrlKey, metaKey });
        fireEvent.keyDown(input, {
          key: "Enter",
          ctrlKey,
          metaKey,
          repeat: false,
        });
        expect(onSubmit).toHaveBeenCalledTimes(2);
      },
    );

    it("does not submit when held Enter moves from the name to the comment", () => {
      const onSubmit = vi.fn();
      const onBubble = vi.fn();
      render(
        <div role="presentation" onKeyDown={onBubble}>
          <Harness
            start="Hi"
            onSubmit={onSubmit}
            name={{ value: "Rosa", onChange: noop }}
          />
        </div>,
      );
      const name = screen.getByRole("textbox", { name: "Your name" });
      name.focus();
      fireEvent.keyDown(name, { key: "Enter", repeat: false });
      expect(field()).toHaveFocus();
      expect(onSubmit).not.toHaveBeenCalled();

      const repeat = new KeyboardEvent("keydown", {
        key: "Enter",
        repeat: true,
        bubbles: true,
        cancelable: true,
      });
      fireEvent(document.activeElement as HTMLElement, repeat);
      expect(repeat.defaultPrevented).toBe(true);
      expect(onBubble).not.toHaveBeenCalled();
      expect(onSubmit).not.toHaveBeenCalled();

      fireEvent.keyUp(field(), { key: "Enter" });
      fireEvent.keyDown(field(), { key: "Enter", repeat: false });
      expect(onSubmit).toHaveBeenCalledOnce();
    });

    it("posts on Enter and adds no line", async () => {
      const onSubmit = vi.fn();
      const user = userEvent.setup();
      render(<Harness start="Hi" onSubmit={onSubmit} />);
      await user.click(field());
      await user.keyboard("{Enter}");
      expect(onSubmit).toHaveBeenCalledOnce();
      expect(field()).toHaveValue("Hi");
    });

    it("adds a line on Shift+Enter and does not post", async () => {
      const onSubmit = vi.fn();
      const user = userEvent.setup();
      render(<Harness start="Hi" onSubmit={onSubmit} />);
      await user.click(field());
      await user.keyboard("{Shift>}{Enter}{/Shift}");
      expect(onSubmit).not.toHaveBeenCalled();
      expect(field()).toHaveValue("Hi\n");
    });

    it("posts on Ctrl+Enter and on Cmd+Enter", async () => {
      const onSubmit = vi.fn();
      const user = userEvent.setup();
      render(<Harness start="Hi" onSubmit={onSubmit} />);
      await user.click(field());
      await user.keyboard("{Control>}{Enter}{/Control}");
      await user.keyboard("{Meta>}{Enter}{/Meta}");
      expect(onSubmit).toHaveBeenCalledTimes(2);
    });

    it("does nothing on Enter while the body is empty, and inserts no line", async () => {
      const onSubmit = vi.fn();
      const user = userEvent.setup();
      render(<Harness onSubmit={onSubmit} />);
      await user.click(field());
      await user.keyboard("{Enter}");
      expect(onSubmit).not.toHaveBeenCalled();
      expect(field()).toHaveValue("");
    });

    it("does not post when Enter confirms an IME composition", () => {
      const onSubmit = vi.fn();
      render(<Harness start="にほん" onSubmit={onSubmit} />);
      const event = new KeyboardEvent("keydown", {
        key: "Enter",
        bubbles: true,
        cancelable: true,
        isComposing: true,
      });
      field().dispatchEvent(event);
      expect(onSubmit).not.toHaveBeenCalled();
      expect(event.defaultPrevented).toBe(false);
    });

    it("does not post when Safari confirms an IME composition after compositionend", () => {
      const onSubmit = vi.fn();
      render(<Harness start="にほん" onSubmit={onSubmit} />);
      const event = new KeyboardEvent("keydown", {
        key: "Enter",
        keyCode: 229,
        bubbles: true,
        cancelable: true,
      });
      field().dispatchEvent(event);
      expect(onSubmit).not.toHaveBeenCalled();
      expect(event.defaultPrevented).toBe(false);
    });

    it("advertises Enter and the send hint", () => {
      render(<Harness />);
      expect(field()).toHaveAttribute("aria-keyshortcuts", "Enter");
      expect(field()).toHaveAttribute("enterkeyhint", "send");
    });
  });

  describe("keys on a coarse pointer", () => {
    it("makes Return a new line and posts from the arrow", async () => {
      stubMatchMedia(true);
      const onSubmit = vi.fn();
      const user = userEvent.setup();
      render(<Harness start="Hi" onSubmit={onSubmit} />);
      await user.click(field());
      await user.keyboard("{Enter}");
      expect(onSubmit).not.toHaveBeenCalled();
      expect(field()).toHaveValue("Hi\n");
      await user.click(submit());
      expect(onSubmit).toHaveBeenCalledOnce();
    });

    it("still posts on Ctrl+Enter from a hardware keyboard", async () => {
      stubMatchMedia(true);
      const onSubmit = vi.fn();
      const user = userEvent.setup();
      render(<Harness start="Hi" onSubmit={onSubmit} />);
      await user.click(field());
      await user.keyboard("{Control>}{Enter}{/Control}");
      expect(onSubmit).toHaveBeenCalledOnce();
    });

    it("ignores a held Ctrl+Enter and an IME Enter", () => {
      stubMatchMedia(true);
      const onSubmit = vi.fn();
      render(<Harness start="Hi" onSubmit={onSubmit} />);
      fireEvent.keyDown(field(), { key: "Enter", ctrlKey: true, repeat: true });
      fireEvent.keyDown(field(), {
        key: "Enter",
        ctrlKey: true,
        isComposing: true,
      });
      fireEvent.keyDown(field(), { key: "Enter", ctrlKey: true, keyCode: 229 });
      expect(onSubmit).not.toHaveBeenCalled();
      fireEvent.keyDown(field(), { key: "Enter", ctrlKey: true });
      expect(onSubmit).toHaveBeenCalledOnce();
    });

    it("hints Return as a new line and omits the Enter shortcut", () => {
      stubMatchMedia(true);
      render(<Harness />);
      expect(field()).toHaveAttribute("enterkeyhint", "enter");
      expect(field()).not.toHaveAttribute("aria-keyshortcuts");
    });
  });

  describe("anchor chip", () => {
    it("moves focus to the chip when the clear control turns the anchor into the whole episode", async () => {
      function Anchored() {
        const [kind, setKind] = useState<"pinned" | "episode">("pinned");
        return (
          <Composer
            body=""
            onBodyChange={noop}
            onSubmit={noop}
            anchor={kind === "pinned" ? { kind, start: 18 } : { kind }}
            onAnchor={(intent) => intent === "episode" && setKind("episode")}
          />
        );
      }
      render(<Anchored />);
      await userEvent.click(
        screen.getByRole("button", { name: "Make it a whole-episode note" }),
      );
      expect(
        screen.queryByRole("button", { name: "Make it a whole-episode note" }),
      ).toBeNull();
      expect(
        screen.getByRole("button", {
          name: "Whole-episode note. Pin to the playhead",
        }),
      ).toHaveFocus();
    });

    it("hands focus to the field when posting replaces a focused chip with text", () => {
      const anchor = { kind: "pinned", start: 18 } as const;
      const { rerender } = render(
        <Composer
          body="hi"
          onBodyChange={noop}
          onSubmit={noop}
          anchor={anchor}
          onAnchor={noop}
        />,
      );
      screen
        .getByRole("button", { name: /^Pinned .*Move to the playhead$/ })
        .focus();
      rerender(
        <Composer
          body="hi"
          onBodyChange={noop}
          onSubmit={noop}
          anchor={anchor}
          onAnchor={noop}
          state="posting"
        />,
      );
      expect(field()).toHaveFocus();
    });

    it("shows a following chip as timecode and asks to pin on every keystroke", async () => {
      const onAnchor = vi.fn();
      render(
        <Harness
          anchor={{ kind: "follow", seconds: 1116.4 }}
          onAnchor={onAnchor}
        />,
      );
      expect(
        screen.getByRole("button", {
          name: "Comment at 18:36, follows the playhead. Pin it here",
        }),
      ).toBeVisible();
      await userEvent.type(field(), "ab");
      expect(onAnchor.mock.calls).toEqual([["pin"], ["pin"]]);
    });

    it("does not ask to pin an anchor that is already pinned or whole-episode", async () => {
      const onAnchor = vi.fn();
      const { rerender } = render(
        <Composer
          body=""
          onBodyChange={noop}
          onSubmit={noop}
          anchor={{ kind: "pinned", start: 18 }}
          onAnchor={onAnchor}
        />,
      );
      await userEvent.type(field(), "a");
      rerender(
        <Composer
          body=""
          onBodyChange={noop}
          onSubmit={noop}
          anchor={{ kind: "episode" }}
          onAnchor={onAnchor}
        />,
      );
      await userEvent.type(field(), "a");
      expect(onAnchor).not.toHaveBeenCalled();
    });

    it("re-anchors from a pinned chip, naming a range", async () => {
      const onAnchor = vi.fn();
      render(
        <Harness
          anchor={{ kind: "pinned", start: 1116, end: 1121 }}
          onAnchor={onAnchor}
        />,
      );
      await userEvent.click(
        screen.getByRole("button", {
          name: "Pinned 18:36 to 18:41. Move to the playhead",
        }),
      );
      expect(onAnchor).toHaveBeenLastCalledWith("here");
    });

    it("clears to a whole-episode note, and the episode chip pins again", async () => {
      const onAnchor = vi.fn();
      const { rerender } = render(
        <Composer
          body=""
          onBodyChange={noop}
          onSubmit={noop}
          anchor={{ kind: "pinned", start: 1116 }}
          onAnchor={onAnchor}
        />,
      );
      await userEvent.click(
        screen.getByRole("button", { name: "Make it a whole-episode note" }),
      );
      expect(onAnchor).toHaveBeenLastCalledWith("episode");
      rerender(
        <Composer
          body=""
          onBodyChange={noop}
          onSubmit={noop}
          anchor={{ kind: "episode" }}
          onAnchor={onAnchor}
        />,
      );
      expect(screen.getByText("Whole episode")).toBeVisible();
      expect(
        screen.queryByRole("button", { name: "Make it a whole-episode note" }),
      ).toBeNull();
      await userEvent.click(
        screen.getByRole("button", {
          name: "Whole-episode note. Pin to the playhead",
        }),
      );
      expect(onAnchor).toHaveBeenLastCalledWith("here");
    });

    it("is static text with no clear control when there is no onAnchor", () => {
      render(<Harness anchor={{ kind: "pinned", start: 1116 }} />);
      expect(screen.getByText("18:36")).toBeVisible();
      expect(screen.getByText("Pinned")).toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: /Pinned|whole/i }),
      ).toBeNull();
    });

    it("is static text while posting", () => {
      render(
        <Harness
          start="x"
          state="posting"
          anchor={{ kind: "pinned", start: 1116 }}
          onAnchor={noop}
        />,
      );
      expect(
        screen.queryByRole("button", { name: /Move to the playhead/ }),
      ).toBeNull();
      expect(
        screen.queryByRole("button", { name: "Make it a whole-episode note" }),
      ).toBeNull();
      expect(screen.getByText("18:36")).toBeVisible();
    });

    it("has no chip when there is no anchor", () => {
      render(<Harness />);
      expect(screen.queryByText(/^\d+:\d\d$/)).toBeNull();
      expect(screen.queryByText("Whole episode")).toBeNull();
    });
  });

  it("keeps focus in the field after the arrow posts and the caller clears the body", async () => {
    function Clearing() {
      const [body, setBody] = useState("hello");
      return (
        <Composer
          body={body}
          onBodyChange={setBody}
          onSubmit={() => setBody("")}
        />
      );
    }
    render(<Clearing />);
    await userEvent.click(submit());
    expect(field()).toHaveValue("");
    expect(field()).toHaveFocus();
  });

  describe("guest name", () => {
    it("posts with a blank name", async () => {
      const onSubmit = vi.fn();
      const user = userEvent.setup();
      render(
        <Harness
          start="Nice"
          onSubmit={onSubmit}
          name={{ value: "", onChange: noop }}
        />,
      );
      expect(submit()).toBeEnabled();
      await user.click(submit());
      expect(onSubmit).toHaveBeenCalledOnce();
    });

    it("takes a name, with the spec placeholder", async () => {
      const onChange = vi.fn();
      render(<Harness start="Nice" name={{ value: "", onChange }} />);
      const input = screen.getByRole("textbox", { name: "Your name" });
      expect(input).toHaveAttribute(
        "placeholder",
        "Name, so the host knows who said it",
      );
      expect(input).toHaveAttribute("autocomplete", "name");
      await userEvent.type(input, "R");
      expect(onChange).toHaveBeenCalledWith("R");
    });

    it("moves to the comment on Enter without posting, and posts on Ctrl+Enter", async () => {
      const onSubmit = vi.fn();
      const user = userEvent.setup();
      render(
        <Harness
          start="Nice"
          onSubmit={onSubmit}
          name={{ value: "Rosa", onChange: noop }}
        />,
      );
      await user.click(screen.getByRole("textbox", { name: "Your name" }));
      await user.keyboard("{Enter}");
      expect(field()).toHaveFocus();
      expect(onSubmit).not.toHaveBeenCalled();
      await user.click(screen.getByRole("textbox", { name: "Your name" }));
      await user.keyboard("{Control>}{Enter}{/Control}");
      expect(onSubmit).toHaveBeenCalledOnce();
    });
  });

  it("keeps focus in the name field when Safari confirms an IME composition", () => {
    render(<Harness start="Nice" name={{ value: "ろーざ", onChange: noop }} />);
    const input = screen.getByRole("textbox", { name: "Your name" });
    input.focus();
    const event = new KeyboardEvent("keydown", {
      key: "Enter",
      keyCode: 229,
      bubbles: true,
      cancelable: true,
    });
    input.dispatchEvent(event);
    expect(input).toHaveFocus();
    expect(event.defaultPrevented).toBe(false);
  });

  it("keeps a pasted comment postable and posts it", async () => {
    const onSubmit = vi.fn();
    const user = userEvent.setup();
    render(<Harness onSubmit={onSubmit} />);
    expect(submit()).toBeGated();
    await user.click(field());
    await user.paste("Pasted\nthought");
    expect(field()).toHaveValue("Pasted\nthought");
    expect(submit()).toBeEnabled();
    await user.click(submit());
    expect(onSubmit).toHaveBeenCalledOnce();
  });

  it("keeps the pinned chip when the body is backspaced to empty, and blocks Post", async () => {
    const user = userEvent.setup();
    render(
      <Harness
        start="a"
        anchor={{ kind: "pinned", start: 4 }}
        onAnchor={noop}
      />,
    );
    await user.click(field());
    await user.keyboard("{Backspace}");
    expect(field()).toHaveValue("");
    expect(screen.getByRole("button", { name: /^Pinned/ })).toBeInTheDocument();
    expect(submit()).toBeGated();
  });

  it("ignores Ctrl+Enter while a post is in flight", () => {
    const onSubmit = vi.fn();
    render(<Harness start="Sent" state="posting" onSubmit={onSubmit} />);
    const chord = fireEvent.keyDown(field(), { key: "Enter", ctrlKey: true });
    fireEvent.keyDown(field(), { key: "Enter", metaKey: true });
    fireEvent.keyDown(field(), { key: "Enter" });
    expect(onSubmit).not.toHaveBeenCalled();
    expect(chord).toBe(false);
  });

  it("queues offline: a named arrow and a glyph, still postable", () => {
    render(<Harness start="Later" state="offline" />);
    const button = submit("Queue comment");
    expect(button).toBeEnabled();
    expect(button.querySelector("svg")).not.toBeNull();
  });

  it("locks the field while posting", () => {
    render(<Harness start="Sent" state="posting" />);
    expect(submit("Posting…")).toBeGated();
    expect(submit("Posting…")).toHaveAttribute("aria-busy", "true");
    expect(field()).toHaveAttribute("readonly");
  });

  it("puts the arrow inside the field and never fills it with the accent", () => {
    render(<Harness start="x" />);
    expect(submit().closest(".sys-composer-field")).not.toBeNull();
    expect(submit()).not.toHaveClass("primary");
  });

  it("takes a custom field name, labels and placeholder", () => {
    render(
      <Harness
        label="Reply to Rosa"
        submitLabel="Reply"
        placeholder="Reply…"
        start="a"
      />,
    );
    expect(
      screen.getByRole("textbox", { name: "Reply to Rosa" }),
    ).toHaveAttribute("placeholder", "Reply…");
    expect(submit("Reply")).toBeEnabled();
  });

  it("hands the field to inputRef so the caller can focus it", () => {
    const ref = createRef<HTMLTextAreaElement>();
    render(<Harness inputRef={ref} />);
    expect(ref.current).toBe(field());
    ref.current?.focus();
    expect(field()).toHaveFocus();
  });

  it("explains each block in one order", () => {
    expect(composerBlock({ body: "x", state: "posting" })).toBe(
      "Wait for the current action to finish.",
    );
    expect(composerBlock({ body: " ", state: "posting" })).toBe(
      "Wait for the current action to finish.",
    );
    expect(composerBlock({ body: " " })).toBe("Write a comment to post.");
    expect(composerBlock({ body: "x" })).toBeUndefined();
    expect(composerBlock({ body: "x", state: "offline" })).toBeUndefined();
  });

  it("renders no live region: the shell announces", () => {
    const { container } = render(
      <>
        <Harness
          start="x"
          state="offline"
          anchor={{ kind: "follow", seconds: 3 }}
          onAnchor={noop}
        />
        <Harness start="x" state="posting" />
      </>,
    );
    expect(
      container.querySelector('[aria-live], [role="status"], [role="alert"]'),
    ).toBeNull();
  });

  it("has no axe violations in any state", async () => {
    const { container } = render(
      <>
        <Harness anchor={{ kind: "pinned", start: 3 }} onAnchor={noop} />
        <Harness anchor={{ kind: "episode" }} onAnchor={noop} />
        <Harness compact state="offline" name={{ value: "", onChange: noop }} />
        <Harness start="x" state="posting" />
      </>,
    );
    await expectNoA11yViolations(container);
  });
});

setProjectAnnotations(preview);

const { Anchored, HeldEnterAfterName } = composeStories({
  ...stories,
  HeldEnterAfterName: { ...stories.HeldEnterAfterName, play: undefined },
});

async function runStory(story: object) {
  const Story = story as ComponentType & {
    args: object;
    play?: (context: object) => unknown;
  };
  for (const arg of Object.values(Story.args))
    (arg as { mockClear?: () => void } | undefined)?.mockClear?.();
  const { container } = render(<Story />);
  await Story.play?.({ canvasElement: container, args: Story.args });
  return container;
}

describe("Composer stories", () => {
  it("pins on the first keystroke and re-anchors from the chip", async () => {
    const canvasElement = await runStory(Anchored);
    const canvas = within(canvasElement);
    await userEvent.type(
      canvas.getByRole("textbox", { name: "Comment" }),
      "Hm",
    );
    expect(Anchored.args.onAnchor).toHaveBeenCalledWith("pin");
    await userEvent.click(canvas.getByRole("button", { name: /^Pinned at/ }));
    expect(Anchored.args.onAnchor).toHaveBeenLastCalledWith("here");
  });

  it("does not post on a held Enter that moved from the name", async () => {
    const canvasElement = await runStory(HeldEnterAfterName);
    const canvas = within(canvasElement);
    const body = canvas.getByRole("textbox", { name: "Comment" });
    await userEvent.click(canvas.getByRole("textbox", { name: "Your name" }));
    await userEvent.keyboard("{Enter}");
    expect(body).toHaveFocus();
    expect(HeldEnterAfterName.args.onSubmit).not.toHaveBeenCalled();
    body.dispatchEvent(
      new KeyboardEvent("keydown", {
        key: "Enter",
        code: "Enter",
        bubbles: true,
        cancelable: true,
        repeat: true,
      }),
    );
    expect(body).toHaveFocus();
    expect(HeldEnterAfterName.args.onSubmit).not.toHaveBeenCalled();
    await userEvent.keyboard("{Control>}{Enter}{/Control}");
    expect(HeldEnterAfterName.args.onSubmit).toHaveBeenCalledTimes(1);
    expect(body).toHaveValue("");
  });
});
