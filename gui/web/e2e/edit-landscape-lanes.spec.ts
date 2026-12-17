import { expect, type Locator, type Page, test } from "@playwright/test";
import { setRootFontSize } from "./rootFontSize";
import { withShareableProject } from "./shareableProject";
import { openProject } from "./stageNav";

test.use({ hasTouch: true, isMobile: true, reducedMotion: "reduce" });

async function expectInside(inner: Locator, outer: Locator) {
  const [i, o] = await Promise.all([inner.boundingBox(), outer.boundingBox()]);
  expect(i).not.toBeNull();
  expect(o).not.toBeNull();
  expect(i!.y).toBeGreaterThanOrEqual(o!.y);
  expect(i!.y + i!.height).toBeLessThanOrEqual(o!.y + o!.height + 0.5);
}

async function expectHitsItself(target: Locator) {
  const points = await target.evaluate((el) => {
    const r = el.getBoundingClientRect();
    const cy = r.y + r.height / 2;
    return [
      [r.x + r.width / 2, cy],
      [r.x + 1, cy],
      [r.x + r.width - 1, cy],
      [r.x + r.width / 2, r.y + r.height - 1],
    ];
  });
  for (const [x, y] of points) {
    const hit = await target.evaluate(
      (el, p) => document.elementFromPoint(p[0], p[1]) === el,
      [x, y],
    );
    expect(hit, `hit at ${x},${y}`).toBe(true);
  }
}

async function expectEveryLaneWhole(page: Page) {
  const viewport = page.locator(".timeline-scroll");
  const lanes = page.locator(".lane-row");
  await expect.poll(() => lanes.count()).toBeGreaterThanOrEqual(2);
  const count = await lanes.count();
  for (let i = 0; i < count; i += 1) {
    const lane = lanes.nth(i);
    await expectInside(lane, viewport);
    await expectInside(lane.locator(".clip-block").first(), viewport);
    await expectInside(page.locator(".track-column-row").nth(i), viewport);
  }
  const second = lanes.nth(1).locator(".clip-block").first();
  await second.tap();
  const trimStart = lanes.nth(1).getByRole("button", { name: "Trim start" });
  const trimEnd = lanes.nth(1).getByRole("button", { name: "Trim end" });
  await expect(trimStart).toBeVisible();
  await expectHitsItself(trimStart);
  await expectHitsItself(trimEnd);
}

for (const [label, px] of [
  ["100% text", 16],
  ["150% text", 24],
] as const) {
  test(`landscape 844x390 keeps every lane whole at ${label}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 844, height: 390 });
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await setRootFontSize(page, px);
      await expect(page.locator("html")).toHaveAttribute(
        "data-frame-short",
        "",
      );
      await expect(page.locator(".edit-workspace--stacked")).toBeVisible();
      await expectEveryLaneWhole(page);
    });
  });
}
