import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "../e2e/axe";
import { openHostProject } from "../e2e/overlayReachability";
import { type BrowserName, ownsStudioAxe } from "../e2e/studioAxeOwnership";
import {
  DEFAULT_STUDIO_PROGRAM,
  enableVideoCapabilityAndStubApi,
  STUDIO_CAMERAS,
} from "./videoStudioFixtures";

const SUBPIXEL_TOLERANCE = 1;
const MIN_TOUCH_PX = 43.5;
const MIN_ANGLE_TILE_WIDTH_PX = 55.5;
const LONG_SPACED_CAMERA =
  "Main Host 4K Overhead Sony FX30 Wide Angle Camera (Channel 1)";
const LONG_UNBROKEN_CAMERA =
  "GuestCamera_Unbroken48CharacterChannelFilename01Label";

async function stubLongNameCameras(page: Page): Promise<void> {
  await enableVideoCapabilityAndStubApi(page, {
    programVideo: {
      ...DEFAULT_STUDIO_PROGRAM,
      cameras: [
        { ...DEFAULT_STUDIO_PROGRAM.cameras[0], label: LONG_SPACED_CAMERA },
        { ...DEFAULT_STUDIO_PROGRAM.cameras[1], label: LONG_UNBROKEN_CAMERA },
      ],
    },
  });
  await page.route(
    (url) => url.pathname === "/api/video/cameras",
    async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          visible: true,
          cameras: [
            { ...STUDIO_CAMERAS[0], label: LONG_SPACED_CAMERA },
            { ...STUDIO_CAMERAS[1], label: LONG_UNBROKEN_CAMERA },
          ],
        }),
      });
    },
  );
}

async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  const dims = await page.evaluate(() => {
    const targets = [
      {
        name: "documentElement",
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
      },
    ];
    const sheetScroll =
      document.querySelector<HTMLElement>(".sys-sheet-scroll");
    if (sheetScroll) {
      targets.push({
        name: "sys-sheet-scroll",
        scrollWidth: sheetScroll.scrollWidth,
        clientWidth: sheetScroll.clientWidth,
      });
    }
    return targets;
  });
  for (const dim of dims) {
    expect(
      dim.scrollWidth,
      `${dim.name} scrollWidth <= clientWidth`,
    ).toBeLessThanOrEqual(dim.clientWidth + SUBPIXEL_TOLERANCE);
  }
}

async function expectSlotTopContained(slot: Locator): Promise<void> {
  const slotBox = await slot.boundingBox();
  expect(slotBox).not.toBeNull();
  const scrollOverflow = await slot.evaluate((el) => ({
    scrollWidth: el.scrollWidth,
    clientWidth: el.clientWidth,
    scrollHeight: el.scrollHeight,
    clientHeight: el.clientHeight,
  }));
  expect(scrollOverflow.scrollWidth).toBeLessThanOrEqual(
    scrollOverflow.clientWidth + SUBPIXEL_TOLERANCE,
  );
  expect(scrollOverflow.scrollHeight).toBeLessThanOrEqual(
    scrollOverflow.clientHeight + SUBPIXEL_TOLERANCE,
  );
  const slotPill = slot.locator(".video-monitor-slot-top > .pill");
  await expect(slotPill).toBeVisible();
  const pillBox = await slotPill.boundingBox();
  expect(pillBox).not.toBeNull();
  expect(pillBox!.x).toBeGreaterThanOrEqual(slotBox!.x - SUBPIXEL_TOLERANCE);
  expect(pillBox!.y).toBeGreaterThanOrEqual(slotBox!.y - SUBPIXEL_TOLERANCE);
  expect(pillBox!.x + pillBox!.width).toBeLessThanOrEqual(
    slotBox!.x + slotBox!.width + SUBPIXEL_TOLERANCE,
  );
  expect(pillBox!.y + pillBox!.height).toBeLessThanOrEqual(
    slotBox!.y + slotBox!.height + SUBPIXEL_TOLERANCE,
  );
}

