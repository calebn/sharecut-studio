import { expect, type Page, test } from "@playwright/test";
import { storyUrl } from "./storyUrl";

/**
 * #5078: every input and textarea placeholder paints `--color-placeholder`
 * (base.css) at full opacity. The values and their contrast are asserted in
 * placeholderContrast.test.ts (also light-auto, which a story URL cannot reach);
 * this reads what a real page computes, including WebKit's
 * `-webkit-text-fill-color`, which would override `color` if the UA set it.
 */

const INK = {
  dark: "rgb(170, 163, 154)", // --primitive-neutral-425
  light: "rgb(80, 95, 89)", // --primitive-neutral-700
} as const;

/** Stories whose placeholder really renders (checked in a built Storybook). */
const STORIES = [
  "system-composer--empty",
  "system-commentcard--replying",
  "stages-record-notesrail--empty",
  "stages-review-composer--empty",
  "stages-review-commentcard--replying",
  "templates-commandpalette--empty",
  "stages-edit-pendinginspector--suggestion-guest",
  "stages-home-openother--path-fallback",
] as const;

const measure = (page: Page) =>
  page.evaluate(() =>
    [...document.querySelectorAll<HTMLElement>("input, textarea")]
      .filter(
        (el) =>
          el.getAttribute("placeholder")?.trim() &&
          el.getBoundingClientRect().width > 0,
      )
      .map((el) => {
        const style = getComputedStyle(el, "::placeholder");
        return {
          placeholder: el.getAttribute("placeholder"),
          color: style.color,
          opacity: style.opacity,
          fill: style.getPropertyValue("-webkit-text-fill-color"),
        };
      }),
  );

for (const theme of ["light", "dark"] as const) {
  for (const id of STORIES) {
    test(`${id} paints its placeholder in the placeholder role in ${theme}`, async ({
      page,
    }) => {
      await page.emulateMedia({ colorScheme: theme });
      await page.goto(storyUrl(id, { theme }));
      const field = page.locator(
        "input[placeholder]:not([placeholder='']), textarea[placeholder]:not([placeholder=''])",
      );
      await expect(field.first()).toBeVisible();
      const found = await measure(page);
      expect(found.length).toBeGreaterThan(0);
      for (const probe of found) {
        expect(probe, probe.placeholder ?? "").toEqual({
          placeholder: probe.placeholder,
          color: INK[theme],
          opacity: "1",
          fill: INK[theme],
        });
      }
    });
  }

  test(`the command palette Remap placeholder keeps the role under 0.85 opacity in ${theme}`, async ({
    page,
  }) => {
    await page.emulateMedia({ colorScheme: theme });
    await page.goto(storyUrl("templates-commandpalette--empty", { theme }));
    const search = page.getByRole("combobox", { name: "Search commands" });
    await search.fill("split");
    await expect(page.getByRole("status")).toContainText("Tab remaps");
    await search.press("Tab");
    const remap = page.getByRole("textbox", {
      name: "Remap Split at playhead",
    });
    await expect(remap).toBeFocused();
    await expect(remap).toHaveValue("");
    const probe = await remap.evaluate((el) => {
      const style = getComputedStyle(el, "::placeholder");
      const label = el.closest<HTMLElement>(".command-palette-remap");
      return {
        placeholder: el.getAttribute("placeholder"),
        color: style.color,
        opacity: style.opacity,
        fill: style.getPropertyValue("-webkit-text-fill-color"),
        groupOpacity: label ? getComputedStyle(label).opacity : null,
      };
    });
    expect(probe).toEqual({
      placeholder: "K",
      color: INK[theme],
      opacity: "1",
      fill: INK[theme],
      groupOpacity: "0.85",
    });
  });
}

test("forced colors: the computed placeholder colour is recorded, not asserted", async ({
  page,
}, testInfo) => {
  await page.emulateMedia({ forcedColors: "active", colorScheme: "light" });
  await page.goto(storyUrl("system-composer--empty", { theme: "light" }));
  await expect(page.locator("textarea[placeholder]").first()).toBeVisible();
  testInfo.annotations.push({
    type: "forced-colors placeholder",
    description: JSON.stringify(await measure(page)),
  });
});
