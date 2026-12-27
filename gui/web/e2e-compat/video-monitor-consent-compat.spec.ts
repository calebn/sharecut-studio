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
  framedProgram,
  STUDIO_CAMERAS,
} from "./videoStudioFixtures";

const SUBPIXEL_TOLERANCE = 1;

const TINY_MP4 = Buffer.from(
  "AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAAMrbW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAA" +
    "AAAD6AAAAMgAAQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAA" +
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAAlV0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAAB" +
    "AAAAAAAAAMgAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAA" +
    "ABAAAAAQAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAADIAAAAAAABAAAAAAHNbWRpYQAAACBtZGhk" +
    "AAAAAAAAAAAAAAAAAAAoAAAACABVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRl" +
    "b0hhbmRsZXIAAAABeG1pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAA" +
    "AQAAAAx1cmwgAAAAAQAAAThzdGJsAAAAuHN0c2QAAAAAAAAAAQAAAKhhdmMxAAAAAAAAAAEAAAAAAAAA" +
    "AAAAAAAAAAAAABAAEABIAAAASAAAAAAAAAABFUxhdmM2My4yNC4xMDAgbGlieDI2NAAAAAAAAAAAAAAA" +
    "GP//AAAALmF2Y0MBQsAK/+EAFmdCwArZHsBEAAADAAQAAAMAUDxImSABAAVoy4PLIAAAABBwYXNwAAAA" +
    "AQAAAAEAAAAUYnRydAAAAAAAAGXgAAAAAAAAABhzdHRzAAAAAAAAAAEAAAACAAAEAAAAABRzdHNzAAAA" +
    "AAAAAAEAAAABAAAAHHN0c2MAAAAAAAAAAQAAAAEAAAACAAAAAQAAABxzdHN6AAAAAAAAAAAAAAACAAAC" +
    "gwAAAAkAAAAUc3RjbwAAAAAAAAABAAADWwAAAGJ1ZHRhAAAAWm1ldGEAAAAAAAAAIWhkbHIAAAAAAAAA" +
    "AG1kaXJhcHBsAAAAAAAAAAAAAAAALWlsc3QAAAAlqXRvbwAAAB1kYXRhAAAAAQAAAABMYXZmNjMuMTYu" +
    "MTAwAAAACGZyZWUAAAKUbWRhdAAAAnEGBf//bdxF6b3m2Ui3lizYINkj7u94MjY0IC0gY29yZSAxNjUg" +
    "cjMyMjIgYjM1NjA1YSAtIEguMjY0L01QRUctNCBBVkMgY29kZWMgLSBDb3B5bGVmdCAyMDAzLTIwMjUg" +
    "LSBodHRwOi8vd3d3LnZpZGVvbGFuLm9yZy94MjY0Lmh0bWwgLSBvcHRpb25zOiBjYWJhYz0wIHJlZj0z" +
    "IGRlYmxvY2s9MTowOjAgYW5hbHlzZT0weDE6MHgxMTEgbWU9aGV4IHN1Ym1lPTcgcHN5PTEgcHN5X3Jk" +
    "PTEuMDA6MC4wMCBtaXhlZF9yZWY9MSBtZV9yYW5nZT0xNiBjaHJvbWFfbWU9MSB0cmVsbGlzPTEgOHg4" +
    "ZGN0PTAgY3FtPTAgZGVhZHpvbmU9MjEsMTEgZmFzdF9wc2tpcD0xIGNocm9tYV9xcF9vZmZzZXQ9LTIg" +
    "dGhyZWFkcz0xIGxvb2thaGVhZF90aHJlYWRzPTEgc2xpY2VkX3RocmVhZHM9MCBucj0wIGRlY2ltYXRl" +
    "PTEgaW50ZXJsYWNlZD0wIGJsdXJheV9jb21wYXQ9MCBjb25zdHJhaW5lZF9pbnRyYT0wIGJmcmFtZXM9" +
    "MCB3ZWlnaHRwPTAga2V5aW50PTI1MCBrZXlpbnRfbWluPTEwIHNjZW5lY3V0PTQwIGludHJhX3JlZnJl" +
    "c2g9MCByY19sb29rYWhlYWQ9NDAgcmM9Y3JmIG1idHJlZT0xIGNyZj0yMy4wIHFjb21wPTAuNjAgcXBt" +
    "aW49MCBxcG1heD02OSBxcHN0ZXA9NCBpcF9yYXRpbz0xLjQwIGFxPTE6MS4wMACAAAAACmWIhA7yYoAA" +
    "vv4AAAAFQZo4G+o=",
  "base64",
);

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

