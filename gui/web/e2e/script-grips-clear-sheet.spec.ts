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

test.describe("Script grips 320x640", () => {
  test.use({
    viewport: { width: 320, height: 640 },
    hasTouch: true,
    isMobile: true,
    reducedMotion: "reduce",
  });

  for (const which of ["first", "last"] as const) {
    test(`the grips under the ${which} word clear the half sheet, keeping Clear and Find reachable`, async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await openPanel(page, "transcript");
      const words = page.locator(".sys-script-body .sys-script-word");
      await expect(words.first()).toBeVisible();
      const index = which === "first" ? 0 : (await words.count()) - 1;
      const word = words.nth(index);
      await selectWord(page, word);
      await expect(word).toHaveAttribute("data-selected");
      await inspectSelection(page);
      const sheet = page.locator(".sys-inspector--phone");
      await expect(sheet).toHaveAttribute("data-detent", "half");
      await expect
        .poll(async () => {
          const sheetTop = (await sheet.boundingBox())!.y;
          const box = (await word.boundingBox())!;
          return sheetTop - (box.y + box.height + 20);
        })
        .toBeGreaterThanOrEqual(0);
      const header = page.locator(".sys-script-header");
      await expect(header).toBeHidden();
      await expect(
        sheet.getByRole("button", { name: "Clear selection" }),
      ).toBeInViewport();
      await page.screenshot({
        path: test.info().outputPath(`320-${which}-half.png`),
      });
      await page.getByRole("slider", { name: "Sheet height" }).press("Home");
      await expect(sheet).toHaveAttribute("data-detent", "dock");
      await expect(header).toBeVisible();
      await expect(
        page.getByRole("button", { name: "Find in transcript" }),
      ).toBeInViewport();
      await page.getByRole("slider", { name: "Sheet height" }).press("ArrowUp");
      await expect(header).toBeHidden();
      await sheet.getByRole("button", { name: "Clear selection" }).tap();
      await expect(sheet).toBeHidden();
      await expect(header).toBeVisible();
    });
  }
});
