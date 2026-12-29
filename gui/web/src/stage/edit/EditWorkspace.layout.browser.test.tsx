import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { cleanup, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import preview from "../../../.storybook/preview";
import { useDawStore } from "../../state/dawStore";
import * as workspaceStories from "./EditWorkspace.stories";

setProjectAnnotations(preview);
const S = composeStories(workspaceStories);

let canvasElement: HTMLElement;
afterEach(() => {
  cleanup();
  canvasElement.remove();
});

async function showPhone(story: typeof S.PhoneTimeline) {
  await page.viewport(360, 800);
  canvasElement = document.body.appendChild(document.createElement("div"));
  await story.run({ canvasElement });
  await expect
    .poll(() => canvasElement.querySelector(".edit-workspace--phone"))
    .not.toBeNull();
  return within(canvasElement);
}

describe("the Edit workspace on a phone", () => {
  it("opens the track Inspector as a half-height sheet with the Edit actions", async () => {
    const canvas = await showPhone(S.InspectorPhone);
    const sheet = await canvas.findByRole("dialog");
    expect(
      within(sheet).getByRole("slider", { name: "Sheet height" }),
    ).toHaveAttribute("aria-valuetext", "Half height");
    expect(
      within(sheet).getByRole("toolbar", { name: "Edit actions" }),
    ).toBeVisible();
    expect(within(sheet).queryByRole("button", { name: "Inspect" })).toBeNull();
  });

  it("shows the surface switch and a 16 px overview over the timeline", async () => {
    const canvas = await showPhone(S.PhoneTimeline);
    expect(canvas.getByRole("group", { name: "Edit surface" })).toBeVisible();
    expect(canvas.getByRole("group", { name: "Timeline view" })).toBeVisible();
    expect(canvas.getByRole("button", { name: "Timeline" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(
      canvas.getByRole("slider", { name: "Episode overview" }),
    ).toHaveClass("sys-overview--16");
  });

  it("switches from the Script surface back to the timeline", async () => {
    const canvas = await showPhone(S.PhoneScript);
    expect(canvas.getByRole("button", { name: "Script" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(
      canvas.getByRole("slider", { name: "Episode overview" }),
    ).toHaveClass("sys-overview--16");
    await userEvent.click(canvas.getByRole("button", { name: "Timeline" }));
    await expect.poll(() => useDawStore.getState().editSurface).toBe("lanes");
  });

  it("opens the Mix sheet from the phone bar", async () => {
    const canvas = await showPhone(S.PhoneMix);
    await userEvent.click(canvas.getByRole("button", { name: "Mix" }));
    await expect.poll(() => useDawStore.getState().openSheet).toBe("mix");
  });

  it("raises the two-finger Undo tip after a cut", async () => {
    await showPhone(S.PhoneUndoHint);
    await expect
      .element(page.getByText("Two-finger tap to undo"))
      .toBeVisible();
  });

  it("raises no drag tip while the Range sheet covers the corner", async () => {
    const canvas = await showPhone(S.PhoneRangeHint);
    expect(canvas.queryByText("Drag across a lane to select")).toBeNull();
  });
});
