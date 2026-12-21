import {
  devices,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import { expectPageAxeClean } from "../e2e/axe";
import { openHostProject } from "../e2e/overlayReachability";
import { ownsStudioAxe } from "../e2e/studioAxeOwnership";
import {
  enableVideoCapabilityAndStubApi,
  STUDIO_CAMERAS,
  TINY_PNG,
} from "./videoStudioFixtures";

// Borrow phone viewport and touch traits without overriding each project's pinned engine.
const { defaultBrowserType: _phoneEngine, ...phone } = devices["iPhone 13"];

const SUBPIXEL_TOLERANCE = 1;

async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  const dims = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(dims.scrollWidth).toBeLessThanOrEqual(
    dims.clientWidth + SUBPIXEL_TOLERANCE,
  );
}

async function expectImageRecoveredOnSameUrl(
  container: Locator,
  stillUrls: readonly string[],
  triggerRefresh: () => Promise<void>,
): Promise<void> {
  const img = container.locator("img.video-monitor-media");
  await expect.poll(() => stillUrls.length).toBeGreaterThanOrEqual(1);
  await expect(img).toHaveCount(0);
  const failedPathname = stillUrls[0];

  await triggerRefresh();

  await expect(img).toHaveCount(1);
  await expect
    .poll(() =>
      img.evaluate(
        (el) =>
          el instanceof HTMLImageElement && el.complete && el.naturalWidth > 0,
      ),
    )
    .toBe(true);
  expect(stillUrls.at(-1)).toBe(failedPathname);
}

