import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { userEvent } from "storybook/test";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import preview from "../../../.storybook/preview";
import * as stories from "./Prepare.stories";

setProjectAnnotations(preview);
const { Phone, PhoneNotStarted } = composeStories(stories);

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

describe("Prepare on a phone", () => {
  it("folds Getting ready behind a keyboard-operable summary", async () => {
    await page.viewport(360, 780);
    const canvas = within(await show(Phone));
    const heading = canvas.getAllByRole("heading", { level: 2 })[0];
    if (!heading) throw new Error("Expected Getting ready heading");
    const summary = within(heading).getByRole("button", {
      name: /Getting ready: 1 of 5 done/,
    });
    expect(summary).toHaveAttribute("aria-expanded", "false");
    await userEvent.tab();
    expect(summary).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(summary).toHaveAttribute("aria-expanded", "true");
    expect(canvas.getByRole("list", { name: "Getting ready" })).toBeVisible();
  });

  it("starts expanded before the first run", async () => {
    await page.viewport(360, 780);
    const canvas = within(await show(PhoneNotStarted));
    expect(
      canvas.getByRole("button", { name: /Getting ready/ }),
    ).toHaveAttribute("aria-expanded", "true");
  });
});
