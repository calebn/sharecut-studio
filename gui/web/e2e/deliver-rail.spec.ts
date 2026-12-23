import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectSurfaceAxeClean } from "./axe";
import { e2eProjectPath } from "./env";
import { expectNoHorizontalScroll } from "./modelsMock";
import { setRootFontSize } from "./rootFontSize";
import {
  deliverRow,
  goToStage,
  openDeliverOutput,
  openProject,
  openProjectDialog,
  reloadProject,
} from "./stageNav";

test.use({ viewport: { width: 1280, height: 800 } });

const rail = (page: Page) =>
  page.getByRole("navigation", { name: "Deliver outputs" });
const bench = (page: Page) => page.getByRole("region", { name: "Output" });
const foot = (page: Page) =>
  page.getByRole("region", { name: "Export", exact: true });

async function box(target: Locator) {
  const bounds = await target.boundingBox();
  if (!bounds) throw new Error("Not laid out");
  return bounds;
}

async function expectListPageDockPinned(page: Page) {
  const scroller = page.locator(".dv-page--sub");
  const dock = page.locator(".dv-dock");
  await expect(dock).toBeVisible();
  await expect(scroller).toBeVisible();
  await expect(
    foot(page).getByRole("button", { name: "Export", exact: true }),
  ).toBeEnabled();
  const dockBox = await box(dock);
  const scrollerBox = await box(scroller);
  expect(dockBox.y).toBeGreaterThanOrEqual(
    scrollerBox.y + scrollerBox.height - 1,
  );
  await expect(
    foot(page).getByRole("button", { name: "Export", exact: true }),
  ).toBeInViewport({ ratio: 1 });
}

test("the rail moves by arrow keys, opens with Enter and Esc goes back to the row", async ({
  page,
}) => {
  await openProject(page, e2eProjectPath, { stage: "deliver" });
  const current = rail(page).locator('[data-row-control][aria-current="true"]');
  await expect(current).toHaveCount(1);
  await current.focus();
  await page.keyboard.press("Home");
  await expect(deliverRow(page, "Episode file")).toBeFocused();
  await page.keyboard.press("ArrowDown");
  const chapters = deliverRow(page, "Chapters");
  await expect(chapters).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(chapters).toHaveAttribute("aria-current", "true");
  const title = bench(page).getByRole("heading", {
    name: "Chapters",
    level: 2,
  });
  await expect(title).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(chapters).toBeFocused();
  await page.keyboard.press("End");
  await expect(deliverRow(page, "Clips")).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(
    bench(page).getByRole("heading", { name: "Clips", level: 2 }),
  ).toBeFocused();
  await page.keyboard.press("ArrowLeft");
  await expect(deliverRow(page, "Clips")).toBeFocused();
  await expect(
    rail(page).locator('[data-row-control][tabindex="0"]'),
  ).toHaveCount(1);
});

test("the open output is remembered on this device across a reload", async ({
  page,
}) => {
  await openProject(page, e2eProjectPath, { stage: "deliver" });
  await openDeliverOutput(page, "Show notes and feed");
  await expect(
    page.getByRole("region", { name: "Show notes and feed" }),
  ).toBeVisible();
  await reloadProject(page);
  await goToStage(page, "deliver");
  await expect(deliverRow(page, "Show notes and feed")).toHaveAttribute(
    "aria-current",
    "true",
  );
  await expect(
    page.getByRole("region", { name: "Show notes and feed" }),
  ).toBeVisible();
});

test("the rail is axe-clean with Readiness open", async ({ page }) => {
  await openProject(page, e2eProjectPath, { stage: "deliver" });
  const toggle = page.locator(".dv-readiness-toggle");
  if ((await toggle.getAttribute("aria-expanded")) !== "true")
    await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expectSurfaceAxeClean(page, ".dv-rail");
});

async function expectFocusClearOfFoot(page: Page) {
  const focused = page.locator(":focus");
  await expect(focused).toBeInViewport();
  const control = await box(focused);
  const pinned = await box(foot(page));
  const apart =
    control.y + control.height <= pinned.y + 1 ||
    control.y >= pinned.y + pinned.height - 1;
  expect(apart).toBe(true);
}