async function serveTinyMp4Assets(page: Page): Promise<void> {
  await page.route(
    (url) =>
      url.pathname.startsWith("/api/video/assets/") &&
      url.pathname.endsWith(".mp4"),
    async (route) => {
      const range = route.request().headers()["range"];
      if (range) {
        const match = /^bytes=(\d+)-(\d*)$/.exec(range);
        const start = match ? Number(match[1]) : 0;
        const end =
          match && match[2]
            ? Math.min(TINY_MP4.length - 1, Number(match[2]))
            : TINY_MP4.length - 1;
        const slice = TINY_MP4.subarray(start, end + 1);
        await route.fulfill({
          status: 206,
          headers: {
            "Accept-Ranges": "bytes",
            "Content-Range": `bytes ${start}-${end}/${TINY_MP4.length}`,
            "Content-Length": String(slice.length),
            "Content-Type": "video/mp4",
          },
          body: slice,
        });
        return;
      }
      await route.fulfill({
        status: 200,
        headers: {
          "Accept-Ranges": "bytes",
          "Content-Length": String(TINY_MP4.length),
          "Content-Type": "video/mp4",
        },
        body: TINY_MP4,
      });
    },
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
      name: "Picture",
      exact: true,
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

    await enableVideoCapabilityAndStubApi(page, {
      programVideo: framedProgram({
        aspect: "16:9",
        cx: 0.5,
        cy: 0.5,
        zoom: 1.5,
      }),
    });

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
    await expect(ingestRegion.getByText("16:9 1.50x")).toBeVisible();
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

  test("shows VideoPrepareStatus building, cache-full, and disk-low states with Cancel and Try again controls on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    await enableVideoCapabilityAndStubApi(page, { prepareState: "building" });
    let phase: "building" | "cancelled" | "cache_full" | "disk_low" | "ready" =
      "building";
    const retryCalls: boolean[] = [];

    await page.route(
      (url) => url.pathname.startsWith("/api/video/prepare"),
      async (route) => {
        const request = route.request();
        const url = new URL(request.url());
        if (url.pathname.endsWith("/cancel")) {
          phase = "cancelled";
        } else if (request.method() === "POST") {
          const payload = (request.postDataJSON() ?? {}) as {
            readonly retry?: boolean;
          };
          retryCalls.push(Boolean(payload.retry));
          if (payload.retry) {
            phase = phase === "disk_low" ? "ready" : "building";
          }
        }
        const total = 4;
        const row =
          phase === "building"
            ? {
                quick_fp: "fp-cam-a",
                state: "building",
                done: 1,
                total,
                failed: 0,
                error_code: null,
              }
            : phase === "cancelled"
              ? {
                  quick_fp: "fp-cam-a",
                  state: "cancelled",
                  done: 1,
                  total,
                  failed: 0,
                  error_code: null,
                }
              : phase === "cache_full"
                ? {
                    quick_fp: "fp-cam-a",
                    state: "failed",
                    done: 1,
                    total,
                    failed: 1,
                    error_code: "video_cache_full",
                  }
                : phase === "disk_low"
                  ? {
                      quick_fp: "fp-cam-a",
                      state: "failed",
                      done: 1,
                      total,
                      failed: 1,
                      error_code: "video_disk_low",
                    }
                  : {
                      quick_fp: "fp-cam-a",
                      state: "ready",
                      done: total,
                      total,
                      failed: 0,
                      error_code: null,
                    };
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ cameras: [row] }),
        });
      },
    );

    await openHostProject(page);
    await page.getByRole("button", { name: "Video", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Video studio" });
    const monitor = dialog.getByRole("region", { name: "Video monitor" });
    await expect(monitor).toBeVisible();

    const progress = monitor.getByRole("progressbar", {
      name: "Preparing video",
    });
    await expect(progress).toBeVisible();
    await expect(monitor.getByText("1 of 4 previews ready")).toBeVisible();
    await expectNoHorizontalOverflow(page);

    await monitor
      .getByRole("button", { name: "Cancel preparing video", exact: true })
      .click();
    await expect(monitor.getByText("Video isn't prepared")).toBeVisible();

    await monitor
      .getByRole("button", { name: "Prepare video", exact: true })
      .click();
    await expect(progress).toBeVisible();
    expect(retryCalls.at(-1)).toBe(true);

    phase = "cache_full";
    await expect(
      monitor.getByText("Video previews are kept around the playhead"),
    ).toBeVisible();
    await expect(
      monitor.getByText(
        "1 of 4 previews ready. The video cache is full, so elsewhere the video can look softer or be missing until you go there.",
      ),
    ).toBeVisible();
    await expectNoHorizontalOverflow(page);
    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }

    phase = "disk_low";
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await page.getByRole("button", { name: "Video", exact: true }).click();
    await expect(monitor).toBeVisible();
    await expect(
      monitor.getByText("The disk is too full to prepare more video"),
    ).toBeVisible();
    await expect(
      monitor.getByText(
        "1 of 4 previews ready. Free up space on it, then try again.",
      ),
    ).toBeVisible();
    await expectNoHorizontalOverflow(page);

    const tryAgain = monitor.getByRole("button", {
      name: "Try again",
      exact: true,
    });
    await expect(tryAgain).toBeVisible();
    await tryAgain.click();
    await expect(
      monitor.getByText("The disk is too full to prepare more video"),
    ).toHaveCount(0);
    await expect(progress).toHaveCount(0);
    expect(retryCalls.at(-1)).toBe(true);
    expect(pageErrors).toEqual([]);
  });

  test("releases detached HTMLVideoElement sources cleanly via releaseVideoOnceGone on layout switch and sheet close on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    await enableVideoCapabilityAndStubApi(page, { prepareState: "ready" });
    await serveTinyMp4Assets(page);
    await openHostProject(page);

    await page.evaluate(() => {
      const w = window as unknown as {
        __trackedVideos?: HTMLVideoElement[];
        __videoErrors?: string[];
        __seenVideos?: WeakSet<HTMLVideoElement>;
        __trackVideo?: (el: HTMLVideoElement) => void;
      };
      w.__trackedVideos = [];
      w.__videoErrors = [];
      w.__seenVideos = new WeakSet();
      w.__trackVideo = (el: HTMLVideoElement) => {
        if (w.__seenVideos?.has(el)) return;
        w.__seenVideos?.add(el);
        w.__trackedVideos?.push(el);
        el.addEventListener("error", () => {
          w.__videoErrors?.push(
            el.error?.message || `media-error-${el.error?.code ?? "unknown"}`,
          );
        });
      };
    });

    await page.getByRole("button", { name: "Video", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Video studio" });
    const monitor = dialog.getByRole("region", { name: "Video monitor" });
    await expect(monitor).toBeVisible();

    await dialog.getByRole("button", { name: "Play", exact: true }).click();
    const videoLocator = monitor.locator('video[data-media-kind="video"]');
    await expect(videoLocator.first()).toBeVisible();
    await expect
      .poll(async () =>
        page.evaluate(() => {
          const w = window as unknown as {
            __trackVideo?: (el: HTMLVideoElement) => void;
          };
          const els = Array.from(
            document.querySelectorAll<HTMLVideoElement>(
              'video[data-media-kind="video"]',
            ),
          );
          for (const el of els) w.__trackVideo?.(el);
          return els.some((el) => el.readyState >= 2 && Boolean(el.currentSrc));
        }),
      )
      .toBe(true);

    // Switch layout (Program -> Split) and capture any new slot videos too.
    await monitor
      .getByRole("group", { name: "Monitor layout" })
      .getByRole("button", { name: "Split", exact: true })
      .click();
    await expect(videoLocator.first()).toBeVisible();
    await page.evaluate(() => {
      const w = window as unknown as {
        __trackVideo?: (el: HTMLVideoElement) => void;
      };
      for (const el of Array.from(
        document.querySelectorAll<HTMLVideoElement>(
          'video[data-media-kind="video"]',
        ),
      )) {
        w.__trackVideo?.(el);
      }
    });

    await expectNoHorizontalOverflow(page);
    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }

    // Switch away to Cameras tab to unmount VideoMonitor cleanly.
    await dialog.getByRole("tab", { name: "Cameras", exact: true }).click();
    await expect(monitor).toHaveCount(0);

    // Switch back to Monitor then close the sheet on Escape to test sheet unmount too.
    await dialog.getByRole("tab", { name: "Monitor", exact: true }).click();
    await expect(monitor).toBeVisible();
    await page.evaluate(() => {
      const w = window as unknown as {
        __trackVideo?: (el: HTMLVideoElement) => void;
      };
      for (const el of Array.from(
        document.querySelectorAll<HTMLVideoElement>(
          'video[data-media-kind="video"]',
        ),
      )) {
        w.__trackVideo?.(el);
      }
    });
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();

    await expect
      .poll(async () =>
        page.evaluate(() => {
          const w = window as unknown as {
            __trackedVideos?: HTMLVideoElement[];
            __videoErrors?: string[];
          };
          const tracked = w.__trackedVideos ?? [];
          const detached = tracked.filter((el) => !el.isConnected);
          return {
            trackedCount: tracked.length,
            detachedCount: detached.length,
            connectedCount: tracked.filter((el) => el.isConnected).length,
            allReleased: detached.every(
              (el) =>
                el.paused &&
                el.getAttribute("src") === null &&
                el.src === "" &&
                el.readyState === 0 &&
                el.networkState === 0,
            ),
            videoErrors: w.__videoErrors ?? [],
          };
        }),
      )
      .toEqual({
        trackedCount: expect.any(Number),
        detachedCount: expect.any(Number),
        connectedCount: 0,
        allReleased: true,
        videoErrors: [],
      });

    // The Edit stage picture stands aside while the studio is open and comes back now.
    const picture = page.getByRole("region", { name: "Picture" });
    await expect(picture.locator("video").first()).toBeVisible();
    const returned = await page.evaluate(() => {
      const w = window as unknown as {
        __trackedVideos?: HTMLVideoElement[];
        __trackVideo?: (el: HTMLVideoElement) => void;
      };
      const studioVideos = (w.__trackedVideos ?? []).length;
      const all = Array.from(document.querySelectorAll("video"));
      for (const el of all) w.__trackVideo?.(el);
      return {
        studioVideos,
        outsidePicture: all.filter(
          (el) => !el.closest('[aria-label="Picture"]'),
        ).length,
      };
    });
    expect(returned.studioVideos).toBeGreaterThan(0);
    expect(returned.outsidePicture).toBe(0);

    // Hiding it lets its file go too, so no player is left.
    await picture.getByRole("button", { name: "Hide picture" }).click();
    await expect(page.locator("video")).toHaveCount(0);
    await expect
      .poll(async () =>
        page.evaluate(() => {
          const w = window as unknown as {
            __trackedVideos?: HTMLVideoElement[];
            __videoErrors?: string[];
          };
          return {
            unreleased: (w.__trackedVideos ?? []).filter(
              (el) =>
                el.getAttribute("src") !== null ||
                el.readyState !== 0 ||
                el.networkState !== 0,
            ).length,
            videoErrors: w.__videoErrors ?? [],
          };
        }),
      )
      .toEqual({ unreleased: 0, videoErrors: [] });
    expect(pageErrors).toEqual([]);
  });
});
