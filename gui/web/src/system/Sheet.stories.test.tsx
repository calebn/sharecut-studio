import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import * as stories from "./Sheet.stories";

setProjectAnnotations(preview);

afterEach(() => {
  for (const canvas of document.querySelectorAll("[data-story-canvas]"))
    canvas.remove();
});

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

const sheetStories = composeStories({
  ...stories,
  CenteredPushedStep: { ...stories.CenteredPushedStep, play: undefined },
  PhonePushedStep: { ...stories.PhonePushedStep, play: undefined },
  PushedStep: { ...stories.PushedStep, play: undefined },
});
const nextFrames = () =>
  new Promise<void>((done) =>
    requestAnimationFrame(() => requestAnimationFrame(() => done())),
  );

describe("Sheet pushed step and phone footer", () => {
  it("moves focus to the step's heading and back to the parent's", async () => {
    await show(sheetStories.PushedStep);
    await userEvent.click(
      screen.getByRole("button", { name: "Noise reduction" }),
    );
    const step = screen.getByRole("heading", { name: "Noise reduction" });
    expect(step).toBeVisible();
    expect(step).toHaveFocus();
    await userEvent.click(screen.getByRole("button", { name: "Back" }));
    const parent = screen.getByRole("heading", { name: "Clip" });
    expect(parent).toBeVisible();
    expect(parent).toHaveFocus();
    expect(
      screen.getByRole("button", { name: "Noise reduction" }),
    ).toBeVisible();
  });

  it.each(["CenteredPushedStep", "PhonePushedStep"] as const)(
    "%s keeps focus on Back after the push and on the first control after Back",
    async (name) => {
      await show(sheetStories[name]);
      await userEvent.click(screen.getByRole("button", { name: "Open sheet" }));
      const opened = await screen.findByRole("dialog", { name: "Clip" });
      await userEvent.click(
        within(opened).getByRole("button", { name: "Noise reduction" }),
      );
      const inside = within(
        screen.getByRole("dialog", { name: "Noise reduction" }),
      );
      const back = () => inside.getByRole("button", { name: "Back" });
      const lower = () => inside.getByRole("button", { name: "Lower gain" });
      await waitFor(() => expect(back()).toHaveFocus());
      await act(nextFrames);
      expect(back()).toHaveFocus();
      await userEvent.click(back());
      await waitFor(() => expect(lower()).toHaveFocus());
      await act(nextFrames);
      expect(lower()).toHaveFocus();
    },
  );

  it.each(["PhonePeek", "PhoneHalf", "PhoneFull"] as const)(
    "%s puts the primary in the sheet footer",
    async (name) => {
      await show(sheetStories[name]);
      const done = within(
        screen.getByRole("dialog", { name: "Mix" }),
      ).getByRole("button", { name: "Done" });
      expect(
        done.closest(".sys-sheet-bottom .sys-sheet-footer"),
      ).not.toBeNull();
    },
  );

  it("expands an uncontrolled phone sheet to full height", async () => {
    await show(sheetStories.PhoneUncontrolled);
    await waitFor(() =>
      expect(screen.getByRole("dialog", { name: "Mix" })).toHaveClass(
        "bottom-sheet--full",
      ),
    );
  });
});
