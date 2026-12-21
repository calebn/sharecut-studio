import { devices, expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "../e2e/axe";
import {
  openDialogFromMenu,
  openHostProject,
} from "../e2e/overlayReachability";
import { withShareableProject } from "../e2e/shareableProject";
import { createReviewShare, openGuestShare } from "../e2e/shareNavigation";
import { ownsStudioAxe } from "../e2e/studioAxeOwnership";
import { withBrowserPages } from "../e2e/twoBrowserPages";
import {
  enableVideoCapabilityAndStubApi,
  type StubOverlayEntry,
  TINY_PNG,
} from "./videoStudioFixtures";

// Borrow phone viewport and touch traits without overriding each project's pinned engine.
const { defaultBrowserType: _phoneEngine, ...phone } = devices["iPhone 13"];

const SUBPIXEL_TOLERANCE = 1;
const GB = 1024 * 1024 * 1024;
const MB = 1024 * 1024;

async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  const dims = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(dims.scrollWidth).toBeLessThanOrEqual(
    dims.clientWidth + SUBPIXEL_TOLERANCE,
  );
}

function parseJsonBody(raw: unknown): Record<string, unknown> {
  return typeof raw === "object" && raw !== null && !Array.isArray(raw)
    ? (raw as Record<string, unknown>)
    : {};
}

function storagePayload(usedGb: number, reclaimableGb: number) {
  return {
    visible: true,
    total_used_bytes: usedGb * GB,
    budget_bytes: 20 * GB,
    reclaimable_bytes: reclaimableGb * GB,
    pinned_bytes: 548 * MB,
    proxies_540p_bytes: 900 * MB,
    proxies_360p_bytes: 300 * MB,
    proxies_1080p_bytes: 600 * MB,
    sprites_bytes: 120 * MB,
    stills_bytes: 128 * MB,
    other_bytes: 0,
    volume_total_bytes: 500 * GB,
    volume_free_bytes: 200 * GB,
    over_budget: false,
    redirected_for_cloud_sync: false,
    cloud_sync_provider: null,
  };
}

