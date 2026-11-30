import { expect, type Locator, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { settleSheet } from "./sheetSettle";
import { openProject } from "./stageNav";

const TOUCH_MIN = 44;
const WIDTHS = [
  { name: "320", width: 320, height: 640 },
  { name: "390", width: 390, height: 844 },
  { name: "820", width: 820, height: 1180 },
] as const;

async function openAdvanced(page: Page): Promise<Locator> {
  await openProject(page, e2eProjectPath, { stage: "prepare" });
  await page.getByRole("button", { name: /^Advanced/ }).click();
  const sheet = page.getByRole("dialog", { name: "Advanced steps" });
  await expect(sheet).toBeVisible();
  const expand = sheet.getByRole("button", { name: /^Expand to / });
  for (let step = 0; step < 3; step++) {
    if (!(await expand.first().isVisible())) break;
    await expand.first().click();
    await expect(
      sheet.getByRole("button", { name: /^Collapse to / }),
    ).toBeVisible();
  }
  await settleSheet(sheet);
  await expect(sheet.getByRole("switch").first()).toBeVisible();
  return sheet;
}

async function isCoarse(page: Page): Promise<boolean> {
  return page.evaluate(() => matchMedia("(pointer: coarse)").matches);
}

type Box = { x: number; y: number; width: number; height: number };

async function box(locator: Locator): Promise<Box> {
  await locator.evaluate((el) => el.scrollIntoView({ block: "center" }));
  let last = "";
  await expect
    .poll(async () => {
      const current = JSON.stringify(await locator.boundingBox());
      const settled = current === last;
      last = current;
      return settled;
    })
    .toBe(true);
  const found = await locator.boundingBox();
  if (!found) throw new Error("no bounding box");
  return found;
}

async function hitTargets(
  page: Page,
  points: [number, number][],
): Promise<string[]> {
  return page.evaluate((pts) => {
    return pts.map(([x, y]) => {
      const el = document.elementFromPoint(x, y);
      if (!el) return "none";
      if (el.closest("input.sys-adv-switch")) return "switch";
      if (el.closest("button.sys-adv-open")) return "open";
      if (el.closest("button")) return "button";
      if (el.closest("li.sys-adv-row")) return "row";
      return "other";
    });
  }, points);
}

for (const size of WIDTHS) {
  test.describe(`Advanced steps touch targets at ${size.name}`, () => {
    test.use({
      hasTouch: true,
      isMobile: true,
      viewport: { width: size.width, height: size.height },
    });

    test("each switch has a 44 by 44 tap area that hits the switch at every corner", async ({
      page,
    }) => {
      const sheet = await openAdvanced(page);
      expect(await isCoarse(page)).toBe(true);
      const switches = sheet.getByRole("switch");
      const count = await switches.count();
      expect(count).toBeGreaterThanOrEqual(1);
      for (let i = 0; i < count; i++) {
        const sw = switches.nth(i);
        const r = await box(sw);
        expect(r.width).toBeCloseTo(36, 1);
        expect(r.height).toBeCloseTo(20, 1);
        const after = await sw.evaluate((el) => {
          const style = getComputedStyle(el, "::after");
          return {
            width: Number.parseFloat(style.width),
            height: Number.parseFloat(style.height),
          };
        });
        expect(after.width).toBeCloseTo(TOUCH_MIN, 1);
        expect(after.height).toBeCloseTo(TOUCH_MIN, 1);
        const cx = r.x + r.width / 2;
        const cy = r.y + r.height / 2;
        const edge = TOUCH_MIN / 2 - 0.5;
        const hits = await hitTargets(page, [
          [cx - edge, cy - edge],
          [cx + edge, cy - edge],
          [cx - edge, cy + edge],
          [cx + edge, cy + edge],
        ]);
        expect(
          hits,
          `${await sw.getAttribute("aria-label")} at ${cx},${cy} viewport ${page.viewportSize()?.height}`,
        ).toEqual(["switch", "switch", "switch", "switch"]);
      }
    });

    test("the tap area stops short of the details and More buttons", async ({
      page,
    }) => {
      const sheet = await openAdvanced(page);
      const rows = sheet.locator("li.sys-adv-row");
      const count = await rows.count();
      let checked = 0;
      for (let i = 0; i < count; i++) {
        const row = rows.nth(i);
        const sw = row.getByRole("switch");
        if ((await sw.count()) === 0) continue;
        checked++;
        const r = await box(sw);
        const open = await box(row.locator("button.sys-adv-open"));
        const more = await box(row.getByRole("button", { name: /^More for / }));
        const cx = r.x + r.width / 2;
        const cy = r.y + r.height / 2;
        expect(cx - TOUCH_MIN / 2).toBeGreaterThanOrEqual(open.x + open.width);
        expect(cx + TOUCH_MIN / 2).toBeLessThanOrEqual(more.x);
        const [insideLeft, insideRight, outsideLeft, outsideRight] =
          await hitTargets(page, [
            [cx - TOUCH_MIN / 2 + 0.5, cy],
            [cx + TOUCH_MIN / 2 - 0.5, cy],
            [cx - TOUCH_MIN / 2 - 1.5, cy],
            [cx + TOUCH_MIN / 2 + 1.5, cy],
          ]);
        expect(insideLeft).toBe("switch");
        expect(insideRight).toBe("switch");
        expect(outsideLeft).not.toBe("switch");
        expect(outsideRight).not.toBe("switch");
      }
      expect(checked).toBeGreaterThanOrEqual(1);
    });

    test("a touch tap on any corner of the tap area toggles the switch and leaves the list", async ({
      page,
    }) => {
      const sheet = await openAdvanced(page);
      const switches = sheet.getByRole("switch");
      const count = await switches.count();
      for (let i = 0; i < count; i++) {
        const sw = switches.nth(i);
        const r = await box(sw);
        const cx = r.x + r.width / 2;
        const cy = r.y + r.height / 2;
        const edge = TOUCH_MIN / 2 - 0.5;
        const corners: [number, number][] = [
          [cx - edge, cy - edge],
          [cx + edge, cy - edge],
          [cx - edge, cy + edge],
          [cx + edge, cy + edge],
        ];
        const retoggles =
          (await sw.getAttribute("aria-label")) !== "Apply sound actions";
        for (const [x, y] of retoggles ? corners : corners.slice(0, 1)) {
          const before = await sw.isChecked();
          await page.touchscreen.tap(x, y);
          await expect(sw).toHaveJSProperty("checked", !before);
          await expect(
            page.getByRole("button", { name: "Back to steps" }),
          ).toHaveCount(0);
        }
      }
    });

    test("the Language field is at least 44 tall and opens on touch", async ({
      page,
    }) => {
      const sheet = await openAdvanced(page);
      expect(await isCoarse(page)).toBe(true);
      await sheet
        .locator("button.sys-adv-open", { hasText: "Transcribe" })
        .first()
        .tap();
      const language = sheet.getByRole("combobox").first();
      await expect(language).toBeVisible();
      const r = await box(language);
      expect(r.height).toBeGreaterThanOrEqual(TOUCH_MIN - 0.01);
      await page.touchscreen.tap(r.x + r.width / 2, r.y + 2);
      await expect(language).toHaveAttribute("aria-expanded", "true");
      const option = page.getByRole("option").first();
      await expect(option).toBeVisible();
      const o = await box(option);
      expect(o.height).toBeGreaterThanOrEqual(TOUCH_MIN - 0.01);
    });
  });
}

test.describe("Advanced steps touch targets in a right-to-left page", () => {
  test.use({
    hasTouch: true,
    isMobile: true,
    viewport: { width: 390, height: 844 },
  });

  test("the tap area stays centred on the switch", async ({ page }) => {
    const sheet = await openAdvanced(page);
    await page.evaluate(() => {
      document.documentElement.dir = "rtl";
    });
    const switches = sheet.getByRole("switch");
    const count = await switches.count();
    for (let i = 0; i < count; i++) {
      const r = await box(switches.nth(i));
      const cx = r.x + r.width / 2;
      const cy = r.y + r.height / 2;
      const edge = TOUCH_MIN / 2 - 0.5;
      const hits = await hitTargets(page, [
        [cx - edge, cy - edge],
        [cx + edge, cy - edge],
        [cx - edge, cy + edge],
        [cx + edge, cy + edge],
      ]);
      expect(hits).toEqual(["switch", "switch", "switch", "switch"]);
    }
  });
});

test.describe("Advanced steps on a fine pointer", () => {
  test.use({ viewport: { width: 1280, height: 900 } });

  test("the switch has no extra tap area and the Language field keeps its height", async ({
    page,
  }) => {
    const sheet = await openAdvanced(page);
    expect(await isCoarse(page)).toBe(false);
    const sw = sheet.getByRole("switch").first();
    const content = await sw.evaluate(
      (el) => getComputedStyle(el, "::after").content,
    );
    expect(content).toBe("none");
    await sheet
      .locator("button.sys-adv-open", { hasText: "Transcribe" })
      .first()
      .click();
    const language = sheet.getByRole("combobox").first();
    await expect(language).toBeVisible();
    const r = await box(language);
    expect(r.height).toBeCloseTo(32, 1);
  });
});
