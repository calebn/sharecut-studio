import { expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "../e2e/axe";
import { keeperContextSource, RECORDER_CONTEXT } from "../e2e/keeperContexts";
import {
  createRecordRoom,
  joinAsGuest,
  markSharecutE2e,
} from "../e2e/recordRoom";
import { withShareableProject } from "../e2e/shareableProject";
import { createReviewShare, openGuestShare } from "../e2e/shareNavigation";
import { ownsStudioAxe } from "../e2e/studioAxeOwnership";
import { withBrowserPages } from "../e2e/twoBrowserPages";

/** Subpixel rounding can place a right edge a fraction past the viewport. */
const SUBPIXEL_TOLERANCE = 1;

const TINY_PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=",
  "base64",
);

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

type GumCall = { audio: boolean; video: boolean };

function makeReviewPicturePayload(
  token: string,
  aspectRatio?: "16:9" | "9:16" | "1:1" | "4:5",
) {
  const base = `/api/review/${encodeURIComponent(token)}/picture/camcompatfp01`;
  return {
    enabled: true,
    deliver_listen: false,
    cameraId: "cam-compat",
    ...(aspectRatio ? { aspectRatio } : {}),
    manifest: {
      manifestVersion: "rev-compat-1",
      entries: [
        {
          tier: "proxy_540p" as const,
          uri: `${base}/proxies/540p/seg_00000.mp4`,
          segmentIndex: 0,
          segmentHash: "h-540-0",
          startSec: 0,
          endSec: 10,
        },
        {
          tier: "proxy_360p" as const,
          uri: `${base}/proxies/360p/seg_00000.mp4`,
          segmentIndex: 0,
          segmentHash: "h-360-0",
          startSec: 0,
          endSec: 10,
        },
        {
          tier: "full_res_still" as const,
          uri: `${base}/stills/still_0000000000.jpg`,
          segmentIndex: 0,
          segmentHash: "h-still-0",
          startSec: 0,
          endSec: 10,
        },
      ],
    },
  };
}

async function routeReviewPictureMedia(
  guest: Page,
  token: string,
): Promise<{
  readonly picturePrefix: string;
  readonly pictureRequests: string[];
}> {
  const picturePrefix = `/api/review/${encodeURIComponent(token)}/picture/`;
  const pictureRequests: string[] = [];
  await guest.route(
    (url) =>
      url.pathname.startsWith(picturePrefix) &&
      (url.pathname.endsWith(".mp4") || url.pathname.endsWith(".jpg")),
    async (route) => {
      pictureRequests.push(new URL(route.request().url()).pathname);
      if (route.request().url().endsWith(".mp4")) {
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
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: "image/png",
        body: TINY_PNG,
      });
    },
  );
  return { picturePrefix, pictureRequests };
}

async function expectNoHorizontalOverflow(page: Page) {
  const layout = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(layout.scrollWidth).toBeLessThanOrEqual(
    layout.clientWidth + SUBPIXEL_TOLERANCE,
  );
}

async function spyGetUserMediaCalls(page: Page) {
  await page.context().addInitScript(() => {
    const recordCall = (constraints?: MediaStreamConstraints) => {
      const target = window as unknown as { __gumCalls?: GumCall[] };
      const calls = target.__gumCalls ?? [];
      target.__gumCalls = calls;
      calls.push({
        audio: Boolean(constraints?.audio),
        video: Boolean(constraints?.video),
      });
    };
    const proto =
      typeof MediaDevices !== "undefined" ? MediaDevices.prototype : null;
    const protoDescriptor = proto
      ? Object.getOwnPropertyDescriptor(proto, "getUserMedia")
      : undefined;
    const originalProto =
      typeof protoDescriptor?.value === "function"
        ? (protoDescriptor.value as MediaDevices["getUserMedia"])
        : null;
    if (proto && originalProto) {
      proto.getUserMedia = function getUserMediaSpy(
        this: MediaDevices,
        constraints?: MediaStreamConstraints,
      ) {
        recordCall(constraints);
        return originalProto.call(this, constraints);
      };
      return;
    }
    const mediaDevices = navigator.mediaDevices;
    if (!mediaDevices || typeof mediaDevices.getUserMedia !== "function") {
      return;
    }
    const original = mediaDevices.getUserMedia.bind(mediaDevices);
    mediaDevices.getUserMedia = (constraints?: MediaStreamConstraints) => {
      recordCall(constraints);
      return original(constraints);
    };
  });
}

async function readGumCalls(page: Page): Promise<GumCall[]> {
  return page.evaluate(
    () => (window as unknown as { __gumCalls?: GumCall[] }).__gumCalls ?? [],
  );
}

