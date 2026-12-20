import { devices, expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "../e2e/axe";
import { openHostProject } from "../e2e/overlayReachability";
import { ownsStudioAxe } from "../e2e/studioAxeOwnership";

// Borrow phone viewport and touch traits without overriding each project's pinned engine.
const { defaultBrowserType: _phoneEngine, ...phone } = devices["iPhone 13"];

/** Subpixel rounding can place a right edge a fraction past the viewport. */
const SUBPIXEL_TOLERANCE = 1;

const TINY_PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=",
  "base64",
);

const STUDIO_CAMERAS = [
  {
    camera_id: "cam-a",
    label: "Host camera",
    follows_track_id: "track-0",
    wide: false,
    media: [
      {
        media_id: "media-a",
        source_id: "src-a",
        kind: "video",
        label: "Camera A",
        display_path: "cameras/cam-a.mp4",
        storage_mode: "linked",
        quick_fp: "fp-cam-a",
        size_bytes: 1_048_576,
        duration_sec: 120,
        width: 1920,
        height: 1080,
        codec: "h264",
        synced: true,
        sync: [
          {
            id: "sync-a",
            lead_source_id: "host-mic",
            offset_sec: 0,
            drift_ppm: 0,
            lip_offset_ms: 0,
            method: "waveform",
            confidence: 0.98,
            confirmed: true,
            synced: true,
          },
        ],
      },
    ],
  },
  {
    camera_id: "cam-b",
    label: "Guest camera",
    follows_track_id: "track-1",
    wide: true,
    media: [
      {
        media_id: "media-b",
        source_id: "src-b",
        kind: "video",
        label: "Camera B",
        display_path: "cameras/cam-b.mp4",
        storage_mode: "linked",
        quick_fp: "fp-cam-b",
        size_bytes: 1_048_576,
        duration_sec: 120,
        width: 1920,
        height: 1080,
        codec: "h264",
        synced: true,
        sync: [
          {
            id: "sync-b",
            lead_source_id: "host-mic",
            offset_sec: 0,
            drift_ppm: 0,
            lip_offset_ms: 0,
            method: "waveform",
            confidence: 0.95,
            confirmed: true,
            synced: true,
          },
        ],
      },
    ],
  },
] as const;

function makeManifest(quickFp: string) {
  return {
    schema_version: 1,
    audience: "host",
    quick_fp: quickFp,
    duration_sec: 120,
    tiers: {
      proxy_540p: [
        {
          index: 0,
          start_sec: 0,
          end_sec: 120,
          sha256: "abc123",
          byte_size: 512_000,
          asset_key: `proxies/${quickFp}/540p/0000.mp4`,
        },
      ],
      proxy_360p: [
        {
          index: 0,
          start_sec: 0,
          end_sec: 120,
          sha256: "def456",
          byte_size: 256_000,
          asset_key: `proxies/${quickFp}/360p/0000.mp4`,
        },
      ],
    },
    sprites: [
      {
        sheet_index: 0,
        sha256: "spr000",
        byte_size: 64_000,
        asset_key: `sprites/${quickFp}/0000.jpg`,
      },
    ],
    stills: [
      {
        pts_ms: 0,
        sha256: "stl000",
        byte_size: 48_000,
        asset_key: `stills/${quickFp}/0000.jpg`,
      },
    ],
    manifest_version: "v1",
  };
}

async function enableVideoCapabilityAndStubApi(page: Page): Promise<void> {
  await page.route(
    (url) => url.pathname === "/api/bootstrap/status",
    async (route) => {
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
    },
  );

  await page.route("**/api/video/**", async (route) => {
    const url = new URL(route.request().url());
    const pathname = url.pathname;

    if (pathname === "/api/video/cameras") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ visible: true, cameras: STUDIO_CAMERAS }),
      });
      return;
    }

    if (pathname.startsWith("/api/video/manifest/")) {
      const encodedFp = pathname.slice("/api/video/manifest/".length);
      const quickFp = decodeURIComponent(encodedFp) || "fp-cam-a";
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(makeManifest(quickFp)),
      });
      return;
    }

    if (pathname.startsWith("/api/video/still/")) {
      const encodedFp = pathname.slice("/api/video/still/".length);
      const quickFp = decodeURIComponent(encodedFp) || "fp-cam-a";
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          quick_fp: quickFp,
          asset_key: `stills/${quickFp}/0.jpg`,
          pts_ms: 0,
          byte_size: 48_000,
          cached: true,
          within_budget: true,
        }),
      });
      return;
    }

    if (pathname.startsWith("/api/video/assets/")) {
      if (pathname.endsWith(".mp4")) {
        await route.fulfill({ status: 204, body: "" });
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: "image/png",
        body: TINY_PNG,
      });
      return;
    }

    if (pathname === "/api/video/overlays") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          visible: true,
          overlays: [],
          total_count: 0,
          counts_by_kind: { lower_third: 0, broll: 0, still: 0 },
          aspect: "16:9",
          width: 1920,
          height: 1080,
          overlays_digest: "empty",
          brand_template: {
            name: "Default",
            font_family: "IBM Plex Sans",
            primary_color: "#ff6d48",
            secondary_color: "#1e1c1a",
            text_color: "#f1efe8",
            background_color: "#181614",
            background_opacity: 0.85,
            corner_radius_px: 8,
            lower_third_duration_sec: 4,
            caption_style_preset: "default",
          },
        }),
      });
      return;
    }

    if (pathname === "/api/video/export/readiness") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          visible: true,
          preset_id: "youtube_1080p",
          status: "ready",
          blockers: [],
          warnings: [],
          master_audio_present: true,
          unsynced_cameras: 0,
          missing_media_count: 0,
          estimated_output_bytes: 256_000_000,
          required_disk_bytes: 512_000_000,
          available_disk_bytes: 10_000_000_000,
          encoder_tier: "openh264",
          encoder_name: "libopenh264",
          duration_sec: 120,
        }),
      });
      return;
    }

    if (pathname === "/api/video/storage") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          visible: true,
          total_bytes: 1_024_000,
          budget_bytes: 2_000_000_000,
          cache_dir: "video_cache",
          buckets: [],
        }),
      });
      return;
    }

    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ visible: false }),
    });
  });
}

