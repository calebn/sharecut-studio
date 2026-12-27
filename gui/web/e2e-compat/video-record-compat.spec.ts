import { expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "../e2e/axe";
import { keeperContextSource, RECORDER_CONTEXT } from "../e2e/keeperContexts";
import { openHostProject } from "../e2e/overlayReachability";
import {
  createRecordRoom,
  joinAsGuest,
  markSharecutE2e,
} from "../e2e/recordRoom";
import { withShareableProject } from "../e2e/shareableProject";
import { openProjectDialog } from "../e2e/stageNav";
import { ownsStudioAxe } from "../e2e/studioAxeOwnership";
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

async function stubSyntheticVideoCapture(page: Page): Promise<void> {
  await page.context().addInitScript(() => {
    const permsProto =
      typeof Permissions !== "undefined" ? Permissions.prototype : null;
    const permDescriptor = permsProto
      ? Object.getOwnPropertyDescriptor(permsProto, "query")
      : undefined;
    const origQuery =
      typeof permDescriptor?.value === "function"
        ? (permDescriptor.value as Permissions["query"])
        : null;
    if (permsProto && origQuery) {
      permsProto.query = function queryWithCamera(
        this: Permissions,
        descriptor: PermissionDescriptor,
      ) {
        if (descriptor?.name === "camera") {
          return Promise.resolve({
            name: "camera",
            state: "granted",
            onchange: null,
            addEventListener: () => undefined,
            removeEventListener: () => undefined,
            dispatchEvent: () => false,
          } as unknown as PermissionStatus);
        }
        return origQuery.call(this, descriptor);
      };
    }

    const proto =
      typeof MediaDevices !== "undefined" ? MediaDevices.prototype : null;
    const descriptor = proto
      ? Object.getOwnPropertyDescriptor(proto, "getUserMedia")
      : undefined;
    const original =
      typeof descriptor?.value === "function"
        ? (descriptor.value as MediaDevices["getUserMedia"])
        : null;
    const fakeVideoStream = () => {
      const canvas = document.createElement("canvas");
      canvas.width = 16;
      canvas.height = 16;
      const ctx = canvas.getContext("2d");
      if (ctx) {
        ctx.fillStyle = "#181614";
        ctx.fillRect(0, 0, 16, 16);
      }
      return typeof canvas.captureStream === "function"
        ? canvas.captureStream(1)
        : new MediaStream();
    };
    if (proto && original) {
      proto.getUserMedia = function withSyntheticVideo(
        this: MediaDevices,
        constraints?: MediaStreamConstraints,
      ) {
        if (constraints?.video) {
          return Promise.resolve(fakeVideoStream());
        }
        return original.call(this, constraints);
      };
      return;
    }
    const mediaDevices = navigator.mediaDevices;
    if (!mediaDevices || typeof mediaDevices.getUserMedia !== "function") {
      return;
    }
    const bound = mediaDevices.getUserMedia.bind(mediaDevices);
    mediaDevices.getUserMedia = (constraints?: MediaStreamConstraints) => {
      if (constraints?.video) {
        return Promise.resolve(fakeVideoStream());
      }
      return bound(constraints);
    };
  });
}

function makeRoomLinks(
  sessionId: string,
  withVideo: boolean,
): {
  readonly session_id: string;
  readonly guest: Record<string, unknown>;
  readonly producer: Record<string, unknown>;
} {
  const caps = withVideo ? ["record", "video"] : ["record"];
  const row = (role: "guest" | "producer") => {
    const suffix = role === "guest" ? "g" : "p";
    const token = `${sessionId}-${suffix}`;
    return {
      token,
      url: `https://share.example.test/rec/${token}`,
      kind: "record",
      docs_role: null,
      record_role: role,
      session_id: sessionId,
      mcp_url: null,
      usable: true,
      invite_closed: false,
      capabilities: caps,
    };
  };
  return {
    session_id: sessionId,
    guest: row("guest"),
    producer: row("producer"),
  };
}

async function stubHostInviteShares(
  page: Page,
  options: {
    readonly videoCapability: boolean;
    readonly initialVideoRoom?: boolean;
  },
): Promise<{ readonly createBodies: Record<string, unknown>[] }> {
  const createBodies: Record<string, unknown>[] = [];
  let shares: Record<string, unknown>[] = options.initialVideoRoom
    ? (() => {
        const initial = makeRoomLinks("room-init", true);
        return [initial.guest, initial.producer];
      })()
    : [];

  if (options.videoCapability) {
    await page.route(
      (url) => url.pathname === "/api/bootstrap/status",
      async (route) => {
        try {
          const response = await route.fetch();
          const raw = (await response.json()) as {
            readonly host?: Record<string, unknown>;
          } & Record<string, unknown>;
          await route.fulfill({
            response,
            contentType: "application/json",
            body: JSON.stringify({
              ...raw,
              host: { ...(raw.host ?? {}), video: true },
            }),
          });
        } catch {
          await route.abort().catch(() => undefined);
        }
      },
    );
  }

  await page.route(
    (url) => url.pathname === "/api/record/state",
    async (route) => {
      await route.fulfill({ status: 204, body: "" });
    },
  );

  await page.route(
    (url) => url.pathname === "/api/shares",
    async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          shares,
          public_origin: "https://share.example.test",
        }),
      });
    },
  );

  await page.route(
    (url) => url.pathname === "/api/shares/record",
    async (route) => {
      const payload = (route.request().postDataJSON() ?? {}) as Record<
        string,
        unknown
      >;
      createBodies.push(payload);
      const room = makeRoomLinks(
        `room-${String(createBodies.length)}`,
        payload.with_video === true,
      );
      shares = [room.guest, room.producer];
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ room }),
      });
    },
  );

  return { createBodies };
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
            liveVideoPanel
              .getByRole("region", { name: "Browser video keeper" })
              .getByText("Audio only", { exact: true }),
          ).toBeVisible({ timeout: 15_000 });
          await expect(
            liveVideoPanel.getByText(/An hour of video needs about/),
          ).toHaveCount(0);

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
            liveVideoPanel
              .getByRole("region", { name: "Browser video keeper" })
              .getByText("Audio only", { exact: true }),
          ).toBeVisible({ timeout: 15_000 });
          await expect(
            liveVideoPanel.getByText(/An hour of video needs about/),
          ).toHaveCount(0);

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

  test("keeps InviteSheet audio-only with zero Record video checkbox or Video badge when PODCAST_VIDEO is off", async ({
    page,
    browserName,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));

    await stubHostInviteShares(page, {
      videoCapability: false,
      initialVideoRoom: true,
    });
    await openHostProject(page);
    await openProjectDialog(page, "share");

    const invite = page.getByRole("dialog", { name: "Invite", exact: true });
    await expect(invite).toBeVisible();
    await expect(
      invite.getByRole("button", { name: "Create record links", exact: true }),
    ).toBeVisible();
    await expect(
      invite.getByText("room-init-g", { exact: true }),
    ).toBeVisible();
    await expect(
      invite.getByRole("checkbox", { name: "Record video" }),
    ).toHaveCount(0);
    await expect(invite.getByText("Video", { exact: true })).toHaveCount(0);

    await expectNoHorizontalOverflow(page);
    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }
    expect(pageErrors).toEqual([]);
  });

  test("shows unchecked Record video opt-in on InviteSheet when PODCAST_VIDEO is on, forwards with_video only when checked, and renders Video room pill on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));

    const { createBodies } = await stubHostInviteShares(page, {
      videoCapability: true,
    });
    await openHostProject(page);
    await openProjectDialog(page, "share");

    const invite = page.getByRole("dialog", { name: "Invite", exact: true });
    await expect(invite).toBeVisible();
    const toggle = invite.getByRole("checkbox", { name: "Record video" });
    const createBtn = invite.getByRole("button", {
      name: "Create record links",
      exact: true,
    });

    await expect(toggle).toBeVisible();
    await expect(toggle).not.toBeChecked();

    await createBtn.click();
    await expect(invite.getByText("room-1-g", { exact: true })).toBeVisible();
    expect(createBodies).toHaveLength(1);
    expect("with_video" in (createBodies[0] ?? {})).toBe(false);
    await expect(invite.getByText("Video", { exact: true })).toHaveCount(0);

    await toggle.check();
    await expect(toggle).toBeChecked();
    await createBtn.click();
    await expect(invite.getByText("room-2-g", { exact: true })).toBeVisible();
    expect(createBodies).toHaveLength(2);
    expect(createBodies[1]?.with_video).toBe(true);
    await expect(invite.getByText("Video", { exact: true })).toBeVisible();

    await expectNoHorizontalOverflow(page);
    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }
    expect(pageErrors).toEqual([]);
  });

  test("pauses Live room video preview cleanly with Camera paused in Audio-only mode and resumes on Camera on across Chromium and WebKit", async ({
    browser,
    browserName,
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

          await stubSyntheticVideoCapture(guest);
          await patchRecBootstrap(guest, room.guest.token, {
            videoEnabled: true,
            includeCapability: true,
          });
          await markSharecutE2e(guest);
          await joinAsGuest(guest, room.guest.token, "Camera Pause Guest");

          const liveVideoPanel = guest.getByRole("region", {
            name: "Live room video",
          });
          await expect(liveVideoPanel).toBeVisible();
          await liveVideoPanel
            .getByRole("button", { name: "Enable camera", exact: true })
            .click();

          await expect(
            liveVideoPanel.getByText("Camera ready", { exact: true }),
          ).toBeVisible();
          await expect(
            liveVideoPanel.getByLabel("Local camera preview"),
          ).toBeVisible();
          await expect(
            liveVideoPanel.getByText(
              browserName === "webkit"
                ? "This browser cannot record local H.264 video safely, so only audio is recording."
                : /^An hour of video needs about .+ on this device\.$/,
            ),
          ).toBeVisible({ timeout: 15_000 });

          const modeGroup = liveVideoPanel.getByRole("radiogroup", {
            name: "Room camera mode",
          });
          await modeGroup.getByRole("radio", { name: "Audio only" }).click();
          await expect(
            liveVideoPanel.getByText("Camera paused", { exact: true }),
          ).toBeVisible();
          await expect(
            liveVideoPanel.getByText(
              "Audio-only mode — camera preview paused.",
            ),
          ).toBeVisible();
          await expect(liveVideoPanel.locator("video")).toHaveCount(0);

          await modeGroup.getByRole("radio", { name: "Camera on" }).click();
          await expect(
            liveVideoPanel.getByText("Camera ready", { exact: true }),
          ).toBeVisible();
          await expect(
            liveVideoPanel.getByLabel("Local camera preview"),
          ).toBeVisible();
          await expect(
            liveVideoPanel.getByText(
              "Audio-only mode — camera preview paused.",
            ),
          ).toHaveCount(0);

          await expectNoHorizontalOverflow(guest);
          await expectPageAxeClean(guest);
          expect(pageErrors).toEqual([]);
        },
      );
    });
  });
});