async function expectLongNamePhoneStudioClean(
  page: Page,
  browserName: BrowserName,
  viewportWidth: number,
): Promise<void> {
  const pageErrors: Error[] = [];
  page.on("pageerror", (error) => pageErrors.push(error));

  await stubLongNameCameras(page);
  await openHostProject(page);
  await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
  });

  await page.getByRole("button", { name: "Video", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Video studio" });
  await expect(dialog).toBeVisible();
  const panel = dialog.getByRole("region", { name: "Phone video controls" });
  await expect(panel).toBeVisible();

  await expect(
    panel.locator(".phone-video-angle-tile", { hasText: LONG_SPACED_CAMERA }),
  ).toBeVisible();
  const unbrokenTile = panel.locator(".phone-video-angle-tile", {
    hasText: LONG_UNBROKEN_CAMERA,
  });
  await expect(unbrokenTile).toBeVisible();
  await unbrokenTile.click();
  await expectNoHorizontalOverflow(page);

  const reviewBtn = dialog.getByRole("button", { name: /Review switches/i });
  if ((await reviewBtn.count()) > 0) {
    await reviewBtn.first().click();
    await expectNoHorizontalOverflow(page);
  }

  await dialog.getByRole("radio", { name: "Mini", exact: true }).click();
  const preview = panel.getByRole("region", { name: "Phone video preview" });
  await expect(preview).toBeVisible();
  const pill = preview.locator(".phone-video-preview-overlay .pill");
  await expect(pill).toBeVisible();
  const pillBox = await pill.boundingBox();
  expect(pillBox).not.toBeNull();
  expect(pillBox!.x + pillBox!.width).toBeLessThanOrEqual(
    viewportWidth + SUBPIXEL_TOLERANCE,
  );

  await expectTapTargetsMin(panel);
  await expectNoHorizontalOverflow(page);

  await dialog.getByRole("radio", { name: "Workspace", exact: true }).click();
  const monitor = dialog.getByRole("region", { name: "Video monitor" });
  await expect(monitor).toBeVisible();

  const programSlot = monitor.locator(".video-monitor-slot").first();
  await expect(programSlot).toBeVisible();
  await expectSlotTopContained(programSlot);
  const slotLabelBox = await programSlot
    .locator(".video-monitor-slot-label")
    .boundingBox();
  expect(slotLabelBox).not.toBeNull();
  expect(slotLabelBox!.width).toBeGreaterThanOrEqual(20);

  const layoutGroup = monitor.getByRole("group", { name: "Monitor layout" });
  await layoutGroup
    .getByRole("button", { name: "Single", exact: true })
    .click();
  const singleSlot = monitor.locator(".video-monitor-slot").first();
  await expect(singleSlot).toBeVisible();
  await expectSlotTopContained(singleSlot);
  const camSelect = singleSlot.locator(".video-monitor-cam-select");
  await expect(camSelect).toBeVisible();
  const singleSlotBox = await singleSlot.boundingBox();
  const camSelectBox = await camSelect.boundingBox();
  expect(singleSlotBox).not.toBeNull();
  expect(camSelectBox).not.toBeNull();
  expect(camSelectBox!.height).toBeGreaterThanOrEqual(MIN_TOUCH_PX);
  expect(camSelectBox!.x + camSelectBox!.width).toBeLessThanOrEqual(
    singleSlotBox!.x + singleSlotBox!.width + SUBPIXEL_TOLERANCE,
  );
  expect(camSelectBox!.y + camSelectBox!.height).toBeLessThanOrEqual(
    singleSlotBox!.y + singleSlotBox!.height + SUBPIXEL_TOLERANCE,
  );

  await layoutGroup.getByRole("button", { name: "Split", exact: true }).click();
  const splitSlot = monitor.locator(".video-monitor-slot").first();
  await expect(splitSlot).toBeVisible();
  await expectSlotTopContained(splitSlot);

  await layoutGroup
    .getByRole("button", { name: "Program", exact: true })
    .click();
  await expectTapTargetsMin(monitor);
  await expectNoHorizontalOverflow(page);
  if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
    await expectPageAxeClean(page);
  }
  expect(pageErrors).toEqual([]);
}

async function expectTapTargetsMin(panel: Locator): Promise<void> {
  const buttons = panel.locator("button:visible");
  const count = await buttons.count();
  expect(count).toBeGreaterThan(0);
  for (let i = 0; i < count; i += 1) {
    const button = buttons.nth(i);
    const box = await button.boundingBox();
    expect(box).not.toBeNull();
    expect(box!.height).toBeGreaterThanOrEqual(MIN_TOUCH_PX);
    const isAngleTile = await button.evaluate((el) =>
      el.classList.contains("phone-video-angle-tile"),
    );
    if (isAngleTile) {
      expect(box!.width).toBeGreaterThanOrEqual(MIN_ANGLE_TILE_WIDTH_PX);
    } else {
      expect(box!.width).toBeGreaterThanOrEqual(MIN_TOUCH_PX);
    }
  }
}

