import { composeStories } from "@storybook/react-vite";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import * as stories from "./RoomView.stories";

const { GuestWaitingPhoneLongTitle, HostEmbeddedPhoneWideTarget } =
  composeStories(stories);

let host: HTMLElement | undefined;

afterEach(() => {
  host?.remove();
  host = undefined;
});

async function show(story: typeof GuestWaitingPhoneLongTitle) {
  await page.viewport(360, 800);
  host = document.body.appendChild(document.createElement("div"));
  await story.run({ canvasElement: host });
  await document.fonts.ready;
  return host;
}

const one = (root: HTMLElement, selector: string) => {
  const el = root.querySelector<HTMLElement>(selector);
  if (!el) throw new Error(`No ${selector}`);
  return el;
};

it("wraps a long title without cutting its height on a phone", async () => {
  const title = one(await show(GuestWaitingPhoneLongTitle), "h1");
  expect(title.clientHeight).toBeGreaterThan(0);
  expect(title.scrollHeight).toBeLessThanOrEqual(title.clientHeight + 1);
});

it("keeps the whole session label beside the widest target", async () => {
  const label = one(
    await show(HostEmbeddedPhoneWideTarget),
    ".sys-room-view-session",
  );
  expect(label.textContent).toBe("Session 3");
  expect(label.clientWidth).toBeGreaterThan(0);
  expect(label.scrollWidth).toBeLessThanOrEqual(label.clientWidth + 1);
});
