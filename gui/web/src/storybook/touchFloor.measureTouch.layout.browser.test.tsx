import { composeStories } from "@storybook/react-vite";
import type { ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import * as help from "../home/HelpDialogView.stories";
import * as storage from "../projectStorage/StorageSheet.stories";
import * as comments from "../system/CommentCard.stories";

/**
 * The 44 px floor on a coarse pointer for choices that `e2e/touch-floor.spec.ts` does not open.
 * A checkbox or radio is its label's glyph, so the label is what has to hold the floor.
 */
const FLOOR = 44 - 0.5;
const { ReadyToSubmit } = composeStories(help);
const { AllCopied, LanBrowser, OnlyInTheBucket } = composeStories(storage);
const { WithActions } = composeStories(comments);

let host: HTMLElement | undefined;
let root: Root | undefined;

afterEach(() => {
  root?.unmount();
  host?.remove();
  root = undefined;
  host = undefined;
});

for (const [name, Story] of [
  ["free to change", AllCopied],
  ["held by originals to get back", OnlyInTheBucket],
  ["on a browser that can't connect a bucket", LanBrowser],
] as const) {
  it(`holds 44 px for each storage choice: ${name}`, async () => {
    await show(<Story />);
    const rows = [
      ...document.querySelectorAll('input[name="storage-mode"]'),
    ].map((input) => input.closest("label"));
    expect(rows).toHaveLength(2);
    expectFloor([
      ...rows,
      ...document.querySelectorAll(".storage-sheet-select > select"),
    ]);
  });
}

it("holds 44 px for each action of a comment, however short its text", async () => {
  await show(<WithActions />);
  const rows = [...document.querySelectorAll(".sys-comment-action-label")];
  expect(rows.length).toBeGreaterThan(0);
  shorten(rows[0]);
  expectFloor(rows);
});

it("holds 44 px for the consent to upload a report", async () => {
  await show(<ReadyToSubmit />);
  const box = document.querySelector(
    '.help-report-consent input[type="checkbox"]',
  );
  const label = box?.closest("label");
  shorten(label);
  expectFloor([label]);
});

async function show(node: ReactNode): Promise<void> {
  await page.viewport(390, 844);
  expect(matchMedia("(pointer: coarse)").matches).toBe(true);
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  root.render(node);
  await document.fonts.ready;
  await expect.poll(() => document.querySelector("label input")).not.toBeNull();
}

/** One letter, so that the floor comes from the rule and not from the text. */
function shorten(label: Element | null | undefined): void {
  const text = label?.querySelector("span");
  expect(text).toBeTruthy();
  if (text) text.textContent = "a";
}

function expectFloor(targets: (Element | null | undefined)[]): void {
  for (const target of targets) {
    const box = target?.getBoundingClientRect();
    expect(box?.height).toBeGreaterThanOrEqual(FLOOR);
    expect(box?.width).toBeGreaterThanOrEqual(FLOOR);
  }
}
