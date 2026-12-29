import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as stories from "./Clips.stories";

setProjectAnnotations(preview);

async function show(story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  canvasElement.dataset.storyCanvas = "";
  await story.run({ canvasElement });
  return canvasElement;
}

afterEach(() => {
  for (const canvas of document.querySelectorAll("[data-story-canvas]"))
    canvas.remove();
});

const S = composeStories({
  ...stories,
  Suggested: { ...stories.Suggested, play: undefined },
  Trimming: { ...stories.Trimming, play: undefined },
  TrimmingNoWords: { ...stories.TrimmingNoWords, play: undefined },
  TrimmingWithWords: { ...stories.TrimmingWithWords, play: undefined },
});
const used = () => screen.queryAllByText("Used");
const useButtons = () =>
  screen.queryAllByRole("button", { name: /^Use clip / });
const unuseButtons = () =>
  screen.queryAllByRole("button", { name: /^Don't use / });
const out = () =>
  screen.getByRole("spinbutton", { name: "Out of Nobody asked the river" });

describe("Clips row with live clips", () => {
  it("marks a suggestion used and removes one", async () => {
    await show(S.Suggested);
    expect(screen.getAllByRole("img", { name: /clip$/ })).toHaveLength(3);
    await userEvent.click(useButtons()[0] as HTMLElement);
    expect(used()).toHaveLength(2);
    await userEvent.click(
      screen.getByRole("button", { name: "More for The boat was still there" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Remove" }),
    );
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
  });

  it("updates the length when Out is typed", async () => {
    await show(S.Trimming);
    expect(out()).toHaveAttribute("aria-valuetext", "653.00 s");
    await userEvent.click(out());
    await userEvent.keyboard("{Control>}a{/Control}650{Enter}");
    expect(out()).toHaveAttribute("aria-valuetext", "650.00 s");
    expect(screen.getByText("38.0 s")).toBeInTheDocument();
  });

  it("steps a handle 100 ms with Shift and keeps the field in step", async () => {
    await show(S.TrimmingWithWords);
    const handle = screen.getByRole("slider", {
      name: "In handle of Nobody asked the river",
    });
    handle.focus();
    await userEvent.keyboard("{Shift>}{ArrowRight}{/Shift}");
    expect(handle).toHaveAttribute("aria-valuenow", "612.1");
    expect(
      screen.getByRole("spinbutton", { name: "In of Nobody asked the river" }),
    ).toHaveAttribute("aria-valuetext", "612.10 s");
  });

  it("steps a handle 10 ms with an arrow", async () => {
    await show(S.TrimmingNoWords);
    const handle = screen.getByRole("slider", {
      name: "Out handle of Nobody asked the river",
    });
    handle.focus();
    await userEvent.keyboard("{ArrowLeft}");
    expect(handle).toHaveAttribute("aria-valuenow", "652.99");
  });

  it("offers only Don't use on used clips", async () => {
    await show(S.Used);
    expect(used()).toHaveLength(3);
    expect(useButtons()).toHaveLength(0);
    expect(unuseButtons()).toHaveLength(3);
  });

  it("puts a clip back to unused", async () => {
    await show(S.UnuseClip);
    expect(used()).toHaveLength(2);
    expect(useButtons()).toHaveLength(1);
  });

  it("opens a clip in Edit", async () => {
    await show(S.OpenInEdit);
    await userEvent.click(
      screen.getByRole("button", { name: "More for Cold open" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Open in Edit" }),
    );
    expect(S.OpenInEdit.args.onOpenInEdit).toHaveBeenCalledWith("k3");
  });

  it("asks to find clips from the empty row", async () => {
    await show(S.Empty);
    await userEvent.click(
      screen.getByRole("button", { name: "Find clips in this episode" }),
    );
    expect(S.Empty.args.onFind).toHaveBeenCalledOnce();
  });
});
