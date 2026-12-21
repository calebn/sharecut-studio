import { devices, expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "../e2e/axe";
import { openHostProject } from "../e2e/overlayReachability";
import { ownsStudioAxe } from "../e2e/studioAxeOwnership";
import { enableVideoCapabilityAndStubApi } from "./videoStudioFixtures";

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

  test("exercises Monitor proxy build, live lower-third overlay, and Reframe crop, captions, and arrow keys on Chromium and WebKit", async ({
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
        '.video-monitor-overlay-layer--lower-third[data-overlay-kind="lower_third"]',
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

    const manifestCountBeforeBuild = stub.manifestFetchCount;
    await monitorRegion
      .getByRole("button", { name: "Build proxies", exact: true })
      .click();
    const proxyStatus = monitorRegion.locator(".video-monitor-proxy-status");
    await expect(proxyStatus).toBeVisible();
    await expect(proxyStatus).toContainText("1 built");
    expect(stub.proxyBuildCalls).toHaveLength(1);
    expect(stub.manifestFetchCount).toBeGreaterThan(manifestCountBeforeBuild);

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

    const captionPreview = cropBox.locator(".video-reframe-caption-preview");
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

  test("fills overlay playhead/speaker quick-picks, saves inline PATCH edit, and jumps to Monitor on Chromium and WebKit", async ({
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
    await expect(addForm.getByLabel("Display name")).toHaveValue(
      expectedSpeaker,
    );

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
    expect(stub.overlayPatchCalls).toHaveLength(1);
    expect(stub.overlayPatchCalls[0]?.overlayId).toBe("ov-1");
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
  });
});
