import { expect, type Locator, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { setRootFontSize } from "./rootFontSize";
import { inspectSelection, openPanel, openProject } from "./stageNav";
import { selectWord } from "./transcriptEdit";

async function expectHitsItself(target: Locator) {
  await expect
    .poll(() =>
      target.evaluate((el) => {
        const r = el.getBoundingClientRect();
        const hit = document.elementFromPoint(
          r.x + r.width / 2,
          r.y + r.height / 2,
        );
        return el.contains(hit);
      }),
    )
    .toBe(true);
}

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

  async function selectLastAtHalf(page: Page) {
    await openProject(page, e2eProjectPath);
    await openPanel(page, "transcript");
    const words = page.locator(".sys-script-body .sys-script-word");
    await expect(words.first()).toBeVisible();
    const word = words.nth((await words.count()) - 1);
    await selectWord(page, word);
    await inspectSelection(page);
    await expect(page.locator(".sys-script-header")).toBeHidden();
    return word;
  }

  async function expectWordClear(page: Page, word: Locator) {
    const sheet = page.locator(".sys-inspector--phone");
    await expect
      .poll(async () => {
        const sheetTop = (await sheet.boundingBox())!.y;
        const box = (await word.boundingBox())!;
        return sheetTop - (box.y + box.height + 20);
      })
      .toBeGreaterThanOrEqual(0);
  }

  test("closing Find at half lets the header give way again", async ({
    page,
  }) => {
    const word = await selectLastAtHalf(page);
    for (let i = 0; i < 2; i += 1) {
      await page.keyboard.press("ControlOrMeta+f");
      await expect(page.locator(".sys-edit-find input").first()).toBeFocused();
      await page.keyboard.press("Escape");
      await expect(page.locator(".sys-script-header")).toBeHidden();
      await expect(word).toBeFocused();
      await expectWordClear(page, word);
    }
  });

  test("Find drops the sheet to its dock and gives half back on close", async ({
    page,
  }) => {
    const word = await selectLastAtHalf(page);
    const sheet = page.locator(".sys-inspector--phone");
    await page.keyboard.press("ControlOrMeta+f");
    await expect(sheet).toHaveAttribute("data-detent", "dock");
    const close = page.getByRole("button", { name: "Close find" });
    await expect(close).toBeInViewport({ ratio: 1 });
    await expectHitsItself(close);
    await expectHitsItself(page.locator(".sys-edit-find input").first());
    await expectWordClear(page, word);
    await expect(word).toHaveAttribute("data-selected");
    await page.screenshot({ path: test.info().outputPath("320-find.png") });
    await close.tap();
    await expect(sheet).toHaveAttribute("data-detent", "half");
    await expect(word).toHaveAttribute("data-selected");
  });

  test("a sheet moved while Find is open stays where it was put", async ({
    page,
  }) => {
    await selectLastAtHalf(page);
    const sheet = page.locator(".sys-inspector--phone");
    const grip = page.getByRole("slider", { name: "Sheet height" });
    await page.keyboard.press("ControlOrMeta+f");
    await expect(sheet).toHaveAttribute("data-detent", "dock");
    await grip.press("End");
    await expect(sheet).toHaveAttribute("data-detent", "full");
    await grip.press("Home");
    await expect(sheet).toHaveAttribute("data-detent", "dock");
    await page.getByRole("button", { name: "Close find" }).tap();
    await expect(page.locator(".sys-edit-find")).toHaveCount(0);
    await expect(sheet).toHaveAttribute("data-detent", "dock");
  });

  test("a status is shown at half, and the header gives way after it", async ({
    page,
  }) => {
    const word = await selectLastAtHalf(page);
    await page.locator(".sys-script-notice").evaluate((el) => {
      el.append(document.createElement("button"));
      el.lastElementChild!.textContent = "Update";
    });
    await expect(page.getByRole("button", { name: "Update" })).toBeVisible();
    await expect(page.locator(".sys-script-header")).toBeVisible();
    const sheet = page.locator(".sys-inspector--phone");
    await expect
      .poll(async () => {
        const sheetTop = (await sheet.boundingBox())!.y;
        const box = (await word.boundingBox())!;
        return sheetTop - (box.y + box.height);
      })
      .toBeGreaterThanOrEqual(0);
    await page
      .locator(".sys-script-notice")
      .evaluate((el) => el.lastElementChild!.remove());
    await expect(page.locator(".sys-script-header")).toBeHidden();
    await expectWordClear(page, word);
  });

  test("the dock Clear keeps focus on the word", async ({ page }) => {
    const word = await selectLastAtHalf(page);
    const sheet = page.locator(".sys-inspector--phone");
    await sheet.getByRole("button", { name: "Clear selection" }).tap();
    await expect(sheet).toBeHidden();
    await expect(word).toBeFocused();
  });

  test("a turn and back after the dock detent hides the header again", async ({
    page,
  }) => {
    await selectLastAtHalf(page);
    const grip = page.getByRole("slider", { name: "Sheet height" });
    const header = page.locator(".sys-script-header");
    await grip.press("Home");
    await expect(header).toBeVisible();
    await grip.press("ArrowUp");
    await expect(header).toBeHidden();
    await page.setViewportSize({ width: 640, height: 320 });
    await page.setViewportSize({ width: 320, height: 640 });
    await expect(page.locator(".sys-inspector--phone")).toHaveAttribute(
      "data-detent",
      "half",
    );
    await expect(header).toBeHidden();
  });
});

for (const { width, height, px } of [
  { width: 320, height: 568, px: 16 },
  { width: 390, height: 844, px: 32 },
] as const) {
  test.describe(`Find at ${width}x${height}, ${px}px text`, () => {
    test.use({
      viewport: { width, height },
      hasTouch: true,
      isMobile: true,
      reducedMotion: "reduce",
    });

    test("the Find field and Close stay on screen with the match", async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await setRootFontSize(page, px);
      await openPanel(page, "transcript");
      const words = page.locator(".sys-script-body .sys-script-word");
      await expect(words.first()).toBeVisible();
      const word = words.nth((await words.count()) - 1);
      await selectWord(page, word);
      await inspectSelection(page);
      const sheet = page.locator(".sys-inspector--phone");
      await expect(sheet).toBeVisible();
      await page.keyboard.press("ControlOrMeta+f");
      await expect(sheet).toHaveAttribute("data-detent", "dock");
      expect(
        await page
          .locator(".sys-script-header")
          .evaluate((header) =>
            Boolean(
              header.compareDocumentPosition(
                document.querySelector(".sys-edit-find")!,
              ) & Node.DOCUMENT_POSITION_FOLLOWING,
            ),
          ),
      ).toBe(true);
      const input = page.locator(".sys-edit-find input").first();
      const close = page.getByRole("button", { name: "Close find" });
      for (const control of [input, close]) {
        await expect(control).toBeInViewport({ ratio: 1 });
        await expectHitsItself(control);
      }
      await input.fill("glance");
      const match = page.locator('.sys-script-word[data-found="current"]');
      await expect(match).toBeInViewport({ ratio: 1 });
      await expectHitsItself(match);
      for (const control of [input, close]) {
        await expect(control).toBeInViewport({ ratio: 1 });
        await expectHitsItself(control);
      }
      await page.screenshot({
        path: test.info().outputPath(`find-${width}-${px}.png`),
      });
      await close.tap();
      await expect(page.locator(".sys-edit-find")).toHaveCount(0);
    });
  });
}
