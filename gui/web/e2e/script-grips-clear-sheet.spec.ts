import { expect, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { inspectSelection, openPanel, openProject } from "./stageNav";
import { selectWord } from "./transcriptEdit";

const SIZES = [
  { width: 375, height: 667 },
  { width: 390, height: 844 },
] as const;

for (const { width, height } of SIZES) {
  test.describe(`Script grips ${width}x${height}`, () => {
    test.use({
      viewport: { width, height },
      hasTouch: true,
      isMobile: true,
      reducedMotion: "reduce",
    });

    test("the selection grips under the last word clear the Inspector sheet", async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await openPanel(page, "transcript");
      const words = page.locator(".sys-script-body .sys-script-word");
      await expect(words.first()).toBeVisible();
      const last = words.nth((await words.count()) - 1);
      await selectWord(page, last);
      await expect(last).toHaveAttribute("data-selected");
      await inspectSelection(page);
      const sheet = page.locator(".sys-inspector--phone");
      await expect(sheet).toBeVisible();
      await expect
        .poll(async () => {
          const sheetTop = await sheet.evaluate(
            (el) => el.getBoundingClientRect().top,
          );
          const word = await page
            .locator(".sys-script-body [data-selected]")
            .last()
            .evaluate((el) => el.getBoundingClientRect().bottom);
          const rem = await page.evaluate(() =>
            Number.parseFloat(
              getComputedStyle(document.documentElement).fontSize,
            ),
          );
          return sheetTop - (word + 1.25 * rem);
        })
        .toBeGreaterThanOrEqual(0);
    });
  });
}
