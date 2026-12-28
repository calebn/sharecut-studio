import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { e2eProjectPath } from "./env";
import {
  addEnvelopePoint,
  openEnvelopePoint,
} from "./envelopeCreationEvidence";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { settleAnimations } from "./motion";
import { switchE2eProject } from "./shareableProject";
import { goToStage, inspectSelection, openProject, phone } from "./stageNav";
import { setTheme, withAppearance } from "./theme";
import { inspectTrack } from "./trackHeader";
import { withDocumentCommandTypes } from "./transcriptEdit";

let projectPath: string;
let workspaceDir: string;

test.beforeEach(async () => {
  const fixture = createRelocatedE2eProject("sharecut-e2e-dock-close-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

const sheetOf = (page: Page) =>
  page.getByRole("dialog", { name: "Inspector", exact: true });

async function openAtDock(page: Page): Promise<{
  clip: Locator;
  opener: Locator | null;
  sheet: Locator;
}> {
  const clip = page.locator(".clip-hit").first();
  await clip.tap();
  await expect(clip).toHaveAttribute("aria-pressed", "true");
  const opener = page
    .getByRole("toolbar", { name: "Edit actions" })
    .getByRole("button", { name: "Inspect", exact: true });
  const reachable = await opener.isVisible();
  await inspectSelection(page);
  const sheet = sheetOf(page);
  await expect(sheet).toBeVisible();
  const grip = sheet.getByRole("slider", { name: "Sheet height" });
  await grip.focus();
  await grip.press("Home");
  await expect(grip).toHaveAttribute("aria-valuetext", "Dock");
  return { clip, opener: reachable ? opener : null, sheet };
}

for (const { width, height } of [
  { width: 390, height: 844 },
  { width: 320, height: 568 },
  { width: 360, height: 640 },
]) {
  test.describe(`${width}x${height} phone`, () => {
    test.use({
      viewport: { width, height },
      hasTouch: true,
      reducedMotion: "reduce",
    });

    test("Close sits in view at the dock detent and hides the sheet, keeping the selection", async ({
      page,
    }) => {
      await openProject(page, projectPath);
      await goToStage(page, "edit");
      await phone.showTimeline(page);
      await withDocumentCommandTypes(page, async (commands) => {
        for (let round = 0; round < 2; round += 1) {
          const { clip, opener, sheet } = await openAtDock(page);
          const close = sheet
            .locator(".sys-inspector-dock")
            .getByRole("button", { name: "Close", exact: true });
          await expect(close).toHaveCount(1);
          await expect(close).toBeInViewport({ ratio: 1 });
          const bounds = await close.boundingBox();
          expect(bounds?.width).toBeGreaterThanOrEqual(44);
          expect(bounds?.height).toBeGreaterThanOrEqual(44);
          await close.tap();
          await expect(sheet).toHaveCount(0);
          await expect(clip).toHaveAttribute("aria-pressed", "true");
          if (opener) await expect(opener).toBeFocused();
          expect(commands).toEqual([]);
        }
      });
    });
  });
}

async function moveToHalfDetent(sheet: Locator): Promise<void> {
  if ((await sheet.getAttribute("data-detent")) !== "half") {
    const grip = sheet.getByRole("slider", { name: "Sheet height" });
    await grip.focus();
    await grip.press("ArrowDown");
  }
  await expect(sheet).toHaveAttribute("data-detent", "half");
  await settleAnimations(sheet);
}

async function expectHalfDetentGeometry(
  page: Page,
  sheet: Locator,
  expectedRowIds: readonly [string, string],
  expectFiftyPercent: boolean,
): Promise<void> {
  await moveToHalfDetent(sheet);
  const measured = await sheet.evaluate((el, rowIds) => {
    const slot =
      el instanceof HTMLElement
        ? (el.offsetParent as HTMLElement | null)
        : null;
    const roomHeight = slot?.clientHeight ?? 0;
    const roomTop = slot?.getBoundingClientRect().top ?? 0;
    const sheetRect = el.getBoundingClientRect();
    const dockRect = el
      .querySelector<HTMLElement>(".sys-inspector-dock")
      ?.getBoundingClientRect();
    const header = el.querySelector<HTMLElement>(".sys-inspector-header");
    const headerRect = header?.getBoundingClientRect();
    const title = header?.querySelector<HTMLElement>(".sys-sheet-title");
    const nameInput = title?.querySelector<
      HTMLInputElement | HTMLTextAreaElement
    >("input, textarea");
    const nameEl = nameInput ?? title ?? null;
    const nameText = nameInput
      ? nameInput.value.trim()
      : (title?.textContent?.trim() ?? "");
    const nameRect = nameEl?.getBoundingClientRect();
    const nameHit = nameRect
      ? document.elementFromPoint(
          nameRect.left + nameRect.width / 2,
          nameRect.top + nameRect.height / 2,
        )
      : null;
    const scroll = el.querySelector<HTMLElement>(".sys-inspector-scroll");
    const scrollRect = scroll?.getBoundingClientRect();
    const rows = [...el.querySelectorAll<HTMLElement>(".sys-inspector-row")]
      .slice(0, 2)
      .map((row) => {
        const rect = row.getBoundingClientRect();
        const controls = [
          ...row.querySelectorAll<HTMLElement>(
            'button, input, select, [role="spinbutton"], [role="radio"]',
          ),
        ].map((control) => {
          const cRect = control.getBoundingClientRect();
          const hit = document.elementFromPoint(
            cRect.left + cRect.width / 2,
            cRect.top + cRect.height / 2,
          );
          return {
            width: cRect.width,
            height: cRect.height,
            insideScroll:
              scrollRect !== undefined &&
              cRect.top >= scrollRect.top - 0.5 &&
              cRect.bottom <= scrollRect.bottom + 0.5,
            unobstructed:
              hit === control || (hit !== null && control.contains(hit)),
          };
        });
        return {
          id: row.getAttribute("data-row"),
          insideScroll:
            scrollRect !== undefined &&
            rect.top >= scrollRect.top - 0.5 &&
            rect.bottom <= scrollRect.bottom + 0.5,
          controls,
        };
      });
    return {
      roomHeight,
      timelineAbove: sheetRect.top - roomTop,
      sheetHeight: sheetRect.height,
      dockHeight: dockRect?.height ?? 0,
      docOverflow:
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth,
      sheetOverflow: el.scrollWidth - el.clientWidth,
      nameText,
      nameVisible:
        headerRect !== undefined &&
        nameRect !== undefined &&
        nameRect.width > 0 &&
        nameRect.height > 0 &&
        nameRect.top >= headerRect.top - 0.5 &&
        nameRect.bottom <= headerRect.bottom + 0.5 &&
        headerRect.top >= sheetRect.top - 0.5 &&
        headerRect.bottom <= sheetRect.bottom + 0.5,
      nameUnobstructed:
        nameEl !== null &&
        nameHit !== null &&
        (nameHit === nameEl || nameEl.contains(nameHit)),
      scrollTop: scroll?.scrollTop ?? -1,
      rowIdsMatch:
        rows.length === 2 &&
        rows[0]?.id === rowIds[0] &&
        rows[1]?.id === rowIds[1],
      rows,
    };
  }, expectedRowIds);

  expect(measured.docOverflow).toBeLessThanOrEqual(0);
  expect(measured.sheetOverflow).toBeLessThanOrEqual(0);
  expect(measured.sheetHeight).toBeGreaterThan(measured.dockHeight + 16);
  expect(measured.sheetHeight).toBeLessThan(measured.roomHeight * 0.92 - 16);
  expect(measured.timelineAbove).toBeGreaterThanOrEqual(100);
  if (expectFiftyPercent) {
    expect(
      Math.abs(measured.sheetHeight - measured.roomHeight * 0.5),
    ).toBeLessThanOrEqual(1);
  }
  expect(measured.nameText.length).toBeGreaterThan(0);
  expect(measured.nameVisible).toBe(true);
  expect(measured.nameUnobstructed).toBe(true);
  expect(measured.scrollTop).toBe(0);
  expect(measured.rowIdsMatch).toBe(true);
  for (const row of measured.rows) {
    expect(row.insideScroll).toBe(true);
    expect(row.controls.length).toBeGreaterThan(0);
    for (const control of row.controls) {
      expect(control.insideScroll).toBe(true);
      expect(control.unobstructed).toBe(true);
      expect(control.width).toBeGreaterThanOrEqual(44);
      expect(control.height).toBeGreaterThanOrEqual(44);
    }
  }
  await expectPageAxeClean(page, ".sys-inspector--phone");
}

for (const { cell: viewport, theme, reducedMotion } of withAppearance([
  { width: 320, height: 640 },
  { width: 320, height: 568 },
  { width: 390, height: 844 },
] as const)) {
  test.describe(`half detent on ${viewport.width}x${viewport.height} ${theme}`, () => {
    test.use({
      viewport,
      hasTouch: true,
      isMobile: true,
      reducedMotion: reducedMotion ? "reduce" : "no-preference",
    });

    test("shows the selection name and first two fields without scrolling, distinct from dock and full", async ({
      page,
    }) => {
      await openProject(page, projectPath);
      await goToStage(page, "edit");
      await setTheme(page, theme);
      await phone.showTimeline(page);
      const expectFiftyPercent = viewport.width >= 390;

      // 1. Clip: Start + End
      await page.locator(".clip-hit").first().tap();
      await inspectSelection(page);
      const sheet = sheetOf(page);
      await expect(sheet).toBeVisible();
      await expectHalfDetentGeometry(
        page,
        sheet,
        ["start", "end"],
        expectFiftyPercent,
      );
      await sheet
        .locator(".sys-inspector-header")
        .getByRole("button", { name: "Close", exact: true })
        .tap();
      await expect(sheet).toHaveCount(0);

      // 2. Track: Person + Add person
      await inspectTrack(page, "reference", "tap");
      await expect(sheet).toBeVisible();
      await expectHalfDetentGeometry(
        page,
        sheet,
        ["person", "addPerson"],
        expectFiftyPercent,
      );

      // 3. Envelope point: Time + Level
      await page
        .getByRole("button", { name: "Show volume envelope", exact: true })
        .tap();
      await sheet
        .locator(".sys-inspector-header")
        .getByRole("button", { name: "Close", exact: true })
        .tap();
      await expect(sheet).toHaveCount(0);
      await addEnvelopePoint(page, { trackId: "reference", share: 0.5 });
      await openEnvelopePoint(page, 2);
      await expect(sheet).toBeVisible();
      await expectHalfDetentGeometry(
        page,
        sheet,
        ["time", "level"],
        expectFiftyPercent,
      );
    });
  });
}
