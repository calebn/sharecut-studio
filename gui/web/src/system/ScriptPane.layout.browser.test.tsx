import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import * as stories from "./ScriptPane.stories";

setProjectAnnotations(preview);
const { DragThroughACut } = composeStories(stories);

let host: HTMLElement | undefined;

afterEach(() => {
  host?.remove();
  host = undefined;
});

async function show(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  host = document.body.appendChild(document.createElement("div"));
  await Story.run({ canvasElement: host });
  return host;
}

describe("ScriptPane drag through a cut", () => {
  it("selects the words around the cut and says so", async () => {
    const canvas = within(await show(DragThroughACut));
    expect(DragThroughACut.args.onSelect).toHaveBeenLastCalledWith({
      kind: "words",
      anchor: 12,
      head: 15,
    });
    expect(canvas.getByRole("status").textContent).toContain(
      "small cut room can sound",
    );
  });
});