test.describe("video workspace emptyFallback, reframe retry, and slot reload compat (Chromium & WebKit)", () => {
  test("shows zero-camera fallback with Open Cameras on Reframe, Overlays, and Export tabs and switches to Cameras on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    await enableVideoCapabilityAndStubApi(page);
    await page.route(
      (url) =>
        url.pathname === "/api/video/cameras" ||
        url.pathname === "/api/video/overlays" ||
        url.pathname === "/api/video/export/readiness",
      async (route) => {
        const pathname = new URL(route.request().url()).pathname;
        const body =
          pathname === "/api/video/cameras"
            ? { visible: false, cameras: [] }
            : pathname === "/api/video/overlays"
              ? { visible: false, overlays: [], total_count: 0 }
              : { visible: false };
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(body),
        });
      },
    );

    await openHostProject(page);
    await page.getByRole("button", { name: "Video", exact: true }).click();

    const dialog = page.getByRole("dialog", { name: "Video studio" });
    await expect(dialog).toBeVisible();

    for (const tabName of ["Reframe", "Overlays"] as const) {
      await dialog.getByRole("tab", { name: tabName, exact: true }).click();
      await expect(dialog.getByText("No video cameras yet")).toBeVisible();
      await expect(
        dialog.getByRole("button", { name: "Open Cameras", exact: true }),
      ).toBeVisible();
      await expectNoHorizontalOverflow(page);
      if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
        await expectPageAxeClean(page);
      }
    }

    await dialog.getByRole("tab", { name: "Export", exact: true }).click();
    await expect(dialog.getByText("No video cameras yet")).toBeVisible();
    const openCamerasBtn = dialog.getByRole("button", {
      name: "Open Cameras",
      exact: true,
    });
    await expect(openCamerasBtn).toBeVisible();
    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }

    await openCamerasBtn.click();
    await expect(
      dialog.getByRole("tab", { name: "Cameras", exact: true }),
    ).toHaveAttribute("aria-selected", "true");
    await expect(
      dialog.getByRole("region", { name: "Video cameras" }),
    ).toBeVisible();
    await expectNoHorizontalOverflow(page);
    expect(pageErrors).toEqual([]);
  });

  test("recovers VideoReframePanel via Retry after initial cameras failure and updates cameras via toolbar Refresh on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    await enableVideoCapabilityAndStubApi(page);

    let phase: "fail" | "first" | "updated" = "fail";
    let camerasCalls = 0;
    await page.route(
      (url) => url.pathname === "/api/video/cameras",
      async (route) => {
        camerasCalls += 1;
        if (phase === "fail") {
          await route.fulfill({
            status: 500,
            contentType: "application/json",
            body: JSON.stringify({
              detail: "Reframe camera inventory temporarily unavailable.",
            }),
          });
          return;
        }
        if (phase === "first") {
          await route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({
              visible: true,
              cameras: [STUDIO_CAMERAS[0]],
            }),
          });
          return;
        }
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            visible: true,
            cameras: [
              {
                ...STUDIO_CAMERAS[0],
                label: "Updated Reframe Cam",
                framing_default: {
                  aspect: "1:1",
                  cx: 0.4,
                  cy: 0.6,
                  zoom: 1.5,
                },
              },
            ],
          }),
        });
      },
    );

    await openHostProject(page);
    await page.getByRole("button", { name: "Video", exact: true }).click();

    const dialog = page.getByRole("dialog", { name: "Video studio" });
    await expect(dialog).toBeVisible();
    await dialog.getByRole("tab", { name: "Reframe", exact: true }).click();

    const reframe = dialog.getByRole("region", {
      name: "Video reframe and captions",
    });
    await expect(reframe).toBeVisible();
    await expect(
      reframe.getByText("Reframe camera inventory temporarily unavailable."),
    ).toBeVisible();
    const retryBtn = reframe.getByRole("button", {
      name: "Retry",
      exact: true,
    });
    await expect(retryBtn).toBeVisible();

    phase = "first";
    await retryBtn.click();

    await expect(
      reframe.getByRole("button", { name: "Host camera", exact: true }),
    ).toBeVisible();
    const refreshBtn = reframe.getByRole("button", {
      name: "Refresh",
      exact: true,
    });
    await expect(refreshBtn).toBeEnabled();
    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }

    phase = "updated";
    await refreshBtn.click();

    await expect(
      reframe.getByRole("button", {
        name: "Updated Reframe Cam",
        exact: true,
      }),
    ).toBeVisible();
    expect(camerasCalls).toBeGreaterThanOrEqual(3);
    await expectNoHorizontalOverflow(page);
    expect(pageErrors).toEqual([]);
  });

  test("recovers failed VideoMonitor slot still image on the exact same URL via toolbar Refresh on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    await enableVideoCapabilityAndStubApi(page);

    let failStill = true;
    const stillUrls: string[] = [];
    await page.route(
      (url) =>
        url.pathname.startsWith("/api/video/assets/") &&
        url.pathname.endsWith(".jpg"),
      async (route) => {
        stillUrls.push(new URL(route.request().url()).pathname);
        if (failStill) {
          await route.fulfill({ status: 500, body: "Transient still error" });
          return;
        }
        await route.fulfill({
          status: 200,
          contentType: "image/png",
          body: TINY_PNG,
        });
      },
    );

    await openHostProject(page);
    await page.getByRole("button", { name: "Video", exact: true }).click();

    const dialog = page.getByRole("dialog", { name: "Video studio" });
    const monitor = dialog.getByRole("region", { name: "Video monitor" });
    await expect(monitor).toBeVisible();
    await expect(
      monitor.getByRole("region", { name: "Compositor viewport" }),
    ).toBeVisible();

    await expectImageRecoveredOnSameUrl(monitor, stillUrls, async () => {
      failStill = false;
      await monitor
        .getByRole("button", { name: "Refresh", exact: true })
        .click();
    });

    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }
    await expectNoHorizontalOverflow(page);
    expect(pageErrors).toEqual([]);
  });

  test.describe("phone", () => {
    test.use(phone);

    test("recovers failed PhoneVideoControls preview still image on the exact same URL via Refresh cameras on Chromium and WebKit", async ({
      page,
      browserName,
    }) => {
      const pageErrors: Error[] = [];
      page.on("pageerror", (error) => pageErrors.push(error));

      await enableVideoCapabilityAndStubApi(page);

      let failStill = true;
      const stillUrls: string[] = [];
      await page.route(
        (url) =>
          url.pathname.startsWith("/api/video/assets/") &&
          url.pathname.endsWith(".jpg"),
        async (route) => {
          stillUrls.push(new URL(route.request().url()).pathname);
          if (failStill) {
            await route.fulfill({ status: 500, body: "Transient still error" });
            return;
          }
          await route.fulfill({
            status: 200,
            contentType: "image/png",
            body: TINY_PNG,
          });
        },
      );

      await openHostProject(page);
      await page.getByRole("button", { name: "Video", exact: true }).click();

      const dialog = page.getByRole("dialog", { name: "Video studio" });
      await expect(dialog).toBeVisible();
      const controls = dialog.getByRole("region", {
        name: "Phone video controls",
      });
      await expect(controls).toBeVisible();
      const preview = controls.getByRole("region", {
        name: "Phone video preview",
      });
      await expect(preview).toBeVisible();

      await expectImageRecoveredOnSameUrl(preview, stillUrls, async () => {
        failStill = false;
        await controls
          .getByRole("button", { name: "Refresh cameras", exact: true })
          .click();
      });

      if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
        await expectPageAxeClean(page);
      }
      await expectNoHorizontalOverflow(page);
      expect(pageErrors).toEqual([]);
    });
  });
});
