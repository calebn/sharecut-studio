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
import { withBrowserPages } from "../e2e/twoBrowserPages";

/** Subpixel rounding can place a right edge a fraction past the viewport. */
const SUBPIXEL_TOLERANCE = 1;

const TINY_PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=",
  "base64",
);

type GumCall = { audio: boolean; video: boolean };

function makeReviewPicturePayload(token: string) {
  return {
    enabled: true,
    cameraId: "cam-compat",
    manifest: {
      manifestVersion: "rev-compat-1",
      entries: [
        {
          tier: "proxy_540p" as const,
          uri: `review/${token}/540p/seg-0.mp4`,
          segmentIndex: 0,
          segmentHash: "h-540-0",
          startSec: 0,
          endSec: 10,
        },
        {
          tier: "proxy_360p" as const,
          uri: `review/${token}/360p/seg-0.mp4`,
          segmentIndex: 0,
          segmentHash: "h-360-0",
          startSec: 0,
          endSec: 10,
        },
        {
          tier: "full_res_still" as const,
          uri: `review/${token}/stills/still-0.jpg`,
          segmentIndex: 0,
          segmentHash: "h-still-0",
          startSec: 0,
          endSec: 10,
        },
      ],
    },
  };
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

async function enableVideoHostFlag(page: Page) {
  await page.route(
    (url) => url.pathname === "/api/bootstrap/status",
    async (route) => {
      const response = await route.fetch();
      const raw = (await response.json()) as {
        host?: Record<string, unknown>;
      };
      await route.fulfill({
        status: response.status(),
        contentType: "application/json",
        body: JSON.stringify({
          ...raw,
          host: { ...(raw.host ?? {}), video: true },
        }),
      });
    },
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
                }),
              });
            },
          );
          const docStatePath = `/api/review/${encodeURIComponent(token)}/daw/document/state`;
          const reviewPicture = makeReviewPicturePayload(token);

          await guest.route(
            (url) => url.pathname === docStatePath,
            async (route) => {
              const response = await route.fetch();
              const raw = (await response.json()) as {
                project?: Record<string, unknown>;
              };
              const patched = raw.project
                ? {
                    ...raw,
                    project: {
                      ...raw.project,
                      review_picture: reviewPicture,
                    },
                  }
                : raw;
              await route.fulfill({
                status: response.status(),
                contentType: "application/json",
                body: JSON.stringify(patched),
              });
            },
          );

          await guest.routeWebSocket(
            (url) =>
              url.pathname ===
              `/api/review/${encodeURIComponent(token)}/daw/ws`,
            (ws) => {
              const server = ws.connectToServer();
              server.onMessage((message) => {
                if (typeof message === "string") {
                  try {
                    const parsed = JSON.parse(message) as {
                      type?: string;
                      plane?: string;
                      snapshot?: {
                        project?: Record<string, unknown>;
                        patch?: Record<string, unknown>;
                      };
                    };
                    if (
                      parsed.plane === "document" &&
                      (parsed.type === "Snapshot" ||
                        parsed.type === "Applied") &&
                      parsed.snapshot?.project
                    ) {
                      parsed.snapshot.project = {
                        ...parsed.snapshot.project,
                        review_picture: reviewPicture,
                      };
                      ws.send(JSON.stringify(parsed));
                      return;
                    }
                  } catch {
                    // Forward non-JSON or unexpected WS payloads verbatim.
                  }
                }
                ws.send(message);
              });
              ws.onMessage((message) => {
                server.send(message);
              });
            },
          );

          await guest.route(
            (url) =>
              url.pathname.startsWith(
                `/api/review/${encodeURIComponent(token)}/`,
              ) &&
              (url.pathname.endsWith(".mp4") || url.pathname.endsWith(".jpg")),
            async (route) => {
              if (route.request().url().endsWith(".mp4")) {
                await route.fulfill({ status: 204, body: "" });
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
            picturePanel.getByRole("heading", { name: "Review picture" }),
          ).toBeVisible();

          const dataSaver = picturePanel.getByRole("radiogroup", {
            name: "Data saver mode",
          });
          await dataSaver.getByRole("radio", { name: "Save data" }).click();
          await expect(
            dataSaver.getByRole("radio", { name: "Save data" }),
          ).toHaveAttribute("aria-checked", "true");
          await expect(
            picturePanel.getByText(
              /Active tier: (?:360p|Still) \(Data Saver\)/,
            ),
          ).toBeVisible();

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

          await enableVideoHostFlag(guest);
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
            liveVideoPanel.getByText(/video headroom|audio reserve protected/i),
          ).toBeVisible({ timeout: 15_000 });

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
