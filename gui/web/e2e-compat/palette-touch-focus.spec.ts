import { expect, type Page, test } from "@playwright/test";
import { chooseHomeMenuItem, openHome } from "../e2e/home";
import { withShareableProject } from "../e2e/shareableProject";
import { openHostShare } from "../e2e/shareNavigation";

const searchBox = (page: Page) =>
  page.getByRole("combobox", { name: "Search commands" });

const paletteDialog = (page: Page) =>
  page.getByRole("dialog", { name: "Commands and shortcuts" });

async function focusedControl(page: Page) {
  return page.evaluate(() => ({
    tag: document.activeElement?.tagName,
    label: document.activeElement?.getAttribute("aria-label"),
  }));
}

async function expectSearchTapStartsSearching(page: Page, query: string) {
  await searchBox(page).tap();
  await expect(searchBox(page)).toBeFocused();
  await page.keyboard.type(query);
  await expect(
    page.getByRole("option", { name: new RegExp(query, "i") }).first(),
  ).toBeVisible();
}

async function openHomePalette(page: Page, open: () => Promise<void>) {
  await openHome(page);
  await chooseHomeMenuItem(page, "Help");
  await open();
}

test.describe("palette focus by pointer", () => {
  test.describe("touch phone", () => {
    test.use({
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
      reducedMotion: "reduce",
    });

    test("a tap on the project header opens on Close, then a tap on Search types", async ({
      page,
    }) => {
      await withShareableProject(async (projectPath) => {
        await openHostShare(page, projectPath);
        await page.locator(".sys-header-project").tap();
        await page
          .getByRole("menuitem", {
            name: "Commands and shortcuts",
            exact: true,
          })
          .tap();
        await expect(paletteDialog(page)).toBeVisible();
        await expect(searchBox(page)).not.toBeFocused();
        expect(await focusedControl(page)).toEqual({
          tag: "BUTTON",
          label: "Close",
        });
        await expectSearchTapStartsSearching(page, "split");
      });
    });

    test("a tap on Home's Commands and shortcuts row opens on Close, then a tap on Search types", async ({
      page,
    }) => {
      await openHomePalette(page, () =>
        page.getByRole("button", { name: "Commands and shortcuts" }).tap(),
      );
      await expect(paletteDialog(page)).toBeVisible();
      await expect(searchBox(page)).not.toBeFocused();
      expect(await focusedControl(page)).toEqual({
        tag: "BUTTON",
        label: "Close",
      });
      await expectSearchTapStartsSearching(page, "guides");
    });
  });

  test.describe("touch-first screen with a mouse", () => {
    test.use({
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
      reducedMotion: "reduce",
    });

    test("a mouse click then ? on Home focuses Search", async ({ page }) => {
      await openHome(page);
      await page.getByRole("banner").click({ position: { x: 350, y: 20 } });
      await page.keyboard.press("?");
      await expect(paletteDialog(page)).toBeVisible();
      await expect(searchBox(page)).toBeFocused();
    });
  });

  test.describe("desktop mouse", () => {
    test.use({ viewport: { width: 1280, height: 800 } });

    test("a click on Home's Commands and shortcuts row focuses Search", async ({
      page,
    }) => {
      await openHomePalette(page, () =>
        page.getByRole("button", { name: "Commands and shortcuts" }).click(),
      );
      await expect(paletteDialog(page)).toBeVisible();
      await expect(searchBox(page)).toBeFocused();
    });

    test("a click on the project header Commands and shortcuts button focuses Search", async ({
      page,
    }) => {
      await withShareableProject(async (projectPath) => {
        await openHostShare(page, projectPath);
        await page
          .getByRole("button", { name: "Commands and shortcuts", exact: true })
          .click();
        await expect(paletteDialog(page)).toBeVisible();
        await expect(searchBox(page)).toBeFocused();
      });
    });
  });
});
