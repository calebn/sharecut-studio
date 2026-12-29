import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { expect, it } from "vitest";
import { page } from "vitest/browser";
import preview from "../../../.storybook/preview";
import * as recordStories from "./RecordStage.stories";

setProjectAnnotations(preview);
const { NoRoomWithTarget } = composeStories(recordStories);

it("lines the parked target up with the empty-room card without overflow", async () => {
  await page.viewport(1280, 800);
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await NoRoomWithTarget.run({ canvasElement });
  await document.fonts.ready;
  const canvas = within(canvasElement);
  const note = canvas.getByRole("region", { name: "Record target" });
  const card = canvas.getByRole("region", { name: "No record room yet" });
  const noteLeft = note.getBoundingClientRect().left;
  expect(noteLeft).toBeGreaterThan(0);
  expect(noteLeft).toBeCloseTo(card.getBoundingClientRect().left, 0);
  expect(note.scrollWidth).toBeLessThanOrEqual(note.clientWidth);
  canvasElement.remove();
});
