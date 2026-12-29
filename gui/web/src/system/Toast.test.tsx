import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import * as toastStories from "./Toast.stories";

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

const { Result, UndoReplaces, Merged, Failure } = composeStories(toastStories);

describe("Toast stories", () => {
  it("shows the result with Undo", async () => {
    const { canvas } = await show(Result);
    expect(canvas.getByText("Cut 3 words")).toBeVisible();
    expect(canvas.getByRole("button", { name: "Undo" })).toBeVisible();
  });

  it("replaces the toast with the Undo result", async () => {
    const { canvas } = await show(UndoReplaces);
    expect(UndoReplaces.args.onUndo).toHaveBeenCalledOnce();
    expect(canvas.getByText("Undid: Cut 3 words")).toBeVisible();
    expect(canvas.queryByRole("button", { name: "Undo" })).toBeNull();
  });

  it("names the action Undo all for a merged toast", async () => {
    const { canvas } = await show(Merged);
    expect(canvas.getByText("3 cuts")).toBeVisible();
    expect(canvas.getByRole("button", { name: "Undo all" })).toBeVisible();
  });

  it("shows a failure", async () => {
    const { canvas } = await show(Failure);
    expect(
      canvas.getByText("Could not copy the link. Try again."),
    ).toBeVisible();
  });
});