async function expectListPageFocusClear(page: Page) {
  await openProjectDialog(page, "palette");
  const search = page.getByRole("combobox", { name: "Search commands" });
  await search.fill("Export transcript");
  await search.press("Enter");
  await expect(
    page.getByRole("dialog", { name: "Commands and shortcuts" }),
  ).toBeHidden();
  await expect(bench(page).locator(":focus")).toHaveCount(1);
  await expectFocusClearOfFoot(page);
  await bench(page).getByRole("heading").first().focus();
  for (let i = 0; i < 30; i += 1) {
    await page.keyboard.press("Tab");
    if (!(await bench(page).locator(":focus").count())) break;
    await expectFocusClearOfFoot(page);
  }
}

test("a narrow stage switches to list-to-page and pins the Export dock", async ({
  page,
}) => {
  await page.setViewportSize({ width: 780, height: 700 });
  await openProject(page, e2eProjectPath, { stage: "deliver" });
  await expect(rail(page)).toBeVisible();
  await expect(bench(page)).toHaveCount(0);
  await openDeliverOutput(page, "Episode file");
  await expectListPageDockPinned(page);
  await expectNoHorizontalScroll(page);
  await expectListPageFocusClear(page);
});

test("at 200% text the stage uses list-to-page, keeps every row whole, and Export stays reachable", async ({
  page,
}) => {
  await openProject(page, e2eProjectPath, { stage: "deliver" });
  await setRootFontSize(page, 32);
  const controls = rail(page).locator("[data-row-control]");
  for (const control of await controls.all()) {
    expect(
      await control.evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
    ).toBe(true);
  }
  await openDeliverOutput(page, "Episode file");
  await expectListPageDockPinned(page);
  await expectNoHorizontalScroll(page);
  await expectListPageFocusClear(page);
});

async function setRememberedScroll(host: Locator): Promise<number> {
  await expect(host).toHaveCSS("overflow-y", "auto");
  await expect
    .poll(() => host.evaluate((el) => el.scrollHeight - el.clientHeight))
    .toBeGreaterThan(2);
  // Wait for the chosen positive position's event, not a queued initial or
  // layout-clamp scroll event. The hook records the event, not the assignment.
  const top = await host.evaluate(
    (el) =>
      new Promise<number>((resolve) => {
        const middle = Math.floor((el.scrollHeight - el.clientHeight) / 2);
        const target = middle === el.scrollTop ? middle + 1 : middle;
        const onScroll = () => {
          if (el.scrollTop !== target) return;
          el.removeEventListener("scroll", onScroll);
          resolve(el.scrollTop);
        };
        el.addEventListener("scroll", onScroll);
        el.scrollTop = target;
      }),
  );
  expect(top).toBeGreaterThan(0);
  return top;
}

test("narrow Deliver list-to-page preserves open page across stage switches", async ({
  page,
}) => {
  await page.setViewportSize({ width: 780, height: 700 });
  await openProject(page, e2eProjectPath, { stage: "deliver" });
  await openDeliverOutput(page, "Episode file");
  const sub = page.locator(".dv-page--sub");
  await expect(sub).toBeVisible();
  await goToStage(page, "edit");
  await goToStage(page, "deliver");
  await expect(sub).toBeVisible();
  await expect(bench(page).getByRole("heading", { level: 2 })).toHaveText(
    "Episode file",
  );
});

test("desktop Deliver keeps rail scroll independent from narrow list-to-page", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 700 });
  await openProject(page, e2eProjectPath, { stage: "deliver" });
  const list = page.locator(".dv-rail-list");
  await expect(bench(page)).toBeVisible();
  await expect(rail(page)).toBeVisible();
  const desktop = await setRememberedScroll(list);
  await page.setViewportSize({ width: 780, height: 700 });
  await expect(rail(page)).toBeVisible();
  await expect(bench(page)).toHaveCount(0);
  await page.setViewportSize({ width: 1280, height: 700 });
  await expect
    .poll(() => list.evaluate((el) => el.scrollTop))
    .toBeGreaterThan(desktop - 40);
  const restored = await list.evaluate((el) => el.scrollTop);
  expect(Math.abs(restored - desktop)).toBeLessThanOrEqual(40);
  await goToStage(page, "edit");
  await goToStage(page, "deliver");
  await expect.poll(() => list.evaluate((el) => el.scrollTop)).toBe(restored);
});