test.describe("video guest compat (Chromium & WebKit)", () => {
  test("keeps Guest Review strictly audio-only with zero /api/video requests when PODCAST_VIDEO is off", async ({
    browser,
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      const token = await createReviewShare(page, projectPath, "commenter");
      await withBrowserPages(
        browser,
        [{ viewport: { width: 1280, height: 800 } }],
        async ([guest]) => {
          if (!guest) throw new Error("guest page missing");
          const pageErrors: string[] = [];
          const videoRequests: string[] = [];
          guest.on("pageerror", (error) => pageErrors.push(error.message));
          guest.on("request", (request) => {
            const { pathname } = new URL(request.url());
            if (pathname.startsWith("/api/video")) {
              videoRequests.push(`${request.method()} ${pathname}`);
            }
          });

          await openGuestShare(guest, token);
          await expect(
            guest.locator(".stage-host-guest-script .sys-script-word").first(),
          ).toBeVisible({ timeout: 20_000 });

          await expect(guest.locator(".review-picture-panel")).toHaveCount(0);
          await expect(
            guest.getByRole("heading", { name: "Review picture" }),
          ).toHaveCount(0);
          expect(videoRequests).toEqual([]);
          await expectNoHorizontalOverflow(guest);
          expect(pageErrors).toEqual([]);
        },
      );
    });
  });

  test("renders Guest Review picture, toggles data saver, attaches/removes frame, and passes axe on Chromium and WebKit", async ({
    browser,
    page,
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

          const reviewPicture = makeReviewPicturePayload(token);
          const reviewProjectPath = `/api/review/${encodeURIComponent(token)}/project`;
          await guest.route(
            (url) => url.pathname === reviewProjectPath,
            async (route) => {
              const response = await route.fetch();
              const raw = (await response.json()) as Record<string, unknown>;
              await route.fulfill({
                status: response.status(),
                contentType: "application/json",
                body: JSON.stringify({
                  ...raw,
                  video_enabled: true,
                  review_picture: reviewPicture,
                }),
              });
            },
          );

          const { picturePrefix, pictureRequests } =
            await routeReviewPictureMedia(guest, token);

          await openGuestShare(guest, token);

          const picturePanel = guest.getByRole("region", {
            name: "Review picture",
          });
          await expect(picturePanel).toBeVisible({ timeout: 20_000 });
          await expect(
            picturePanel.getByRole("heading", { name: "Review picture" }),
          ).toBeVisible();
          await expect(picturePanel.locator("[data-media-kind]")).toBeVisible();
          expect(pictureRequests.some((p) => p.startsWith(picturePrefix))).toBe(
            true,
          );

          const dataSaver = picturePanel.getByRole("radiogroup", {
            name: "Data saver mode",
          });
          await dataSaver.getByRole("radio", { name: "Save data" }).click();
          await expect(
            dataSaver.getByRole("radio", { name: "Save data" }),
          ).toHaveAttribute("aria-checked", "true");
          await expect(
            picturePanel.getByText(/^(?:360p|Still)$/),
          ).toBeVisible();

          await dataSaver.getByRole("radio", { name: "Off" }).click();
          await expect(picturePanel.locator("[data-media-kind]")).toHaveCount(
            0,
          );

          await dataSaver.getByRole("radio", { name: "Auto" }).click();
          await expect(
            dataSaver.getByRole("radio", { name: "Auto" }),
          ).toHaveAttribute("aria-checked", "true");

          await picturePanel
            .getByRole("button", { name: "Attach frame to comment" })
            .click();

          const composer = guest.getByRole("textbox", { name: "Comment" });
          await expect(composer).toBeVisible();
          await expect(composer).toBeFocused();
          const frameBadge = guest.getByText(/^Picture frame @ \d+:\d{2}$/);
          await expect(frameBadge).toBeVisible();

          await guest
            .getByRole("button", {
              name: /^Remove attached picture frame at \d+:\d{2}$/,
            })
            .click();
          await expect(frameBadge).toHaveCount(0);

          await expectNoHorizontalOverflow(guest);
          await expectPageAxeClean(guest);
          expect(pageErrors).toEqual([]);
        },
      );
    });
  });

  test("renders Guest Review picture with 9:16 portrait aspect geometry, passes axe, and avoids overflow on Chromium and WebKit", async ({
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

          const reviewPicture = makeReviewPicturePayload(token, "9:16");
          const reviewProjectPath = `/api/review/${encodeURIComponent(token)}/project`;
          await guest.route(
            (url) => url.pathname === reviewProjectPath,
            async (route) => {
              const response = await route.fetch();
              const raw = (await response.json()) as Record<string, unknown>;
              await route.fulfill({
                status: response.status(),
                contentType: "application/json",
                body: JSON.stringify({
                  ...raw,
                  video_enabled: true,
                  review_picture: reviewPicture,
                }),
              });
            },
          );
          await routeReviewPictureMedia(guest, token);

          await openGuestShare(guest, token);

          const picturePanel = guest.getByRole("region", {
            name: "Review picture",
          });
          await expect(picturePanel).toBeVisible({ timeout: 20_000 });
          const portraitStage = picturePanel.locator(
            ".review-picture-stage--9-16",
          );
          await expect(portraitStage).toBeVisible();
          const box = await portraitStage.boundingBox();
          expect(box).not.toBeNull();
          expect(box!.height).toBeGreaterThan(box!.width);

          await expectNoHorizontalOverflow(guest);
          if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
            await expectPageAxeClean(guest);
          }
          expect(pageErrors).toEqual([]);
        },
      );
    });
  });

  test("keeps Record room strictly audio-only with zero camera requests when PODCAST_VIDEO is off", async ({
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
          const videoRequests: string[] = [];
          guest.on("pageerror", (error) => pageErrors.push(error.message));
          guest.on("request", (request) => {
            const { pathname } = new URL(request.url());
            if (pathname.startsWith("/api/video")) {
              videoRequests.push(`${request.method()} ${pathname}`);
            }
          });

          await markSharecutE2e(guest);
          await spyGetUserMediaCalls(guest);
          await joinAsGuest(guest, room.guest.token, "Compat Guest");

          await expect(guest.locator(".record-live-video-panel")).toHaveCount(
            0,
          );
          await expect(
            guest.getByRole("heading", { name: "Live room video" }),
          ).toHaveCount(0);
          expect(videoRequests).toEqual([]);

          const gumCalls = await readGumCalls(guest);
          expect(gumCalls.some((call) => call.audio)).toBe(true);
          expect(gumCalls.filter((call) => call.video)).toEqual([]);

          await expectNoHorizontalOverflow(guest);
          expect(pageErrors).toEqual([]);
        },
      );
    });
  });

  test("renders Record room Live video with deny-by-default camera and preflight, passing axe on Chromium and WebKit", async ({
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

          const recBootstrapPath = `/api/rec/${encodeURIComponent(room.guest.token)}/bootstrap`;
          await guest.route(
            (url) => url.pathname === recBootstrapPath,
            async (route) => {
              const response = await route.fetch();
              const raw = (await response.json()) as {
                capabilities?: string[];
              };
              const caps = Array.from(
                new Set([...(raw.capabilities ?? []), "video"]),
              );
              await route.fulfill({
                status: response.status(),
                contentType: "application/json",
                body: JSON.stringify({
                  ...raw,
                  capabilities: caps,
                  video_enabled: true,
                }),
              });
            },
          );

          await markSharecutE2e(guest);
          await spyGetUserMediaCalls(guest);
          await joinAsGuest(guest, room.guest.token, "Compat Video Guest");

          const liveVideoPanel = guest.getByRole("region", {
            name: "Live room video",
          });
          await expect(liveVideoPanel).toBeVisible();
          await expect(
            liveVideoPanel.getByRole("heading", { name: "Live room video" }),
          ).toBeVisible();

          await expect(
            liveVideoPanel.getByRole("button", { name: "Enable camera" }),
          ).toBeVisible();

          const keeperRegion = liveVideoPanel.getByRole("region", {
            name: "Browser video keeper",
          });
          await expect(keeperRegion).toBeVisible();
          await expect(
            liveVideoPanel.getByText(/192 kbps audio reserved/i),
          ).toBeVisible();
          await expect(
            liveVideoPanel
              .getByRole("region", { name: "Browser video keeper" })
              .getByText("Audio only", { exact: true }),
          ).toBeVisible({ timeout: 15_000 });
          await expect(
            liveVideoPanel.getByText(/An hour of video needs about/),
          ).toHaveCount(0);

          // Deny-by-default: opening and joining the room must never request camera access automatically.
          const gumCalls = await readGumCalls(guest);
          expect(gumCalls.some((call) => call.audio)).toBe(true);
          expect(gumCalls.filter((call) => call.video)).toEqual([]);

          await expectNoHorizontalOverflow(guest);
          await expectPageAxeClean(guest);
          expect(pageErrors).toEqual([]);
        },
      );
    });
  });
});
