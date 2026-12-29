import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import preview from "../../.storybook/preview";
import * as stories from "./NotesRail.stories";

setProjectAnnotations(preview);
const { Drafting } = composeStories(stories);

it("grows the comment field to its text up to six lines, then scrolls", async () => {
  await page.viewport(1024, 800);
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Drafting.run({ canvasElement });
  const canvas = within(canvasElement);
  const field = canvas.getByRole("textbox", { name: "Add a comment" });
  // Measure the one-line height with the web font in, not the fallback.
  await document.fonts.ready;
  const oneLine = field.clientHeight;
  await userEvent.type(
    field,
    "The cold open runs long, so let's cut the first story and start on the laugh",
  );
  // The field grows to the wrapped text: nothing scrolls the first line out of view.
  expect(field.clientHeight).toBeGreaterThan(oneLine);
  expect(field.scrollHeight).toBeLessThanOrEqual(field.clientHeight + 1);
  expect(field.scrollTop).toBe(0);
  // Clearing the time chip widens the field with the text unchanged: it
  // measures again without a ResizeObserver loop.
  const loops: string[] = [];
  const onError = (event: ErrorEvent) => {
    if (event.message.startsWith("ResizeObserver loop"))
      loops.push(event.message);
  };
  window.addEventListener("error", onError);
  const wrapped = field.clientHeight;
  await userEvent.click(
    canvas.getByRole("button", {
      name: "12:04, clear time to make this a session comment",
    }),
  );
  // The observer reports on the next frame and measures on the one after.
  await new Promise(requestAnimationFrame);
  await new Promise(requestAnimationFrame);
  await new Promise(requestAnimationFrame);
  window.removeEventListener("error", onError);
  expect(loops).toEqual([]);
  expect(field.clientHeight).toBeLessThanOrEqual(wrapped);
  expect(field.scrollHeight).toBeLessThanOrEqual(field.clientHeight + 1);
  await userEvent.type(
    field,
    "{Shift>}{Enter}{/Shift}two{Shift>}{Enter}{/Shift}three{Shift>}{Enter}{/Shift}four{Shift>}{Enter}{/Shift}five{Shift>}{Enter}{/Shift}six{Shift>}{Enter}{/Shift}seven",
  );
  // Past six lines the field stops growing and scrolls instead.
  expect(field.scrollHeight).toBeGreaterThan(field.clientHeight + 1);
  await userEvent.clear(field);
  expect(field.clientHeight).toBe(oneLine);
  canvasElement.remove();
});