test.describe("video overlays, export, review picture & storage compat (Chromium & WebKit)", () => {
  test.describe("phone", () => {
    test.use(phone);

    test("enforces single overlay row on phone viewports with Single row pill, hidden z inputs, and row-0 edit move hint on Chromium and WebKit", async ({
      page,
      browserName,
    }) => {
      const pageErrors: Error[] = [];
      page.on("pageerror", (error) => pageErrors.push(error));

      const stub = await enableVideoCapabilityAndStubApi(page, {
        initialOverlays: [
          {
            id: "ov-high",
            kind: "lower_third",
            start_sec: 1,
            end_sec: 5,
            duration_sec: 4,
            ref: "speaker-1",
            z: 2,
            fade_sec: 0,
            display_name: "Host",
          },
        ],
      });

      const overlayPostCalls: Record<string, unknown>[] = [];
      await page.route(
        (url) => url.pathname === "/api/video/overlays",
        async (route) => {
          const request = route.request();
          if (request.method() !== "POST") {
            await route.fallback();
            return;
          }
          const payload = parseJsonBody(request.postDataJSON());
          overlayPostCalls.push(payload);
          const startSec =
            typeof payload.start_sec === "number" ? payload.start_sec : 6;
          const endSec =
            typeof payload.end_sec === "number" ? payload.end_sec : 10;
          const added: StubOverlayEntry = {
            id: `ov-phone-${overlayPostCalls.length}`,
            kind:
              payload.kind === "broll" || payload.kind === "still"
                ? payload.kind
                : "lower_third",
            start_sec: startSec,
            end_sec: endSec,
            duration_sec: endSec - startSec,
            ref: typeof payload.ref === "string" ? payload.ref : "speaker-1",
            z: typeof payload.z === "number" ? payload.z : 0,
            fade_sec: 0,
          };
          stub.overlays.push(added);
          await route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({
              operation: "add",
              overlay_id: added.id,
              overlay: added,
              overlays: stub.overlays,
              total_count: stub.overlays.length,
              overlays_digest: `added-${overlayPostCalls.length}`,
              registered_source_id: null,
            }),
          });
        },
      );

      await openHostProject(page);
      await page.getByRole("button", { name: "Video", exact: true }).click();

      const dialog = page.getByRole("dialog", { name: "Video studio" });
      await expect(dialog).toBeVisible();
      await dialog
        .getByRole("radio", { name: "Workspace", exact: true })
        .click();
      await dialog.getByRole("tab", { name: "Overlays", exact: true }).click();

      const overlaysRegion = dialog.getByRole("region", {
        name: "Video overlays",
      });
      await expect(overlaysRegion).toBeVisible();
      await expect(
        overlaysRegion.getByText("Single row", { exact: true }),
      ).toBeVisible();
      await expect(overlaysRegion.getByLabel("Row (z)")).toHaveCount(0);

      await overlaysRegion.getByLabel("Start (s)").fill("6");
      await overlaysRegion.getByLabel("End (s)").fill("10");
      await overlaysRegion
        .getByRole("button", { name: "Add overlay", exact: true })
        .click();

      await expect.poll(() => overlayPostCalls.length).toBe(1);
      expect(overlayPostCalls[0]).toMatchObject({
        phone_single_row: true,
        z: 0,
      });
      await expect(
        overlaysRegion.getByText(/speaker-1 · 6\.0s–10\.0s · z:0/),
      ).toBeVisible();

      await overlaysRegion
        .getByRole("button", { name: "Edit overlay ov-high", exact: true })
        .click();
      const editForm = overlaysRegion.getByRole("form", {
        name: "Edit overlay ov-high",
      });
      await expect(editForm.getByLabel("Layer z")).toHaveCount(0);
      await expect(
        editForm.getByText(
          "Phone uses a single overlay row; saving moves this overlay to row 0.",
        ),
      ).toBeVisible();

      if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
        await expectPageAxeClean(page);
      }

      await editForm.getByRole("button", { name: "Save", exact: true }).click();
      await expect.poll(() => stub.overlayPatchCalls.length).toBe(1);
      expect(stub.overlayPatchCalls[0]?.payload).toMatchObject({
        phone_single_row: true,
        z: 0,
      });
      await expect(
        overlaysRegion.getByText(/speaker-1 · 1\.0s–5\.0s · z:0/),
      ).toBeVisible();

      await expectNoHorizontalOverflow(page);
      expect(pageErrors).toEqual([]);
    });
  });

  test("recovers Export readiness via Retry and forwards optional output_path on Render video on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    await enableVideoCapabilityAndStubApi(page);

    let readinessCalls = 0;
    await page.route(
      (url) => url.pathname === "/api/video/export/readiness",
      async (route) => {
        readinessCalls += 1;
        if (readinessCalls === 1) {
          await route.fulfill({
            status: 500,
            contentType: "application/json",
            body: JSON.stringify({ detail: "Readiness probe timed out." }),
          });
          return;
        }
        await route.fallback();
      },
    );

    const renderPayloads: Record<string, unknown>[] = [];
    await page.route(
      (url) => url.pathname === "/api/video/export/render",
      async (route) => {
        if (route.request().method() !== "POST") {
          await route.fallback();
          return;
        }
        const payload = parseJsonBody(route.request().postDataJSON());
        renderPayloads.push(payload);
        const outputName =
          typeof payload.output_path === "string" &&
          payload.output_path.trim() !== ""
            ? payload.output_path.trim()
            : "youtube_1080p.mp4";
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            preset_id: "youtube_1080p",
            output_relpath: `export/${outputName}`,
            total_chunks: 2,
            cache_hits: 1,
            chunks_rendered: 1,
            encoder_tier: "openh264",
            encoder_used: "libopenh264",
            plan_digest: "plan-digest-compat",
            bytes_written: 102_400,
            duration_sec: 120.5,
            master_audio_muxed: true,
          }),
        });
      },
    );

    await openHostProject(page);
    await page.getByRole("button", { name: "Video", exact: true }).click();

    const dialog = page.getByRole("dialog", { name: "Video studio" });
    await expect(dialog).toBeVisible();
    await dialog.getByRole("tab", { name: "Export", exact: true }).click();

    const exportRegion = dialog.getByRole("region", { name: "Video export" });
    await expect(exportRegion.getByRole("alert")).toContainText(
      "Readiness probe timed out.",
    );
    const retryBtn = exportRegion.getByRole("button", {
      name: "Retry",
      exact: true,
    });
    await expect(retryBtn).toBeVisible();
    await retryBtn.click();

    await expect(
      exportRegion.getByRole("button", {
        name: "Refresh readiness",
        exact: true,
      }),
    ).toBeVisible();
    await expect(exportRegion.getByRole("alert")).toHaveCount(0);

    await exportRegion.getByLabel("Output filename").fill("episode-final.mp4");
    await exportRegion
      .getByRole("button", { name: "Render video", exact: true })
      .click();

    await expect.poll(() => renderPayloads.length).toBe(1);
    expect(renderPayloads[0]).toMatchObject({
      preset_id: "youtube_1080p",
      output_path: "episode-final.mp4",
    });
    await expect(
      exportRegion.getByText(
        /Rendered youtube_1080p to export\/episode-final\.mp4/,
      ),
    ).toBeVisible();

    await expectNoHorizontalOverflow(page);
    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }
    expect(pageErrors).toEqual([]);
  });

  test("renders Guest Review portrait 9:16 stage and recovers still image via Retry picture on Chromium and WebKit", async ({
    browser,
    page,
    browserName,
  }) => {
    await withShareableProject(async (projectPath) => {
      const token = await createReviewShare(page, projectPath, "commenter");
      await withBrowserPages(
        browser,
        [{ viewport: { width: 1280, height: 800 } }],
        async ([guest]) => {
          if (!guest) throw new Error("guest page missing");
          const pageErrors: string[] = [];
          guest.on("pageerror", (error) => pageErrors.push(error.message));

          const base = `/api/review/${encodeURIComponent(token)}/picture/camcompat916`;
          const reviewProjectPath = `/api/review/${encodeURIComponent(token)}/project`;
          await guest.route(
            (url) => url.pathname === reviewProjectPath,
            async (route) => {
              const response = await route.fetch();
              const raw = parseJsonBody(await response.json());
              await route.fulfill({
                status: response.status(),
                contentType: "application/json",
                body: JSON.stringify({
                  ...raw,
                  video_enabled: true,
                  review_picture: {
                    enabled: true,
                    deliver_listen: false,
                    egressExhausted: true,
                    cameraId: "cam-compat",
                    aspectRatio: "9:16",
                    manifest: {
                      manifestVersion: "rev-compat-916",
                      entries: [
                        {
                          tier: "full_res_still",
                          uri: `${base}/stills/still_0000000000.jpg`,
                          segmentIndex: 0,
                          segmentHash: "h-still-916",
                          startSec: 0,
                          endSec: 10,
                        },
                      ],
                    },
                  },
                }),
              });
            },
          );

          let allowImage = false;
          let stillRequests = 0;
          await guest.route(
            (url) => url.pathname === `${base}/stills/still_0000000000.jpg`,
            async (route) => {
              stillRequests += 1;
              if (!allowImage) {
                await route.fulfill({
                  status: 500,
                  contentType: "text/plain",
                  body: "transient failure",
                });
                return;
              }
              await route.fulfill({
                status: 200,
                contentType: "image/png",
                body: TINY_PNG,
              });
            },
          );

          await openGuestShare(guest, token);

          const picturePanel = guest.getByRole("region", {
            name: "Review picture",
          });
          await expect(picturePanel).toBeVisible({ timeout: 20_000 });
          await expect(
            picturePanel.locator(".review-picture-stage--9-16"),
          ).toBeVisible();
          await expect(
            picturePanel.getByText(
              "Picture couldn't load; audio review stays active.",
            ),
          ).toBeVisible();
          await expect(picturePanel.locator("img")).toHaveCount(0);

          const retryPictureBtn = picturePanel.getByRole("button", {
            name: "Retry picture",
            exact: true,
          });
          await expect(retryPictureBtn).toBeVisible();

          if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
            await expectPageAxeClean(guest);
          }

          allowImage = true;
          await retryPictureBtn.click();

          const reloadedImg = picturePanel.locator(
            'img[data-media-kind="still"]',
          );
          await expect(reloadedImg).toBeVisible();
          await expect
            .poll(() =>
              reloadedImg.evaluate(
                (el) =>
                  (el as HTMLImageElement).complete &&
                  (el as HTMLImageElement).naturalWidth > 0,
              ),
            )
            .toBe(true);
          expect(stillRequests).toBeGreaterThanOrEqual(2);

          await expectNoHorizontalOverflow(guest);
          if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
            await expectPageAxeClean(guest);
          }
          expect(pageErrors).toEqual([]);
        },
      );
    });
  });

  test("recovers Settings -> Video cache via Retry and updates usage via Refresh on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    await enableVideoCapabilityAndStubApi(page);

    let storageCalls = 0;
    await page.route(
      (url) => url.pathname === "/api/video/storage",
      async (route) => {
        storageCalls += 1;
        if (storageCalls === 1) {
          await route.fulfill({
            status: 500,
            contentType: "application/json",
            body: JSON.stringify({ detail: "Storage scan timed out." }),
          });
          return;
        }
        const payload =
          storageCalls === 2 ? storagePayload(2, 1.5) : storagePayload(4, 3);
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(payload),
        });
      },
    );

    await openHostProject(page);
    await openDialogFromMenu(page, "Settings…");

    const storageRegion = page.getByRole("region", { name: "Video cache" });
    await expect(storageRegion).toBeVisible();
    await expect(storageRegion.getByRole("alert")).toContainText(
      "Storage scan timed out.",
    );

    await storageRegion
      .getByRole("button", { name: "Retry", exact: true })
      .click();
    await expect(storageRegion.getByText("2.0 GB of 20.0 GB")).toBeVisible();
    await expect(storageRegion.getByRole("alert")).toHaveCount(0);

    const refreshBtn = storageRegion.getByRole("button", {
      name: "Refresh",
      exact: true,
    });
    await expect(refreshBtn).toBeVisible();
    await refreshBtn.click();

    await expect(storageRegion.getByText("4.0 GB of 20.0 GB")).toBeVisible();
    expect(storageCalls).toBe(3);

    await expectNoHorizontalOverflow(page);
    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }
    expect(pageErrors).toEqual([]);
  });
});
