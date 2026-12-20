import { expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "../e2e/axe";
import { keeperContextSource, RECORDER_CONTEXT } from "../e2e/keeperContexts";
import {
  createRecordRoom,
  joinAsGuest,
  markSharecutE2e,
} from "../e2e/recordRoom";
import { withShareableProject } from "../e2e/shareableProject";
import { withBrowserPages } from "../e2e/twoBrowserPages";

/** Subpixel rounding can place a right edge a fraction past the viewport. */
const SUBPIXEL_TOLERANCE = 1;

type GumCall = { audio: boolean; video: boolean };

async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  const layout = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(layout.scrollWidth).toBeLessThanOrEqual(
    layout.clientWidth + SUBPIXEL_TOLERANCE,
  );
}

async function spyGetUserMediaCalls(page: Page): Promise<void> {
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

async function patchRecBootstrap(
  page: Page,
  token: string,
  options: {
    readonly videoEnabled: boolean;
    readonly includeCapability: boolean;
  },
): Promise<void> {
  const recBootstrapPath = `/api/rec/${encodeURIComponent(token)}/bootstrap`;
  await page.route(
    (url) => url.pathname === recBootstrapPath,
    async (route) => {
      const response = await route.fetch();
      const raw = (await response.json()) as {
        capabilities?: string[];
      };
      const baseCaps = (raw.capabilities ?? []).filter(
        (cap) => cap !== "video",
      );
      const capabilities = options.includeCapability
        ? [...baseCaps, "video"]
        : baseCaps;
      await route.fulfill({
        status: response.status(),
        contentType: "application/json",
        body: JSON.stringify({
          ...raw,
          capabilities,
          video_enabled: options.videoEnabled,
        }),
      });
    },
  );
}

test.describe("video record compat (Chromium & WebKit)", () => {
  test("keeps /rec/<token> strictly audio-only with zero video DOM or camera requests when video_enabled is off", async ({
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
          await joinAsGuest(guest, room.guest.token, "Audio Only Guest");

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
          await expectPageAxeClean(guest);
          expect(pageErrors).toEqual([]);
        },
      );
    });
  });

  test("fails closed with zero Live room video DOM when video_enabled is true without video capability", async ({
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

          await patchRecBootstrap(guest, room.guest.token, {
            videoEnabled: true,
            includeCapability: false,
          });
          await markSharecutE2e(guest);
          await spyGetUserMediaCalls(guest);
          await joinAsGuest(guest, room.guest.token, "Missing Cap Guest");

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
          await expectPageAxeClean(guest);
          expect(pageErrors).toEqual([]);
        },
      );
    });
  });

  test("renders Live room video on desktop with preflight, camera mode toggle, and OPFS context on Chromium and WebKit", async ({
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

          await patchRecBootstrap(guest, room.guest.token, {
            videoEnabled: true,
            includeCapability: true,
          });
          await markSharecutE2e(guest);
          await spyGetUserMediaCalls(guest);
          await joinAsGuest(guest, room.guest.token, "Desktop Video Guest");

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

          const modeGroup = liveVideoPanel.getByRole("radiogroup", {
            name: "Room camera mode",
          });
          const cameraOnRadio = modeGroup.getByRole("radio", {
            name: "Camera on",
          });
          const audioOnlyRadio = modeGroup.getByRole("radio", {
            name: "Audio only",
          });
          await expect(cameraOnRadio).toHaveAttribute("aria-checked", "true");
          await audioOnlyRadio.click();
          await expect(audioOnlyRadio).toHaveAttribute("aria-checked", "true");
          await cameraOnRadio.click();
          await expect(cameraOnRadio).toHaveAttribute("aria-checked", "true");

          // Deny-by-default: entering the room and preflight must never auto-prompt camera.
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

  test("adapts Live room video cleanly to 390x844 phone viewport with touch controls, zero overflow, and axe clean", async ({
    browser,
  }) => {
    test.slow();
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        keeperContextSource(browser),
        [
          RECORDER_CONTEXT,
          {
            ...RECORDER_CONTEXT,
            viewport: { width: 390, height: 844 },
            hasTouch: true,
          },
        ],
        async ([host, guest]) => {
          if (!host || !guest) throw new Error("pages missing");
          await markSharecutE2e(host);
          await host.goto(`/?project=${encodeURIComponent(projectPath)}&e2e=1`);
          await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
          const room = await createRecordRoom(host, projectPath);

          const pageErrors: string[] = [];
          guest.on("pageerror", (error) => pageErrors.push(error.message));

          await patchRecBootstrap(guest, room.guest.token, {
            videoEnabled: true,
            includeCapability: true,
          });
          await markSharecutE2e(guest);
          await spyGetUserMediaCalls(guest);
          await joinAsGuest(guest, room.guest.token, "Phone Video Guest");

          const liveVideoPanel = guest.getByRole("region", {
            name: "Live room video",
          });
          await expect(liveVideoPanel).toBeVisible();

          const enableCamera = liveVideoPanel.getByRole("button", {
            name: "Enable camera",
          });
          await expect(enableCamera).toBeVisible();
          const panelBox = await liveVideoPanel.boundingBox();
          const enableBox = await enableCamera.boundingBox();
          expect(panelBox).not.toBeNull();
          expect(enableBox).not.toBeNull();
          if (panelBox && enableBox) {
            expect(panelBox.x).toBeGreaterThanOrEqual(0);
            expect(panelBox.x + panelBox.width).toBeLessThanOrEqual(
              390 + SUBPIXEL_TOLERANCE,
            );
            expect(enableBox.height).toBeGreaterThanOrEqual(36);
            expect(enableBox.x + enableBox.width).toBeLessThanOrEqual(
              390 + SUBPIXEL_TOLERANCE,
            );
          }

          await expect(
            liveVideoPanel.getByRole("region", {
              name: "Browser video keeper",
            }),
          ).toBeVisible();
          await expect(
            liveVideoPanel.getByText(/video headroom|audio reserve protected/i),
          ).toBeVisible({ timeout: 15_000 });

          const modeGroup = liveVideoPanel.getByRole("radiogroup", {
            name: "Room camera mode",
          });
          await modeGroup.getByRole("radio", { name: "Audio only" }).click();
          await expect(
            modeGroup.getByRole("radio", { name: "Audio only" }),
          ).toHaveAttribute("aria-checked", "true");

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
