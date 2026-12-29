import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, onTestFinished } from "vitest";
import preview from "../../../.storybook/preview";
import * as stories from "./ScriptPane.stories";

setProjectAnnotations(preview);

const {
  WithActionBar,
  CutsAndSuggestions,
  PhoneWithDock,
  ScriptFocus,
  SelectionHandles,
  SelectionByKeyboard,
  PhoneSelectionHandles,
  FixTextOpen,
  FixTextMultiWord,
  FixTextAcrossTurns,
  FixTextRefused,
  SpeakerChangeByKeyboard,
} = composeStories({
  ...stories,
  CutsAndSuggestions: { ...stories.CutsAndSuggestions, play: undefined },
  FixTextAcrossTurns: { ...stories.FixTextAcrossTurns, play: undefined },
  FixTextMultiWord: { ...stories.FixTextMultiWord, play: undefined },
  FixTextOpen: { ...stories.FixTextOpen, play: undefined },
  FixTextRefused: { ...stories.FixTextRefused, play: undefined },
  SelectionByKeyboard: { ...stories.SelectionByKeyboard, play: undefined },
  SpeakerChangeByKeyboard: {
    ...stories.SpeakerChangeByKeyboard,
    play: undefined,
  },
  WithActionBar: { ...stories.WithActionBar, play: undefined },
});

async function play(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  onTestFinished(() => canvasElement.remove());
  await Story.run({ canvasElement });
  return canvasElement;
}

