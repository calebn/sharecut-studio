import { composeStories } from "@storybook/react-vite";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import * as stories from "./RecordDock.stories";

const { RecordHost } = composeStories(stories);

let canvas: HTMLElement | undefined;

afterEach(() => canvas?.remove());

it.each([
  [360, ["Mute", "Comment", "Record", "More"]],
  [1280, ["Mute", "Comment", "Record", "Comments", "More"]],
])("orders the host verbs in a %i px dock", async (width, verbs) => {
  await page.viewport(width, 800);
  canvas = document.body.appendChild(document.createElement("div"));
  await RecordHost.run({ canvasElement: canvas });
  const shown = [...canvas.querySelectorAll("button")]
    .filter((button) => button.checkVisibility())
    .map((button) => button.getAttribute("aria-label"));
  expect(shown).toEqual(verbs);
});
