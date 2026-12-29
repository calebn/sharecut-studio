import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { expectStoryAxeClean } from "../e2e/axe";
import { storyUrl } from "./storyUrl";

/**
 * A short smoke of the built catalog: it lists its sections, and four stories
 * (atom, system, stage, template) render in a real browser. Component behaviour and layout are
 * tested beside the component, not here (docs/testing-ci.md § Storybook smoke).
 * Every story also renders, plays and passes axe in jsdom
 * (`src/test/allStories.test.tsx`).
 */
const STORIES = [
  "atoms-button--primary",
  "system-player--playing",
  "stages-review-host--queue",
  "templates-timeline--loading",
];

test("the catalog lists its sections in sidebar order", () => {
  const index = JSON.parse(
    readFileSync("storybook-static/index.json", "utf8"),
  ) as { entries: Record<string, { title: string }> };
  const sections = new Set(
    Object.values(index.entries).map((entry) => entry.title.split("/")[0]),
  );
  expect([...sections]).toEqual([
    "Style guide",
    "System",
    "Stages",
    "Atoms",
    "Molecules",
    "Organisms",
    "Templates",
  ]);
});

for (const id of STORIES) {
  test(`${id} renders without errors and passes axe`, async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(storyUrl(id, { theme: "light" }));
    await expect(page.locator("#storybook-root > *").first()).toBeVisible();
    await expectStoryAxeClean(page);
    expect(errors).toEqual([]);
  });
}