async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  const dims = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(dims.scrollWidth).toBeLessThanOrEqual(
    dims.clientWidth + SUBPIXEL_TOLERANCE,
  );
}

test.describe("video studio cross-browser compatibility", () => {
  test("stays strictly absent with zero /api/video requests when PODCAST_VIDEO is off", async ({
    page,
  }) => {
    const videoRequests: string[] = [];
    page.on("request", (req) => {
      if (new URL(req.url()).pathname.startsWith("/api/video")) {
        videoRequests.push(req.url());
      }
    });

    await openHostProject(page);

    await expect(page.locator('[aria-label="Video studio"]')).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "Video", exact: true }),
    ).toHaveCount(0);
    expect(videoRequests).toEqual([]);
  });

  test("opens Video studio sheet, switches tabs, handles Program Escape, and passes axe on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    await enableVideoCapabilityAndStubApi(page);
    await openHostProject(page);

    const videoButton = page.getByRole("button", {
      name: "Video",
      exact: true,
    });
    await expect(videoButton).toBeVisible();
    await videoButton.click();

    const dialog = page.getByRole("dialog", { name: "Video studio" });
    await expect(dialog).toBeVisible();
    await expect(
      dialog.getByRole("region", { name: "Video monitor" }),
    ).toBeVisible();
    await expect(
      dialog.getByRole("region", { name: "Host camera filmstrip" }),
    ).toBeVisible();
    await expectNoHorizontalOverflow(page);

    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }

    const tabs: readonly { readonly tab: string; readonly region: string }[] = [
      { tab: "Cameras", region: "Video cameras" },
      { tab: "Reframe", region: "Video reframe and captions" },
      { tab: "Overlays", region: "Video overlays" },
      { tab: "Export", region: "Video export" },
      { tab: "Program", region: "Program director" },
    ];
    for (const entry of tabs) {
      await dialog.getByRole("tab", { name: entry.tab, exact: true }).click();
      await expect(
        dialog.getByRole("region", { name: entry.region }),
      ).toBeVisible();
      await expectNoHorizontalOverflow(page);
    }

    const deck = dialog.getByRole("toolbar", {
      name: "Program switching controls",
    });
    await expect(deck).toBeVisible();
    await deck.focus();
    await deck.press("Alt+Digit1");
    const clearPreview = dialog.getByRole("button", {
      name: "Clear preview",
      exact: true,
    });
    await expect(clearPreview).toBeVisible();

    // First Escape inside Program deck clears preview without closing the studio sheet.
    await page.keyboard.press("Escape");
    await expect(clearPreview).toBeHidden();
    await expect(dialog).toBeVisible();

    // Second Escape closes the Video studio sheet cleanly.
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    expect(pageErrors).toEqual([]);
  });

  test.describe("phone", () => {
    test.use(phone);

    test("keeps phone strictly audio-only with zero /api/video requests when PODCAST_VIDEO is off", async ({
      page,
    }) => {
      const videoRequestsOff: string[] = [];
      page.on("request", (req) => {
        if (new URL(req.url()).pathname.startsWith("/api/video")) {
          videoRequestsOff.push(req.url());
        }
      });

      await openHostProject(page);
      await expect(page.locator('[aria-label="Video studio"]')).toHaveCount(0);
      await expect(
        page.getByRole("button", { name: "Video", exact: true }),
      ).toHaveCount(0);
      expect(videoRequestsOff).toEqual([]);
    });

    test("renders PhoneVideoControls and exercises Off -> Mini and Workspace toggles on Chromium and WebKit", async ({
      page,
      browserName,
    }) => {
      const pageErrors: Error[] = [];
      page.on("pageerror", (error) => pageErrors.push(error));

      await enableVideoCapabilityAndStubApi(page);
      await openHostProject(page);

      const videoButton = page.getByRole("button", {
        name: "Video",
        exact: true,
      });
      await expect(videoButton).toBeVisible();
      await videoButton.click();

      const dialog = page.getByRole("dialog", { name: "Video studio" });
      await expect(dialog).toBeVisible();
      await expect(
        dialog.getByRole("region", { name: "Phone video controls" }),
      ).toBeVisible();

      const phonePreview = dialog.getByRole("region", {
        name: "Phone video preview",
      });
      await dialog.getByRole("radio", { name: "Off", exact: true }).click();
      await expect(phonePreview).toHaveCount(0);

      await dialog.getByRole("radio", { name: "Mini", exact: true }).click();
      await expect(phonePreview).toBeVisible();
      await expectNoHorizontalOverflow(page);

      if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
        await expectPageAxeClean(page);
      }

      await dialog
        .getByRole("radio", { name: "Workspace", exact: true })
        .click();
      await expect(
        dialog.getByRole("region", { name: "Video monitor" }),
      ).toBeVisible();
      await expectNoHorizontalOverflow(page);

      await dialog
        .getByRole("radio", { name: "Controls", exact: true })
        .click();
      await expect(
        dialog.getByRole("region", { name: "Phone video controls" }),
      ).toBeVisible();

      await page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();
      expect(pageErrors).toEqual([]);
    });
  });
});
