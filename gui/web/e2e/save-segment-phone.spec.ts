import { expect, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { expectFeedback } from "./feedback";
import { expectNoHorizontalScroll, expectTouchTargets } from "./modelsMock";
import { openPhoneTimeline } from "./phoneTimeline";
import { setRootFontSize } from "./rootFontSize";
import {
  expectActionsInBody,
  expectActionsPinned,
  expectResizes,
} from "./segmentSheet";
import {
  goToStage,
  openProject,
  openProjectDialog,
  openToolsIfFolded,
} from "./stageNav";
import { setTheme, type Theme, withAppearance } from "./theme";

const CELLS = [
  {
    name: "390x844",
    width: 390,
    height: 844,
    fontPx: null,
    resize: true,
    detent: "half",
    cramped: false,
  },
  {
    name: "320x740",
    width: 320,
    height: 740,
    fontPx: null,
    resize: true,
    detent: "half",
    cramped: false,
  },
  {
    name: "320x568-200pct",
    width: 320,
    height: 568,
    fontPx: 32,
    resize: false,
    detent: "full",
    cramped: true,
  },
] as const;

type Saved = { bodies: Record<string, unknown>[] };

async function mockSave(page: Page): Promise<Saved> {
  const saved: Saved = { bodies: [] };
  await page.route(
    (url) => url.pathname === "/api/segments",
    async (route) => {
      if (route.request().method() !== "POST") {
        await route.fallback();
        return;
      }
      saved.bodies.push(route.request().postDataJSON());
      await route.fulfill({
        json: { status: "added", id: "intro-9f3a", version: 1 },
      });
    },
  );
  return saved;
}

async function openCard(
  page: Page,
  theme: Theme,
  size: { width: number; height: number } | null,
) {
  await openProject(page, e2eProjectPath);
  if (size) await page.setViewportSize(size);
  await setTheme(page, theme);
  await openPhoneTimeline(page);
  const clip = page.locator(".clip-hit").first();
  await clip.tap();
  await expect(clip).toHaveAttribute("aria-pressed", "true");
  const more = page
    .getByRole("toolbar", { name: "Edit actions" })
    .getByRole("button", { name: "More", exact: true });
  await openToolsIfFolded(page, more);
  await more.tap();
  await page
    .getByRole("menuitem", { name: "Save as segment", exact: true })
    .tap();
  const sheet = page.getByRole("dialog", { name: "Save as segment" });
  await expect(sheet).toBeVisible();
  return sheet;
}

for (const phone of [false, true]) {
  test.describe(phone ? "touch phone palette" : "desktop palette", () => {
    test.use(
      phone
        ? {
            viewport: { width: 390, height: 844 },
            hasTouch: true,
            isMobile: true,
          }
        : { viewport: { width: 1280, height: 800 } },
    );

    test("Edit palette opens the existing segment cards", async ({ page }) => {
      await openProject(page, e2eProjectPath);
      if (phone) await openPhoneTimeline(page);
      else await goToStage(page, "edit");
      const clip = page.locator(".clip-hit").first();
      if (phone) await clip.tap();
      else await clip.click();
      await expect(clip).toHaveAttribute("aria-pressed", "true");
      for (const label of ["Save as segment", "Insert segment"]) {
        await openProjectDialog(page, "palette");
        const search = page.getByRole("combobox", { name: "Search commands" });
        await search.fill(label);
        const row = page.getByRole("option", { name: new RegExp(`^${label}`) });
        await expect(row).toBeVisible();
        if (phone) await row.tap();
        else await search.press("Enter");
        const card = page.getByRole("dialog", { name: label });
        await expect(card).toBeVisible();
        const cancel = card.getByRole("button", { name: "Cancel" });
        if (phone) await cancel.tap();
        else await cancel.click();
        await expect(card).toBeHidden();
      }
    });
  });
}

for (const { cell, theme, reducedMotion } of withAppearance(CELLS)) {
  test.describe(`save as segment iphone ${cell.name}`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      hasTouch: true,
      isMobile: true,
      deviceScaleFactor: 1,
    });
    if (cell.resize) test.use({ viewport: { width: 1280, height: 800 } });

    test.beforeEach(async ({ page }) => {
      await page.emulateMedia({
        reducedMotion: reducedMotion ? "reduce" : "no-preference",
      });
    });

    test("the sheet has 44 px controls, never scrolls sideways, and saves with a toast", async ({
      page,
    }) => {
      const saved = await mockSave(page);
      const size = cell.resize
        ? { width: cell.width, height: cell.height }
        : null;
      const sheet = await openCard(page, theme, size);
      if (cell.fontPx) await setRootFontSize(page, cell.fontPx);
      await expect(sheet.getByRole("textbox", { name: "Name" })).toBeVisible();
      await expectTouchTargets(sheet);
      await expectNoHorizontalScroll(page);
      await sheet.getByRole("button", { name: "Save" }).tap();
      await expect(sheet.getByRole("alert")).toHaveText(
        "Enter a name for the segment.",
      );
      await sheet.getByRole("textbox", { name: "Name" }).fill("Cold open");
      await sheet.getByRole("button", { name: "Save" }).tap();
      await expect(sheet).toHaveCount(0);
      await expectFeedback(page, "Saved Cold open to your library");
      expect(saved.bodies).toHaveLength(1);
      expect(saved.bodies[0]).toMatchObject({
        name: "Cold open",
        clip_ids: [expect.any(String)],
      });
    });

    test("keeps Cancel and Save pinned, and Expand and Collapse resize the sheet", async ({
      page,
    }) => {
      await mockSave(page);
      const size = cell.resize
        ? { width: cell.width, height: cell.height }
        : null;
      const sheet = await openCard(page, theme, size);
      if (cell.fontPx) await setRootFontSize(page, cell.fontPx);
      await expect(sheet).toHaveClass(
        new RegExp(`bottom-sheet--${cell.detent}`),
      );
      const names = ["Cancel", "Save"] as const;
      const scroll = sheet.locator(".sys-sheet-scroll");
      if (!cell.cramped)
        expect(await scroll.evaluate((el) => el.scrollTop)).toBe(0);
      expect(
        await scroll.evaluate((el) => el.clientHeight),
      ).toBeGreaterThanOrEqual(64);
      if (cell.cramped) await expectActionsInBody(sheet, names);
      else await expectActionsPinned(sheet, names);
      await expectResizes(sheet, names, cell.cramped ? "body" : "footer");
      await expectNoHorizontalScroll(page);
    });

    test("Save stays reachable with the Name field focused", async ({
      page,
    }) => {
      await mockSave(page);
      const size = cell.resize
        ? { width: cell.width, height: cell.height }
        : null;
      const sheet = await openCard(page, theme, size);
      if (cell.fontPx) await setRootFontSize(page, cell.fontPx);
      await sheet.getByRole("textbox", { name: "Name" }).focus();
      const save = sheet.getByRole("button", { name: "Save", exact: true });
      await save.scrollIntoViewIfNeeded();
      await expect(save).toBeInViewport({ ratio: cell.cramped ? 0.5 : 1 });
    });
  });
}