describe("ScriptPane stories", () => {
  it("marks the selection, offers Cut and extends with Shift and Right", async () => {
    const canvasElement = await play(WithActionBar);
    const canvas = within(canvasElement);
    expect(
      [
        ...canvasElement.querySelectorAll(".sys-script-word[data-selected]"),
      ].map((b) => b.textContent),
    ).toEqual(["small", "room", "can"]);
    expect(await canvas.findByRole("button", { name: "Cut" })).toBeVisible();
    canvas.getByRole("button", { name: "can (selected)" }).focus();
    await userEvent.keyboard("{Shift>}{ArrowRight}{/Shift}");
    expect(canvas.getByRole("status")).toHaveTextContent(
      "4 words selected: small room can sound",
    );
  });

  it("moves the pressed cut to a clicked suggestion", async () => {
    const canvasElement = await play(CutsAndSuggestions);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("button", { name: "Cut, 1.1 s removed" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      canvas.getByRole("button", { name: "2 unsure words, go to the next" }),
    ).toBeVisible();
    await userEvent.click(
      canvas.getByRole("button", { name: /^Suggested cut: / }),
    );
    expect(
      canvas.getByRole("button", { name: "Cut, 1.1 s removed" }),
    ).toHaveAttribute("aria-pressed", "false");
  });

  it("puts Cut in the dock on a phone", async () => {
    const canvasElement = await play(PhoneWithDock);
    expect(
      within(canvasElement).getByRole("button", { name: "Cut" }),
    ).toBeVisible();
  });

  it("names each turn and announces the selection", async () => {
    const canvasElement = await play(ScriptFocus);
    const canvas = within(canvasElement);
    expect(
      canvas
        .getAllByRole("group", { name: /, \d+:\d+$/ })
        .map((g) => g.getAttribute("aria-label")),
    ).toEqual(["Maya, 12:04", "Anneke, 12:19", "Anneke, 12:41", "Maya, 12:47"]);
    expect(canvas.getByRole("status")).toHaveTextContent(
      "3 words selected: small room can",
    );
  });

  it("draws two handles hidden from assistive technology", async () => {
    const canvasElement = await play(SelectionHandles);
    await waitFor(() =>
      expect(canvasElement.querySelectorAll(".sys-handle")).toHaveLength(2),
    );
    for (const grip of canvasElement.querySelectorAll(".sys-handle")) {
      expect(grip).toBeVisible();
      expect(grip).toHaveAttribute("aria-hidden", "true");
    }
    expect(within(canvasElement).queryByRole("slider")).toBeNull();
  });

  it("grows, shrinks and clears the selection by keyboard", async () => {
    const canvasElement = await play(SelectionByKeyboard);
    const canvas = within(canvasElement);
    canvas.getByRole("button", { name: "can (selected)" }).focus();
    await userEvent.keyboard("{Shift>}{ArrowRight}{ArrowRight}{/Shift}");
    expect(canvas.getByRole("status")).toHaveTextContent(
      "5 words selected: small room can sound like",
    );
    canvas.getByRole("button", { name: "small (selected)" }).focus();
    await userEvent.keyboard("{Alt>}{Shift>}{ArrowRight}{/Shift}{/Alt}");
    expect(canvas.getByRole("status")).toHaveTextContent(
      "4 words selected: room can sound like",
    );
    canvas.getByRole("button", { name: "like (selected)" }).focus();
    await userEvent.keyboard("{Alt>}{Shift>}{ArrowLeft}{/Shift}{/Alt}");
    expect(canvas.getByRole("status")).toHaveTextContent(
      "5 words selected: small room can sound like",
    );
    await userEvent.keyboard("{Escape}");
    await waitFor(() =>
      expect(canvasElement.querySelectorAll(".sys-handle")).toHaveLength(0),
    );
    expect(canvas.getByRole("status")).toHaveTextContent("Selection cleared");
  });

  it("draws both handles on a phone", async () => {
    const canvasElement = await play(PhoneSelectionHandles);
    await waitFor(() =>
      expect(canvasElement.querySelectorAll(".sys-handle")).toHaveLength(2),
    );
  });

  it("restores the words on Escape and commits on Enter", async () => {
    const canvasElement = await play(FixTextOpen);
    const canvas = within(canvasElement);
    const field = canvas.getByRole("textbox", { name: "Fix text" });
    expect(field).toHaveFocus();
    expect(field).toHaveValue("small");
    await userEvent.keyboard("tiny{Escape}");
    expect(canvas.queryByRole("textbox")).toBeNull();
    expect(
      canvas.getByRole("button", { name: "small (selected)" }),
    ).toHaveFocus();
    await userEvent.click(
      await canvas.findByRole("button", { name: "Fix text" }),
    );
    await userEvent.keyboard("smaller{Enter}");
    expect(
      canvas.getByRole("button", { name: "smaller (selected)" }),
    ).toHaveFocus();
  });

  it("replaces several words and selects the replacement", async () => {
    const canvasElement = await play(FixTextMultiWord);
    const canvas = within(canvasElement);
    const field = canvas.getByRole("textbox", { name: "Fix text, 3 words" });
    expect(field).toHaveValue("small room can");
    await userEvent.keyboard("tiny studio{Enter}");
    expect(canvas.getByRole("status")).toHaveTextContent(
      "2 words selected: tiny studio",
    );
    expect(
      canvas.getByRole("button", { name: "tiny (selected)" }),
    ).toHaveFocus();
    expect(canvas.getByRole("button", { name: "sound" })).toBeVisible();
  });

  it("edits words across turns in one field", async () => {
    const canvasElement = await play(FixTextAcrossTurns);
    const canvas = within(canvasElement);
    const field = canvas.getByRole("textbox", { name: "Fix text, 5 words" });
    expect(canvas.getAllByRole("textbox")).toHaveLength(1);
    expect(field).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(canvas.queryByRole("textbox")).toBeNull();
    expect(
      canvas.getByRole("button", { name: "large (selected)" }),
    ).toHaveFocus();
  });

  it("keeps the draft when a commit is refused, then commits a new one", async () => {
    render(<FixTextRefused />);
    const canvas = within(document.body);
    const field = canvas.getByRole("textbox", { name: "Fix text" });
    await userEvent.clear(field);
    await userEvent.type(field, "stale{Enter}");
    expect(await canvas.findByRole("alert")).toHaveTextContent(
      "The transcript changed. Try again.",
    );
    expect(field).toHaveValue("stale");
    expect(field).toHaveFocus();
    await userEvent.keyboard(
      "{Backspace}{Backspace}{Backspace}{Backspace}{Backspace}fresh{Enter}",
    );
    expect(canvas.queryByRole("textbox")).toBeNull();
    expect(
      canvas.getByRole("button", { name: "fresh (selected)" }),
    ).toHaveFocus();
  });

  it("changes a turn speaker from the keyboard", async () => {
    const canvasElement = await play(SpeakerChangeByKeyboard);
    const canvas = within(canvasElement);
    canvas.getByRole("button", { name: "Thanks" }).focus();
    await userEvent.keyboard("{ArrowLeft}");
    expect(
      canvas.getByRole("button", { name: "Anneke de Vries, change speaker" }),
    ).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    const picker = within(document.body);
    await waitFor(async () =>
      expect(
        await picker.findByRole("radio", { name: /^Anneke/ }),
      ).toHaveFocus(),
    );
    await userEvent.keyboard("{ArrowDown}");
    expect(canvas.getByRole("group", { name: "Anneke, 12:19" })).toBeVisible();
    await userEvent.keyboard("{Enter}");
    expect(canvas.getByRole("group", { name: "Joss, 12:19" })).toBeVisible();
    await waitFor(() => expect(picker.queryByRole("dialog")).toBeNull());
    expect(
      canvas.getByRole("button", { name: "Joss, change speaker" }),
    ).toHaveFocus();
  });
});
