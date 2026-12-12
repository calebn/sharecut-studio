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

async function expectStacked(page: Page) {
  const wide = page.locator(".dv-wide");
  const list = page.locator(".dv-rail-list");
  await expect(foot(page)).toHaveCSS("position", "sticky");
  const listBox = await box(list);
  const benchBox = await box(bench(page));
  expect(benchBox.y).toBeGreaterThanOrEqual(listBox.y + listBox.height - 1);
  expect(Math.abs(benchBox.x - listBox.x)).toBeLessThanOrEqual(1);
  const scroller = await box(wide);
  for (const end of ["top", "bottom"] as const) {
    await wide.evaluate((el, to) => {
      el.scrollTop = to === "top" ? 0 : el.scrollHeight;
    }, end);
    await expect
      .poll(async () => {
        const pinned = await box(foot(page));
        return Math.abs(
          pinned.y + pinned.height - (scroller.y + scroller.height),
        );
      })
      .toBeLessThanOrEqual(1);
    await expect(
      foot(page).getByRole("button", { name: "Export", exact: true }),
    ).toBeInViewport({ ratio: 1 });
  }
  expect(await wide.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(
    true,
  );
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

async function expectStackedFocusClear(page: Page) {
  await openProjectDialog(page, "palette");
  const search = page.getByRole("combobox", { name: "Search commands" });
  await search.fill("Export transcript");
  await search.press("Enter");
  await expect(
    page.getByRole("dialog", { name: "Commands and shortcuts" }),
  ).toBeHidden();
  await expect(bench(page).locator(":focus")).toHaveCount(1);
  await expectFocusClearOfFoot(page);
  await page.locator(".dv-bench").getByRole("heading").first().focus();
  for (let i = 0; i < 30; i += 1) {
    await page.keyboard.press("Tab");
    if (!(await bench(page).locator(":focus").count())) break;
    await expectFocusClearOfFoot(page);
  }
}

test("a narrow stage stacks the rail above the bench and pins the Export foot", async ({
  page,
}) => {
  await page.setViewportSize({ width: 780, height: 700 });
  await openProject(page, e2eProjectPath, { stage: "deliver" });
  await openDeliverOutput(page, "Episode file");
  await expectStacked(page);
  await expectNoHorizontalScroll(page);
  await expectStackedFocusClear(page);
});

test("at 200% text the rail stacks, keeps every row whole, and Export stays reachable", async ({
  page,
}) => {
  await openProject(page, e2eProjectPath, { stage: "deliver" });
  await setRootFontSize(page, 32);
  await openDeliverOutput(page, "Episode file");
  await expectStacked(page);
  await expectNoHorizontalScroll(page);
  await expectStackedFocusClear(page);
  const controls = rail(page).locator("[data-row-control]");
  for (const control of await controls.all()) {
    expect(
      await control.evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
    ).toBe(true);
  }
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

test("stacked Deliver remembers its scroll position across stage switches", async ({
  page,
}) => {
  await page.setViewportSize({ width: 780, height: 700 });
  await openProject(page, e2eProjectPath, { stage: "deliver" });
  const wide = page.locator(".dv-wide");
  await expect(bench(page)).toBeVisible();
  await expect(rail(page)).toBeVisible();
  const before = await setRememberedScroll(wide);
  await goToStage(page, "edit");
  await goToStage(page, "deliver");
  await expect.poll(() => wide.evaluate((el) => el.scrollTop)).toBe(before);
});

test("stacked and desktop Deliver retain independent positions on layout changes", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 700 });
  await openProject(page, e2eProjectPath, { stage: "deliver" });
  const list = page.locator(".dv-rail-list");
  await expect(bench(page)).toBeVisible();
  await expect(rail(page)).toBeVisible();
  const desktop = await setRememberedScroll(list);
  await page.setViewportSize({ width: 780, height: 700 });
  const wide = page.locator(".dv-wide");
  const stacked = await setRememberedScroll(wide);
  await page.setViewportSize({ width: 1280, height: 700 });
  await expect.poll(() => list.evaluate((el) => el.scrollTop)).toBe(desktop);
  await goToStage(page, "edit");
  await goToStage(page, "deliver");
  await expect.poll(() => list.evaluate((el) => el.scrollTop)).toBe(desktop);
  await page.setViewportSize({ width: 780, height: 700 });
  await expect.poll(() => wide.evaluate((el) => el.scrollTop)).toBe(stacked);
  await goToStage(page, "edit");
  await goToStage(page, "deliver");
  await expect.poll(() => wide.evaluate((el) => el.scrollTop)).toBe(stacked);
});
