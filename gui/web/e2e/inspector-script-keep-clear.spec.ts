import { expect, type Locator, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { setRootFontSize } from "./rootFontSize";
import { inspectSelection, openProject, phone } from "./stageNav";
import { longPressAt, selectWord } from "./transcriptEdit";

const WORDS = '.sys-script-body .sys-script-word[data-word-key^="reference:"]';

const sheetOf = (page: Page) =>
  page.getByRole("dialog", { name: "Inspector", exact: true });

const rect = (locator: Locator) =>
  locator.evaluate((el) => {
    const r = el.getBoundingClientRect();
    return { top: r.top, bottom: r.bottom };
  });

async function stableSheetTop(page: Page): Promise<number> {
  let last = Number.NaN;
  await expect
    .poll(async () => {
      const box = await sheetOf(page).boundingBox();
      const same = box !== null && box.y === last;
      last = box?.y ?? Number.NaN;
      return same;
    })
    .toBe(true);
  return last;
}

const nextFrames = (page: Page) =>
  page.evaluate(
    () =>
      new Promise<void>((done) => {
        let n = 0;
        const tick = () => (++n >= 30 ? done() : requestAnimationFrame(tick));
        requestAnimationFrame(tick);
      }),
  );
const scrollTop = (page: Page) =>
  page.locator(".sys-script-body").evaluate((el) => el.scrollTop);

/** A word whose bottom edge lies in the lower half of the Script body. */
async function lowerWord(page: Page): Promise<Locator> {
  // At large text on a narrow phone a turn's speaker and time stack, which can
  // put its first line below the body: scroll that line up into it.
  await page
    .locator(WORDS)
    .first()
    .evaluate((el) => {
      const body = el.closest(".sys-script-body")!;
      const below =
        el.getBoundingClientRect().bottom - body.getBoundingClientRect().bottom;
      if (below > 0) body.scrollTop += Math.ceil(below);
    });
  const body = await rect(page.locator(".sys-script-body"));
  const mid = (body.top + body.bottom) / 2;
  const count = await page.locator(WORDS).count();
  for (let i = 0; i < count; i++) {
    const word = page.locator(WORDS).nth(i);
    const r = await rect(word);
    if (r.top > mid && r.bottom <= body.bottom) return word;
  }
  throw new Error("no Script word in the lower half of the body");
}

async function selectedWordWithSheet(
  page: Page,
  fontPx: number,
): Promise<Locator> {
  await openProject(page, e2eProjectPath);
  await setRootFontSize(page, fontPx);
  await phone.showText(page);
  const word = await lowerWord(page);
  await selectWord(page, word);
  await expect(word).toHaveAttribute("data-selected");
  await inspectSelection(page);
  await expect(sheetOf(page)).toBeVisible();
  return page.locator(`${WORDS}[data-selected]`).first();
}

test.describe("the phone Inspector sheet over the Script", () => {
  // The sheet's height transition runs only under no-preference motion.
  test.use({ hasTouch: true, reducedMotion: "reduce" });

  const cells = [
    { name: "390x844 r16", width: 390, height: 844, font: 16 },
    { name: "320x640 r16", width: 320, height: 640, font: 16 },
  ];
  for (const cell of cells) {
    test.describe(cell.name, () => {
      test.use({ viewport: { width: cell.width, height: cell.height } });

      test("the selected word ends above the sheet, and above the dock after End and Home", async ({
        page,
      }) => {
        const word = await selectedWordWithSheet(page, cell.font);
        const grip = sheetOf(page).getByRole("slider", {
          name: "Sheet height",
        });
        const top = await stableSheetTop(page);
        expect((await rect(word)).bottom).toBeLessThanOrEqual(top);
        await grip.focus();
        await grip.press("End");
        const full = await stableSheetTop(page);
        const covered = await rect(page.locator(".sys-script-body"));
        expect(full - 8).toBeLessThanOrEqual(covered.top);
        await grip.press("Home");
        const docked = await stableSheetTop(page);
        expect((await rect(word)).bottom).toBeLessThanOrEqual(docked);
      });
    });
  }

  // Tall enough that the frame stays unfolded at this text size: a folded frame
  // scrolls the Script header inside the body, above where the sheet can reach.
  test.describe("320x844 r24", () => {
    test.use({ viewport: { width: 320, height: 844 } });

    test("a sheet at the top of the Script body keeps the guard geometry, and the word is clear after lowering to the dock", async ({
      page,
    }) => {
      const word = await selectedWordWithSheet(page, 24);
      const grip = sheetOf(page).getByRole("slider", { name: "Sheet height" });
      await expect(grip).toHaveAttribute("aria-valuetext", "Full height");
      const top = await stableSheetTop(page);
      const body = await rect(page.locator(".sys-script-body"));
      expect(top - 8).toBeLessThanOrEqual(body.top);
      await grip.focus();
      await grip.press("Home");
      const docked = await stableSheetTop(page);
      expect((await rect(word)).bottom).toBeLessThanOrEqual(docked);
    });
  });

  test.describe("390x844 r16", () => {
    test.use({ viewport: { width: 390, height: 844 } });

    test("a word already above the sheet does not scroll the Script", async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await phone.showText(page);
      const word = page.locator(WORDS).first();
      await selectWord(page, word);
      await expect(word).toHaveAttribute("data-selected");
      await inspectSelection(page);
      await stableSheetTop(page);
      expect(await scrollTop(page)).toBe(0);
    });

    test("another word picked while the sheet is open is revealed", async ({
      page,
    }) => {
      await selectedWordWithSheet(page, 16);
      const top = await stableSheetTop(page);
      const count = await page.locator(WORDS).count();
      let next: Locator | null = null;
      let at = { x: 0, y: 0 };
      for (let i = 0; i < count && !next; i++) {
        const word = page.locator(WORDS).nth(i);
        const box = await word.boundingBox();
        if (box && box.y > top - 8 - 28 && box.y < top - 4) {
          const r = await rect(word);
          if (r.bottom > top - 8) {
            const y = Math.min(box.y + box.height / 2, top - 2);
            for (const f of [0.5, 0.85, 0.15]) {
              if (next) break;
              const x = box.x + box.width * f;
              const hit = await word.evaluate(
                (el, p) => document.elementFromPoint(p.x, p.y) === el,
                { x, y },
              );
              if (hit) {
                next = word;
                at = { x, y };
              }
            }
          }
        }
      }
      if (!next) throw new Error("no word straddling the sheet top");
      await longPressAt(page, at, next);
      await expect
        .poll(async () => (await rect(next as Locator)).bottom)
        .toBeLessThanOrEqual(top);
    });

    test("closing the sheet keeps the last selected word visible", async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await phone.showText(page);
      const count = await page.locator(WORDS).count();
      const last = page.locator(WORDS).nth(count - 1);
      await last.scrollIntoViewIfNeeded();
      await selectWord(page, last);
      await expect(last).toHaveAttribute("data-selected");
      await inspectSelection(page);
      await stableSheetTop(page);
      await sheetOf(page).getByRole("button", { name: "Close" }).click();
      await expect(sheetOf(page)).toBeHidden();
      const body = await rect(page.locator(".sys-script-body"));
      await expect
        .poll(async () => {
          const r = await rect(last);
          return r.top >= body.top && r.bottom <= body.bottom;
        })
        .toBe(true);
    });

    test("scrolling after the sheet opens does not snap the Script back", async ({
      page,
    }) => {
      await selectedWordWithSheet(page, 16);
      const top = await stableSheetTop(page);
      const body = await rect(page.locator(".sys-script-body"));
      const before = await scrollTop(page);
      await page.mouse.move(195, (body.top + top) / 2);
      await page.mouse.wheel(0, -40);
      await expect.poll(() => scrollTop(page)).toBeLessThan(before);
      const moved = await scrollTop(page);
      await stableSheetTop(page);
      await nextFrames(page);
      expect(await scrollTop(page)).toBe(moved);
    });
  });

  test.describe("desktop 1280x800", () => {
    test.use({ viewport: { width: 1280, height: 800 }, hasTouch: false });

    test("selecting a word scrolls nothing", async ({ page }) => {
      await openProject(page, e2eProjectPath);
      const word = page.locator(WORDS).nth(3);
      await selectWord(page, word);
      await expect(word).toHaveAttribute("data-selected");
      await nextFrames(page);
      expect(await scrollTop(page)).toBe(0);
    });
  });
});
