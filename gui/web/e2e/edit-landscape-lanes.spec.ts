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

async function expectNothingBehindPlayer(page: Page) {
  const player = await page.locator(".stage-frame-player").boundingBox();
  expect(player).not.toBeNull();
  for (const selector of [".edit-timeline-col", ".edit-script"]) {
    const box = await page.locator(selector).boundingBox();
    if (box) {
      expect(box.y + box.height, selector).toBeLessThanOrEqual(player!.y + 0.5);
    }
  }
}

async function openShort(
  page: Page,
  size: { width: number; height: number },
  px: number,
  check: () => Promise<void>,
) {
  await page.setViewportSize(size);
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await setRootFontSize(page, px);
    await expect(page.locator("html")).toHaveAttribute("data-frame-short", "");
    await check();
  });
}

test("852x269 shrinks the lanes so both are whole, with 44 px clips", async ({
  page,
}) => {
  await openShort(page, { width: 852, height: 269 }, 16, async () => {
    await expectEveryLaneWhole(page);
    const rowHeight = (await page.locator(".lane-row").first().boundingBox())!
      .height;
    expect(rowHeight).toBeLessThan(72);
    await expect(page.locator(".lane-row .sys-lane")).toHaveCount(2);
    for (const lane of await page.locator(".lane-row .sys-lane").all()) {
      expect((await lane.boundingBox())!.height).toBe(rowHeight);
    }
    for (const clip of await page.locator(".lane-row .clip-block").all()) {
      expect((await clip.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    }
    await expectNothingBehindPlayer(page);
    await expect(page.locator(".edit-script")).toBeHidden();
    await page.screenshot({ path: test.info().outputPath("852x269.png") });
    await page.setViewportSize({ width: 844, height: 390 });
    await expect(page.locator(".edit-script-body")).toBeVisible();
    await page.setViewportSize({ width: 852, height: 269 });
    await expect(page.locator(".edit-script")).toBeHidden();
    await expectEveryLaneWhole(page);
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: /^Tools/ }).click();
    await page.getByRole("button", { name: /Script focus/ }).click();
    await page.keyboard.press("Escape");
    await expect(page.locator(".edit-script-body")).toBeVisible();
    await expectNothingBehindPlayer(page);
  });
});

test("852x269 at 150% text keeps the floor, and the lanes scroll", async ({
  page,
}) => {
  await openShort(page, { width: 852, height: 269 }, 24, async () => {
    await expect
      .poll(
        async () =>
          (await page.locator(".lane-row").first().boundingBox())!.height,
      )
      .toBe(78);
    await expectNothingBehindPlayer(page);
  });
});

for (const px of [16, 24]) {
  test(`914x331 keeps every lane whole at a ${px} px root`, async ({
    page,
  }) => {
    await openShort(page, { width: 914, height: 331 }, px, async () => {
      await expectEveryLaneWhole(page);
      await expectNothingBehindPlayer(page);
    });
  });
}

test("914x331 gives the Script the room left under the whole lanes", async ({
  page,
}) => {
  await openShort(page, { width: 914, height: 331 }, 16, async () => {
    await expectEveryLaneWhole(page);
    await expect(page.locator(".edit-script")).toBeVisible();
    await expect
      .poll(async () =>
        Math.round(
          (await page.locator(".edit-script").boundingBox())?.height ?? 0,
        ),
      )
      .toBeGreaterThanOrEqual(44);
    await expectNothingBehindPlayer(page);
    await page.keyboard.press("Escape");
    const tools = page.getByRole("button", { name: /^Tools/ });
    const toggle = page.getByRole("button", { name: "Show or hide Script" });
    await tools.click();
    await toggle.click();
    await expect(page.locator(".edit-script")).toBeHidden();
    await toggle.click();
    await expect(page.locator(".edit-script")).toBeVisible();
  });
});

for (const height of [288, 300]) {
  test(`914x${height} has no room for the Script toolbar, so it is hidden`, async ({
    page,
  }) => {
    await openShort(page, { width: 914, height }, 16, async () => {
      await expectEveryLaneWhole(page);
      await expect(page.locator(".edit-script")).toBeHidden();
      await expectNothingBehindPlayer(page);
    });
  });
}
