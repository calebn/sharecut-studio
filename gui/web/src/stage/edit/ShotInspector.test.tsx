import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as stories from "./ShotInspector.stories";

setProjectAnnotations(preview);

const mounted: HTMLElement[] = [];
afterEach(() => {
  for (const el of mounted.splice(0)) el.remove();
});

async function show(story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  mounted.push(canvasElement);
  await story.run({ canvasElement });
  return { canvasElement, canvas: within(canvasElement) };
}

const S = composeStories(stories);

describe("Shot inspector", () => {
  it("says why the angle was chosen and offers Pin and Mark reviewed", async () => {
    const { canvas } = await show(S.Shot);
    expect(canvas.getByText("Why this angle")).toBeVisible();
    expect(canvas.getByRole("button", { name: "Pin shot" })).toBeVisible();
    expect(canvas.getByRole("button", { name: "Mark reviewed" })).toBeVisible();
  });

  it("offers Unpin on a pinned shot", async () => {
    const { canvas } = await show(S.ShotPinned);
    expect(canvas.getByText("Pinned by you")).toBeVisible();
    expect(canvas.getByRole("button", { name: "Unpin shot" })).toBeVisible();
  });

  it("quotes the comment holding a shot, cut short", async () => {
    const { canvas } = await show(S.ShotHeldByComment);
    expect(
      canvas.getByRole("button", {
        name: 'Held by a comment: "Stay on Tomas here, the laugh is the mom…"',
      }),
    ).toBeVisible();
  });

  it("says Saving… on Pin while the shot is being saved", async () => {
    const { canvas } = await show(S.ShotSaving);
    expect(canvas.getByRole("button", { name: "Pin shot" })).toHaveAttribute(
      "data-tip",
      "Saving…",
    );
  });

  it("shows the reason in the phone sheet", async () => {
    const { canvas } = await show(S.ShotPhone);
    expect(canvas.getByText("Why this angle")).toBeVisible();
  });
});
