import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import preview from "../../.storybook/preview";
import * as linkRowStories from "./LinkRow.stories";

setProjectAnnotations(preview);
const { ReadyRowLargeText, NoAddress } = composeStories(linkRowStories);

let canvasElement: HTMLElement;
afterEach(() => canvasElement.remove());

async function sentenceInRow(story: typeof NoAddress, text: string) {
  await page.viewport(1024, 800);
  canvasElement = document.body.appendChild(document.createElement("div"));
  await story.run({ canvasElement });
  await document.fonts.ready;
  const sentence = within(canvasElement).getByText(text);
  expect(sentence.getBoundingClientRect().width).toBeGreaterThan(0);
  expect(sentence.scrollWidth).toBeLessThanOrEqual(sentence.clientWidth + 1);
  const range = document.createRange();
  range.selectNodeContents(sentence);
  const painted = range.getBoundingClientRect();
  const row = sentence.closest<HTMLElement>(".sys-link");
  if (!row) throw new Error("no link row");
  const rowBox = row.getBoundingClientRect();
  expect(painted.left).toBeGreaterThanOrEqual(rowBox.left - 1);
  expect(painted.right).toBeLessThanOrEqual(rowBox.right + 1);
  return sentence;
}

it("keeps the large-text sentence inside the row, below the role chips", async () => {
  const sentence = await sentenceInRow(
    ReadyRowLargeText,
    "Made when you copy it",
  );
  const chips = within(canvasElement)
    .getByRole("group", { name: "Who can open it" })
    .getBoundingClientRect();
  expect(sentence.getBoundingClientRect().top).toBeGreaterThanOrEqual(
    chips.bottom - 1,
  );
});

it("keeps the no-address sentence inside the row", async () => {
  await sentenceInRow(NoAddress, "This link has no address to copy yet.");
});