async function openPhoneVideoControls(page: Page): Promise<{
  readonly dialog: Locator;
  readonly panel: Locator;
}> {
  await enableVideoCapabilityAndStubApi(page);
  await openHostProject(page);
  await page.getByRole("button", { name: "Video", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Video studio" });
  await expect(dialog).toBeVisible();
  const panel = dialog.getByRole("region", { name: "Phone video controls" });
  await expect(panel).toBeVisible();
  return { dialog, panel };
}

test.describe("PhoneVideoControls ergonomics compat (Chromium & WebKit)", () => {
  test.describe("320x568 narrow phone", () => {
    test.use({
      viewport: { width: 320, height: 568 },
      hasTouch: true,
      isMobile: true,
    });

    test("renders PhoneVideoControls cleanly at 320x568 with 44px tap targets, 56x44 angle tiles, and axe clean on Chromium and WebKit", async ({
      page,
      browserName,
    }) => {
      const pageErrors: Error[] = [];
      page.on("pageerror", (error) => pageErrors.push(error));

      const { dialog, panel } = await openPhoneVideoControls(page);
      const preview = panel.getByRole("region", {
        name: "Phone video preview",
      });

      await dialog.getByRole("radio", { name: "Off", exact: true }).click();
      await expect(preview).toHaveCount(0);

      await dialog.getByRole("radio", { name: "Mini", exact: true }).click();
      await expect(preview).toBeVisible();
      await expect(preview).toHaveAttribute("data-size", "mini");
      const stage = preview.locator(".phone-video-preview-stage");
      const mini = await stage.boundingBox();

      await dialog.getByRole("radio", { name: "Full", exact: true }).click();
      await expect(preview).toBeVisible();
      await expect(preview).toHaveAttribute("data-size", "full");
      await expect
        .poll(async () => (await stage.boundingBox())?.height ?? 0)
        .toBeGreaterThan(mini?.height ?? Number.POSITIVE_INFINITY);

      await expectTapTargetsMin(panel);
      await expectNoHorizontalOverflow(page);
      if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
        await expectPageAxeClean(page);
      }
      expect(pageErrors).toEqual([]);
    });

    test("renders long camera names cleanly at 200% text on 320x568 narrow phone with zero overflow and 44px tap targets on Chromium and WebKit", async ({
      page,
      browserName,
    }) => {
      await expectLongNamePhoneStudioClean(page, browserName, 320);
    });
  });

  test.describe("667x375 short landscape phone", () => {
    test.use({
      viewport: { width: 667, height: 375 },
      hasTouch: true,
      isMobile: true,
    });

    test("clamps PhoneVideoControls Full preview height at 667x375 short landscape without overflow on Chromium and WebKit", async ({
      page,
      browserName,
    }) => {
      const pageErrors: Error[] = [];
      page.on("pageerror", (error) => pageErrors.push(error));

      const { dialog, panel } = await openPhoneVideoControls(page);
      await dialog.getByRole("radio", { name: "Full", exact: true }).click();

      const preview = panel.getByRole("region", {
        name: "Phone video preview",
      });
      await expect(preview).toBeVisible();
      await expect(preview).toHaveAttribute("data-size", "full");

      const stage = preview.locator(".phone-video-preview-stage");
      await expect(stage).toBeVisible();
      const stageBox = await stage.boundingBox();
      expect(stageBox).not.toBeNull();
      expect(stageBox!.width).toBeGreaterThan(0);
      expect(stageBox!.height).toBeGreaterThan(0);
      expect(stageBox!.height).toBeLessThanOrEqual(375 * 0.5);

      await expectTapTargetsMin(panel);
      await expectNoHorizontalOverflow(page);
      if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
        await expectPageAxeClean(page);
      }
      expect(pageErrors).toEqual([]);
    });
  });

  test.describe("200% text scaling on 390x844 phone", () => {
    test.use({
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
    });

    test("scales PhoneVideoControls cleanly at 200% text with zero overflow and 44px tap targets on Chromium and WebKit", async ({
      page,
      browserName,
    }) => {
      const pageErrors: Error[] = [];
      page.on("pageerror", (error) => pageErrors.push(error));

      await enableVideoCapabilityAndStubApi(page);
      await openHostProject(page);
      await page.evaluate(() => {
        document.documentElement.style.fontSize = "200%";
      });

      await page.getByRole("button", { name: "Video", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Video studio" });
      await expect(dialog).toBeVisible();
      const panel = dialog.getByRole("region", {
        name: "Phone video controls",
      });
      await expect(panel).toBeVisible();

      for (const regionName of [
        "Phone monitor layout",
        "Camera angle sheet",
        "Reframe controls",
      ]) {
        await expect(
          panel
            .getByRole("region", { name: regionName })
            .or(panel.locator(`[aria-label="${regionName}"]`)),
        ).toBeVisible();
      }

      await dialog.getByRole("radio", { name: "Mini", exact: true }).click();
      const preview = panel.getByRole("region", {
        name: "Phone video preview",
      });
      await expect(preview).toBeVisible();
      const stageBox = await preview
        .locator(".phone-video-preview-stage")
        .boundingBox();
      expect(stageBox).not.toBeNull();
      expect(stageBox!.width).toBeLessThanOrEqual(390);
      expect(stageBox!.height).toBeLessThanOrEqual(844 * 0.4);

      const angleTile = panel.locator(".phone-video-angle-tile").nth(1);
      await expect(angleTile).toBeVisible();
      await angleTile.click();

      await expectTapTargetsMin(panel);
      await expectNoHorizontalOverflow(page);
      if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
        await expectPageAxeClean(page);
      }
      expect(pageErrors).toEqual([]);
    });

    test("renders long camera names cleanly at 200% text on 390x844 across PhoneVideoControls and phone VideoMonitor with zero overflow on Chromium and WebKit", async ({
      page,
      browserName,
    }) => {
      await expectLongNamePhoneStudioClean(page, browserName, 390);
    });
  });
});
