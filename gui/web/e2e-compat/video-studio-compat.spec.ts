import { devices, expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "../e2e/axe";
import { openHostProject } from "../e2e/overlayReachability";
import { ownsStudioAxe } from "../e2e/studioAxeOwnership";
import {
  enableVideoCapabilityAndStubApi,
  framedProgram,
} from "./videoStudioFixtures";

// Borrow phone viewport and touch traits without overriding each project's pinned engine.
const { defaultBrowserType: _phoneEngine, ...phone } = devices["iPhone 13"];

/** Subpixel rounding can place a right edge a fraction past the viewport. */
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

  test("opens Video studio sheet, switches tabs, previews a camera while Alt+1 is held, closes on Escape, and passes axe on Chromium and WebKit", async ({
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

    const deck = dialog.getByRole("group", {
      name: "Program switching controls",
    });
    await expect(deck).toBeVisible();
    const preview = dialog.getByText(/^Previewing Host camera/);
    await page.keyboard.down("Alt");
    await page.keyboard.down("Digit1");
    await expect(preview).toBeVisible();
    await page.keyboard.up("Digit1");
    await page.keyboard.up("Alt");
    await expect(preview).toBeHidden();
    await expect(dialog).toBeVisible();

    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    expect(pageErrors).toEqual([]);
  });

  test("exercises Monitor preview preparation, live lower-third overlay, and Reframe crop, captions, and arrow keys on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    const stub = await enableVideoCapabilityAndStubApi(page, {
      prepareState: "building",
      initialOverlays: [
        {
          id: "ov-1",
          kind: "lower_third",
          start_sec: 0,
          end_sec: 5,
          duration_sec: 5,
          ref: "speaker-1",
          z: 0,
          fade_sec: 0,
          display_name: "Host",
        },
      ],
    });
    await openHostProject(page);

    await page.getByRole("button", { name: "Video", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Video studio" });
    await expect(dialog).toBeVisible();

    const monitorRegion = dialog.getByRole("region", { name: "Video monitor" });
    await expect(monitorRegion).toBeVisible();

    const stage = monitorRegion.locator(".video-monitor-stage");
    await expect(stage).toBeVisible();
    const overlaysLayer = stage.locator(".video-monitor-overlays");
    await expect(overlaysLayer).toBeVisible();
    await expect(
      overlaysLayer.locator(
        '.video-monitor-overlay-picture[data-overlay-kind="lower_third"]',
      ),
    ).toBeVisible();

    const overlaysToggle = monitorRegion.getByRole("button", {
      name: "Overlays",
      exact: true,
    });
    await expect(overlaysToggle).toHaveAttribute("aria-pressed", "true");
    await overlaysToggle.click();
    await expect(overlaysToggle).toHaveAttribute("aria-pressed", "false");
    await expect(overlaysLayer).toHaveCount(0);
    await overlaysToggle.click();
    await expect(overlaysToggle).toHaveAttribute("aria-pressed", "true");
    await expect(overlaysLayer).toBeVisible();

    const progress = monitorRegion.getByRole("progressbar", {
      name: "Preparing video",
    });
    await expect(progress).toBeVisible();
    await monitorRegion
      .getByRole("button", { name: "Cancel preparing video", exact: true })
      .click();
    await expect(progress).toHaveCount(0);
    await monitorRegion
      .getByRole("button", { name: "Prepare video", exact: true })
      .click();
    await expect(progress).toBeVisible();
    expect(stub.prepareCalls.at(-1)?.payload.retry).toBe(true);
    stub.prepareState = "ready";
    await expect(progress).toHaveCount(0);

    await monitorRegion
      .getByRole("button", { name: "Reframe", exact: true })
      .click();
    await expect(
      dialog.getByRole("tab", { name: "Reframe", exact: true }),
    ).toHaveAttribute("aria-selected", "true");

    const reframeRegion = dialog.getByRole("region", {
      name: "Video reframe and captions",
    });
    await expect(reframeRegion).toBeVisible();
    await expect(
      reframeRegion
        .getByRole("group", { name: "Reframe camera" })
        .getByRole("button", { name: "Host camera", exact: true }),
    ).toHaveAttribute("aria-pressed", "true");

    const aspectGroup = reframeRegion.getByRole("group", {
      name: "Reframe aspect",
    });
    const cropBox = reframeRegion.locator(".video-reframe-crop-box");
    await aspectGroup
      .getByRole("button", { name: "16:9", exact: true })
      .click();
    await expect(cropBox).toHaveAttribute("style", /--crop-width:\s*100\.00%/);
    await aspectGroup
      .getByRole("button", { name: "9:16", exact: true })
      .click();
    await expect(cropBox).toHaveAttribute("style", /--crop-width:\s*31\.60%/);

    const captionPreview = cropBox.locator(".video-reframe-caption-picture");
    const captionsOnButton = reframeRegion.getByRole("button", {
      name: "Captions on",
      exact: true,
    });
    await expect(captionsOnButton).toHaveAttribute("aria-pressed", "true");
    await expect(captionPreview).toBeVisible();
    await captionsOnButton.click();
    const captionsOffButton = reframeRegion.getByRole("button", {
      name: "Captions off",
      exact: true,
    });
    await expect(captionsOffButton).toHaveAttribute("aria-pressed", "false");
    await expect(captionPreview).toHaveCount(0);
    await captionsOffButton.click();
    await expect(captionsOnButton).toHaveAttribute("aria-pressed", "true");
    await expect(captionPreview).toBeVisible();

    const cropSlider = reframeRegion.getByRole("slider", {
      name: "Crop frame controls",
    });
    await cropSlider.focus();
    await cropSlider.press("ArrowRight");
    await expect(
      reframeRegion.locator(".video-reframe-readout").first(),
    ).toContainText("cx=0.55");

    await expectNoHorizontalOverflow(page);
    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }
    expect(pageErrors).toEqual([]);
  });

  test("fills overlay playhead/speaker quick-picks, saves an inline edit, and jumps to Monitor on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    const stub = await enableVideoCapabilityAndStubApi(page, {
      initialOverlays: [
        {
          id: "ov-1",
          kind: "lower_third",
          start_sec: 2,
          end_sec: 6,
          duration_sec: 4,
          ref: "speaker-1",
          z: 0,
        },
      ],
    });
    await openHostProject(page);

    await page.getByRole("button", { name: "Video", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Video studio" });
    await expect(dialog).toBeVisible();

    await dialog.getByRole("tab", { name: "Overlays", exact: true }).click();
    const overlaysRegion = dialog.getByRole("region", {
      name: "Video overlays",
    });
    await expect(overlaysRegion).toBeVisible();

    const addForm = overlaysRegion.locator(
      'form[aria-label="Add video overlay"]',
    );
    await addForm
      .getByRole("button", { name: "Use playhead", exact: true })
      .click();
    await expect(addForm.getByLabel("Start (s)")).toHaveValue("0.0");
    await expect(addForm.getByLabel("End (s)")).toHaveValue("4.0");

    const quickPick = addForm.getByRole("group", {
      name: "Speaker quick-pick",
    });
    const firstSpeakerButton = quickPick.getByRole("button").first();
    const expectedSpeaker = (await firstSpeakerButton.innerText()).trim();
    await firstSpeakerButton.click();
    await expect(addForm.getByLabel("Speaker ID")).toHaveValue(expectedSpeaker);

    await overlaysRegion
      .getByRole("button", { name: "Edit overlay ov-1", exact: true })
      .click();
    const editForm = overlaysRegion.locator(
      'form[aria-label="Edit overlay ov-1"]',
    );
    await expect(editForm).toBeVisible();
    await editForm.getByLabel("End (s)").fill("8.5");
    await editForm.getByRole("button", { name: "Save", exact: true }).click();
    await expect(editForm).toHaveCount(0);
    expect(stub.overlayCommandCalls).toEqual([
      {
        type: "TrimOverlay",
        payload: { overlay_id: "ov-1", end: 8.5 },
      },
    ]);
    await expect(
      overlaysRegion.getByRole("list", { name: "Overlay timeline items" }),
    ).toContainText("2.0s–8.5s");

    await expectNoHorizontalOverflow(page);
    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }

    await overlaysRegion
      .getByRole("button", {
        name: "Preview overlay ov-1 in Monitor",
        exact: true,
      })
      .click();
    await expect(
      dialog.getByRole("tab", { name: "Monitor", exact: true }),
    ).toHaveAttribute("aria-selected", "true");
    await expect(dialog.locator(".video-monitor-stage")).toBeVisible();

    await expectNoHorizontalOverflow(page);
    expect(pageErrors).toEqual([]);
  });

  test("scans Riverside folder, shows Cameras badges, Monitor framing/filmstrip sprites, and hydrates Reframe framing and captions on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    const stub = await enableVideoCapabilityAndStubApi(page, {
      programVideo: framedProgram(
        { aspect: "9:16", cx: 0.35, cy: 0.25, zoom: 1.4 },
        { captions: { enabled: false, style_id: "bold_gold", max_lines: 1 } },
      ),
    });
    await openHostProject(page);

    await page.getByRole("button", { name: "Video", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Video studio" });
    await expect(dialog).toBeVisible();

    await dialog.getByRole("tab", { name: "Cameras", exact: true }).click();
    const camerasRegion = dialog.getByRole("region", {
      name: "Video cameras",
    });
    await expect(camerasRegion).toBeVisible();
    await expect(camerasRegion.getByText("9:16 · 1.40x")).toBeVisible();
    await expect(camerasRegion.getByText("Rotated 90°")).toBeVisible();

    const discoverGroup = camerasRegion.getByRole("group", {
      name: "Discover vendor folder",
    });
    await discoverGroup.getByLabel("Vendor folder").fill("imports/riverside");
    await discoverGroup
      .getByRole("button", { name: "Scan folder", exact: true })
      .click();
    await expect(
      discoverGroup.getByText("Riverside", { exact: true }),
    ).toBeVisible();
    await expect(
      discoverGroup.getByText("Audio only — no video files."),
    ).toBeVisible();
    expect(stub.folderDiscoverCalls).toHaveLength(1);

    await discoverGroup
      .getByRole("button", {
        name: "Use Alice group 1 for import",
        exact: true,
      })
      .click();
    await expect(camerasRegion.getByLabel("Camera files")).toHaveValue(
      /imports\/riverside\/Alice_video\.mp4/,
    );
    await expect(
      camerasRegion
        .getByRole("group", { name: "Follows", exact: true })
        .getByRole("button", { name: "guest", exact: true }),
    ).toHaveAttribute("aria-pressed", "true");

    await dialog.getByRole("tab", { name: "Monitor", exact: true }).click();
    const monitorRegion = dialog.getByRole("region", { name: "Video monitor" });
    await expect(
      monitorRegion.locator('.video-monitor-media[data-framed="true"]').first(),
    ).toBeVisible();
    const spriteTile = monitorRegion
      .locator('.video-filmstrip-tile[data-has-image="true"]')
      .first();
    await expect(spriteTile).toBeVisible();
    await expect(spriteTile).toHaveAttribute(
      "style",
      /\/api\/video\/assets\/.*sprites\//,
    );

    await dialog.getByRole("tab", { name: "Reframe", exact: true }).click();
    const reframeRegion = dialog.getByRole("region", {
      name: "Video reframe and captions",
    });
    await expect(
      reframeRegion
        .getByRole("group", { name: "Reframe aspect" })
        .getByRole("button", { name: "9:16", exact: true }),
    ).toHaveAttribute("aria-pressed", "true");
    await expect(
      reframeRegion.locator(".video-reframe-readout").first(),
    ).toContainText("cx=0.35 cy=0.25 zoom=1.40x");
    await expect(
      reframeRegion.getByRole("button", { name: "Captions off", exact: true }),
    ).toHaveAttribute("aria-pressed", "false");
    await expect(
      reframeRegion.getByText("1 lines", { exact: true }),
    ).toBeVisible();
    await expect(
      reframeRegion.getByText("Saved captions (off, bold_gold, 1 lines)."),
    ).toBeVisible();

    await expectNoHorizontalOverflow(page);
    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }
    expect(pageErrors).toEqual([]);
  });

  test("renders Export video and social clip with Burn captions, and prefills Segments reclaim then opens Monitor on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    const stub = await enableVideoCapabilityAndStubApi(page, {
      socialClips: [
        {
          id: "clip-hook",
          start: 2,
          end: 12,
          approved: true,
          title_suggestion: "Best hook",
        },
      ],
    });
    await openHostProject(page);

    await page.getByRole("button", { name: "Video", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Video studio" });
    await expect(dialog).toBeVisible();

    await dialog.getByRole("tab", { name: "Export", exact: true }).click();
    const exportRegion = dialog.getByRole("region", { name: "Video export" });
    await expect(exportRegion).toBeVisible();

    await exportRegion
      .getByRole("button", { name: "Render video", exact: true })
      .click();
    await expect(
      exportRegion.getByText(
        /Rendered youtube_1080p to export\/youtube_1080p\.mp4/,
      ),
    ).toBeVisible();
    expect(stub.exportRenderCalls).toHaveLength(1);

    const clipsGroup = exportRegion.getByRole("group", {
      name: "Episode social clips",
    });
    await clipsGroup.getByRole("button", { name: /Best hook/ }).click();
    await expect(exportRegion.getByLabel("Clip ID")).toHaveValue("clip-hook");

    const burnBtn = exportRegion.getByRole("button", {
      name: "Burn captions",
      exact: true,
    });
    await burnBtn.click();
    await expect(burnBtn).toHaveAttribute("aria-pressed", "true");
    await exportRegion
      .getByRole("button", { name: "Render social clip", exact: true })
      .click();
    await expect(
      exportRegion.getByText(
        /Rendered social clip clip-hook to export\/clips\/clip-hook\.mp4.*burned in/,
      ),
    ).toBeVisible();
    expect(stub.socialClipRenderCalls).toHaveLength(1);
    expect(stub.socialClipRenderCalls[0]?.payload).toMatchObject({
      clip_id: "clip-hook",
      burn_captions: true,
    });

    await dialog.getByRole("tab", { name: "Segments", exact: true }).click();
    const segmentsRegion = dialog.getByRole("region", {
      name: "Video segment landing",
    });
    await expect(segmentsRegion).toBeVisible();
    await segmentsRegion
      .getByRole("button", { name: "Use segment #0 for reclaim" })
      .click();
    await expect(segmentsRegion.getByLabel("Take ID")).toHaveValue("take-1");
    await expect(segmentsRegion.getByLabel("Segment index")).toHaveValue("0");

    await segmentsRegion
      .getByRole("button", { name: "Open in Monitor", exact: true })
      .click();
    await expect(
      dialog.getByRole("tab", { name: "Monitor", exact: true }),
    ).toHaveAttribute("aria-selected", "true");
    await expect(dialog.locator(".video-monitor-stage")).toBeVisible();

    await expectNoHorizontalOverflow(page);
    if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
      await expectPageAxeClean(page);
    }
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

      const moreButton = page
        .getByRole("group", { name: "Edit actions" })
        .getByRole("button", { name: "More" });
      await expect(moreButton).toBeVisible();

      const videoBox = await videoButton.boundingBox();
      const moreBox = await moreButton.boundingBox();
      expect(videoBox).not.toBeNull();
      expect(moreBox).not.toBeNull();
      expect(videoBox!.width).toBeGreaterThanOrEqual(44);
      expect(videoBox!.height).toBeGreaterThanOrEqual(44);
      expect(videoBox!.x).toBeGreaterThanOrEqual(0);
      expect(videoBox!.y).toBeGreaterThanOrEqual(0);
      expect(videoBox!.x + videoBox!.width).toBeLessThanOrEqual(390);
      expect(videoBox!.y + videoBox!.height).toBeLessThanOrEqual(664);

      const intersects = (
        a: NonNullable<typeof videoBox>,
        b: NonNullable<typeof videoBox>,
      ) =>
        a.x < b.x + b.width &&
        a.x + a.width > b.x &&
        a.y < b.y + b.height &&
        a.y + a.height > b.y;

      expect(intersects(videoBox!, moreBox!)).toBe(false);

      const cornerBox = await page.locator(".edit-corner").boundingBox();
      if (cornerBox) {
        expect(intersects(videoBox!, cornerBox)).toBe(false);
      }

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

    test("Auto-frame crops the show in the Phone preview, and a picked camera shows its crop box on Chromium and WebKit", async ({
      page,
      browserName,
    }) => {
      const pageErrors: Error[] = [];
      page.on("pageerror", (error) => pageErrors.push(error));

      const stub = await enableVideoCapabilityAndStubApi(page);
      await openHostProject(page);

      await page.getByRole("button", { name: "Video", exact: true }).click();
      const dialog = page.getByRole("dialog", { name: "Video studio" });
      await expect(dialog).toBeVisible();

      await dialog.getByRole("radio", { name: "Mini", exact: true }).click();
      const previewStage = dialog.locator(".phone-video-preview-stage");
      const phoneCropBox = dialog.locator(".phone-video-crop-box");
      await expect(previewStage).toBeVisible();
      const picture = previewStage.locator(".video-monitor-media");
      await expect(picture).toHaveCount(1);
      await expect(picture).not.toHaveAttribute("data-framed", "true");
      await expect(phoneCropBox).toHaveCount(0);

      const stageBox = await previewStage.boundingBox();
      expect(stageBox).not.toBeNull();
      expect(stageBox!.height).toBeGreaterThan(0);
      expect(stageBox!.width / stageBox!.height).toBeCloseTo(16 / 9, 1);

      await dialog
        .getByRole("button", { name: "Auto-frame", exact: true })
        .click();
      await expect.poll(() => stub.framingCommandCalls.length).toBe(1);
      expect(stub.autoReframeCalls).toHaveLength(1);
      expect(stub.framingCommandCalls[0]?.payload).toMatchObject({
        camera_id: "cam-a",
        framing: { cx: 0.42, cy: 0.31, zoom: 1.35 },
      });
      await expect(
        dialog.getByText(/Found a face in 22 of 24 frames\./),
      ).toBeVisible();
      // The new crop is the picture itself while the preview plays the show.
      await expect(picture).toHaveAttribute("data-framed", "true");
      await expect(phoneCropBox).toHaveCount(0);

      await dialog
        .getByRole("radiogroup", { name: "Camera to reframe" })
        .getByRole("radio", { name: "Host camera", exact: true })
        .click();
      await expect(phoneCropBox).toHaveAttribute("data-auto-framed", "true");
      const cropBox = await phoneCropBox.boundingBox();
      expect(cropBox).not.toBeNull();
      expect(cropBox!.width).toBeGreaterThan(0);
      expect(cropBox!.height).toBeGreaterThan(0);

      await expectNoHorizontalOverflow(page);
      if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
        await expectPageAxeClean(page);
      }
      expect(pageErrors).toEqual([]);
    });
  });
});
