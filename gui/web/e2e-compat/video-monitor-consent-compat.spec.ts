import { expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "../e2e/axe";
import { keeperContextSource, RECORDER_CONTEXT } from "../e2e/keeperContexts";
import { openHostProject } from "../e2e/overlayReachability";
import {
  createRecordRoom,
  fillDisplayNameField,
  markSharecutE2e,
  openRecordLink,
  roomPill,
  roomTile,
} from "../e2e/recordRoom";
import { withShareableProject } from "../e2e/shareableProject";
import { ownsStudioAxe } from "../e2e/studioAxeOwnership";
import { withBrowserPages } from "../e2e/twoBrowserPages";
import {
  enableVideoCapabilityAndStubApi,
  STUDIO_CAMERAS,
} from "./videoStudioFixtures";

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

test.describe("video monitor, ingest & consent compat (Chromium & WebKit)", () => {
  test("recovers VideoMonitor via Retry after initial cameras failure and refreshes cameras via toolbar Refresh on Chromium and WebKit", async ({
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
              detail: "Monitor camera inventory temporarily unavailable.",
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
                label: "Studio Desk Cam",
                framing_default: {
                  aspect: "16:9",
                  cx: 0.5,
                  cy: 0.5,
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

    const monitor = dialog.getByRole("region", { name: "Video monitor" });
    await expect(monitor).toBeVisible();
    await expect(
      monitor.getByText("Monitor camera inventory temporarily unavailable."),
    ).toBeVisible();
    const retryBtn = monitor.getByRole("button", {
      name: "Retry",
      exact: true,
    });
    await expect(retryBtn).toBeVisible();

    phase = "first";
    await retryBtn.click();

    const viewport = monitor.getByRole("region", {
      name: "Compositor viewport",
    });
    await expect(viewport).toBeVisible();
    await expect(viewport.getByText("Host camera")).toBeVisible();

    const refreshBtn = monitor.getByRole("button", {
      name: "Refresh",
      exact: true,
    });
    await expect(refreshBtn).toBeVisible();
    await expect(refreshBtn).toBeEnabled();

    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }

    phase = "updated";
    await refreshBtn.click();

    await expect(viewport.getByText("Studio Desk Cam")).toBeVisible();
    expect(camerasCalls).toBeGreaterThanOrEqual(3);
    await expectNoHorizontalOverflow(page);
    expect(pageErrors).toEqual([]);
  });

  test("recovers VideoIngestPanel via Refresh cameras after initial cameras failure and renders camera cards cleanly on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    await enableVideoCapabilityAndStubApi(page);

    let serveCameras = false;
    let camerasCalls = 0;
    await page.route(
      (url) => url.pathname === "/api/video/cameras",
      async (route) => {
        camerasCalls += 1;
        if (!serveCameras) {
          await route.fulfill({
            status: 500,
            contentType: "application/json",
            body: JSON.stringify({
              detail: "Camera scan backend offline.",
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
                label: "Studio Main Cam",
                framing_default: {
                  aspect: "16:9",
                  cx: 0.5,
                  cy: 0.5,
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
    await dialog.getByRole("tab", { name: "Cameras", exact: true }).click();

    const ingestRegion = dialog.getByRole("region", { name: "Video cameras" });
    await expect(ingestRegion).toBeVisible();
    await expect(
      ingestRegion.getByText("Camera scan backend offline."),
    ).toBeVisible();
    const refreshBtn = ingestRegion.getByRole("button", {
      name: "Refresh cameras",
      exact: true,
    });
    await expect(refreshBtn).toBeVisible();

    serveCameras = true;
    await refreshBtn.click();

    await expect(
      ingestRegion.getByText("Studio Main Cam", { exact: true }),
    ).toBeVisible();
    await expect(ingestRegion.getByText("16:9 · 1.50x")).toBeVisible();
    expect(camerasCalls).toBeGreaterThanOrEqual(2);

    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }

    await expectNoHorizontalOverflow(page);
    expect(pageErrors).toEqual([]);
  });

  test("renders video-aware JoinSheet consent copy when video-capable, keeps audio-only copy for J3 rooms, and enforces reduced-motion tile guard on Chromium and WebKit", async ({
    browser,
  }) => {
    test.slow();
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        keeperContextSource(browser),
        [
          RECORDER_CONTEXT,
          { ...RECORDER_CONTEXT, viewport: { width: 1280, height: 800 } },
        ],
        async ([host, guest]) => {
          if (!host || !guest) throw new Error("pages missing");
          await markSharecutE2e(host);
          await host.goto(`/?project=${encodeURIComponent(projectPath)}&e2e=1`);
          await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
          const room = await createRecordRoom(host, projectPath);

          const pageErrors: string[] = [];
          guest.on("pageerror", (error) => pageErrors.push(error.message));

          let mode: "audio" | "video" = "audio";
          const recBootstrapPath = `/api/rec/${encodeURIComponent(room.guest.token)}/bootstrap`;
          await guest.route(
            (url) => url.pathname === recBootstrapPath,
            async (route) => {
              const response = await route.fetch();
              const raw = (await response.json()) as {
                capabilities?: string[];
              };
              const baseCaps = (raw.capabilities ?? []).filter(
                (cap) => cap !== "video",
              );
              await route.fulfill({
                status: response.status(),
                contentType: "application/json",
                body: JSON.stringify({
                  ...raw,
                  capabilities:
                    mode === "video" ? [...baseCaps, "video"] : baseCaps,
                  video_enabled: mode === "video",
                }),
              });
            },
          );

          await markSharecutE2e(guest);

          // 1. J3 audio-only guard: JoinSheet preserves exact legacy audio-only copy.
          await openRecordLink(guest, room.guest.token);
          await expect(
            guest.getByText(
              /You'll be recorded in full quality on this device\. It saves to/,
            ),
          ).toBeVisible();
          await guest
            .getByRole("button", { name: "Details", exact: true })
            .click();
          await expect(
            guest.getByText(/Your audio is saved on this device first/),
          ).toBeVisible();
          await expectPageAxeClean(guest);

          // 2. Video-capable room + reduced motion: JoinSheet shows audio + camera copy and live tiles suppress pulse.
          mode = "video";
          await guest.emulateMedia({ reducedMotion: "reduce" });
          await openRecordLink(guest, room.guest.token);

          await expect(
            guest.getByText(
              /Your audio and camera \(when on\) are recorded in full quality on this device/,
            ),
          ).toBeVisible();
          await guest
            .getByRole("button", { name: "Details", exact: true })
            .click();
          const details = guest.locator(".sys-join-details");
          await expect(
            details.getByText(
              /Your audio and camera video \(when your camera is on\) are saved on this device first/,
            ),
          ).toBeVisible();
          await expect(
            details.getByText(
              /You can stay audio-only or turn your camera off at any time/i,
            ),
          ).toBeVisible();
          await expectPageAxeClean(guest);

          await fillDisplayNameField(guest, "Video Consent Guest");
          await guest.getByRole("button", { name: "Allow microphone" }).click();
          const headphones = guest.getByRole("button", {
            name: "I'm wearing headphones",
          });
          await headphones.click();
          await expect(headphones).toHaveAttribute("aria-pressed", "true");
          await guest.getByRole("button", { name: "Join and record" }).click();
          await expect(
            guest.getByRole("button", { name: "Join and record" }),
          ).toBeHidden();
          await expect(roomPill(guest)).toHaveText(/^Waiting for .+ to start$/);
          await expect(roomTile(guest, "Video Consent Guest")).toBeVisible();

          const liveVideoPanel = guest.getByRole("region", {
            name: "Live room video",
          });
          await expect(liveVideoPanel).toBeVisible();
          await expect(
            liveVideoPanel.locator(".record-live-tile").first(),
          ).toBeVisible();
          await expect(
            liveVideoPanel.locator(".record-live-tile--pulse"),
          ).toHaveCount(0);

          const reducedMotionCheck = await guest.evaluate(() => {
            const tile = document.querySelector(".record-live-tile");
            if (!tile) return null;
            tile.classList.add("record-live-tile--pulse");
            const style = getComputedStyle(tile);
            const result = {
              reducedMatches: window.matchMedia(
                "(prefers-reduced-motion: reduce)",
              ).matches,
              outlineStyle: style.outlineStyle,
              animationName: style.animationName,
            };
            tile.classList.remove("record-live-tile--pulse");
            return result;
          });
          expect(reducedMotionCheck).toEqual({
            reducedMatches: true,
            outlineStyle: "none",
            animationName: "none",
          });

          await expectNoHorizontalOverflow(guest);
          await expectPageAxeClean(guest);
          expect(pageErrors).toEqual([]);
        },
      );
    });
  });
});
