import { composeStories } from "@storybook/react-vite";
import { afterEach, expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import * as stories from "./ReviewQueue.stories";

const composed = composeStories(stories);

const BUSY_HEAD_BUTTONS = [
  "Find more",
  "Sort and speaker",
  "Show everyone",
  "All, 102",
  "Suggestions, 87",
  "Comments, 12",
  "Checks, 3",
];

let host: HTMLElement | undefined;

afterEach(async () => {
  host?.remove();
  host = undefined;
  document.documentElement.style.fontSize = "";
  await userEvent.unhover(document.body);
});

it.each([
  ["GuestConflictsLargeText320", ["Dismiss all"]],
  ["GuestConflictsLargeText390", ["Dismiss all"]],
  ["HostBusyHeadLargeText145", BUSY_HEAD_BUTTONS],
  ["HostBusyHeadLargeText85", BUSY_HEAD_BUTTONS],
  ["HostBusyHeadLargeText65", BUSY_HEAD_BUTTONS],
] as const)("%s keeps its head inside the frame", async (story, names) => {
  await page.viewport(1280, 800);
  host = document.body.appendChild(document.createElement("div"));
  await composed[story].run({ canvasElement: host });
  await document.fonts.ready;

  const frame = host.querySelector<HTMLElement>("[style*='inline-size']");
  const head = host.querySelector<HTMLElement>(".rv-head");
  if (!frame) throw new Error("No frame");
  const edge = frame.getBoundingClientRect();
  expect(edge.width).toBeGreaterThan(0);
  if (head) expect(head.scrollWidth).toBeLessThanOrEqual(head.clientWidth);
  let measured = 0;
  for (const name of names) {
    const button = page
      .elementLocator(host)
      .getByRole("button", { name, exact: true });
    const box = button.element().getBoundingClientRect();
    if (box.width === 0) continue;
    measured += 1;
    expect(box.left).toBeGreaterThanOrEqual(edge.left);
    expect(box.right).toBeLessThanOrEqual(edge.right + 0.5);
  }
  expect(measured).toBeGreaterThan(0);
  expect(frame.scrollWidth).toBeLessThanOrEqual(frame.clientWidth);
});
