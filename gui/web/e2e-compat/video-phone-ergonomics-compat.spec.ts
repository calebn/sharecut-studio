import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "../e2e/axe";
import { openHostProject } from "../e2e/overlayReachability";
import { ownsStudioAxe } from "../e2e/studioAxeOwnership";
import { enableVideoCapabilityAndStubApi } from "./videoStudioFixtures";

const SUBPIXEL_TOLERANCE = 1;
const MIN_TOUCH_PX = 43.5;
const MIN_ANGLE_TILE_WIDTH_PX = 55.5;

async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  const dims = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(dims.scrollWidth).toBeLessThanOrEqual(
    dims.clientWidth + SUBPIXEL_TOLERANCE,
  );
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
        "Compact reframe controls",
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
  });
});
