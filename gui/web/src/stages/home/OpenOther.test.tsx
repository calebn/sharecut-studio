import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as storyModule from "./OpenOther.stories";

setProjectAnnotations(preview);
const composed = composeStories(storyModule);

async function runStory(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return canvasElement;
}

describe("OpenOther picker", () => {
  it("asks for a folder once", async () => {
    const { Picker } = composed;
    const canvas = within(await runStory(Picker));
    await userEvent.click(canvas.getByRole("button", { name: "Open other…" }));
    expect(Picker.args.onChooseFolder).toHaveBeenCalledOnce();
  });
});
