import {
  devices,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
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
  fulfillVideoRenderJob,
  TINY_PNG,
} from "./videoStudioFixtures";

// Borrow phone viewport and touch traits without overriding each project's pinned engine.
const { defaultBrowserType: _phoneEngine, ...phone } = devices["iPhone 13"];

const SUBPIXEL_TOLERANCE = 1;
const MIN_TOUCH_PX = 43.5;
const MIN_DESKTOP_TIME_INPUT_PX = 200;
const GB = 1024 ** 3;
const MB = 1024 ** 2;
const LONG_SPACED_LOWER_THIRD_NAME =
  "Dr. Montgomery Abernathy-Fitzwilliam III (Senior Host Guest)";
const LONG_UNBROKEN_BROLL_PATH =
  "broll/StudioB_Roll_SonyFX30_4K_UnbrokenFilename_Take04_ColorGraded_Final.mp4";
const LONG_UNBROKEN_STILL_PATH =
  "stills/Architecture_Diagram_Overview_HighRes_2026_12_Final_v12_Annotated.png";
const EDIT_LT_LABEL = `Edit lower third ${LONG_SPACED_LOWER_THIRD_NAME}, 12:35 to 13:46`;
const EDIT_BROLL_LABEL = `Edit b-roll ${LONG_UNBROKEN_BROLL_PATH.split("/").at(-1)}, 2:05 to 3:25`;
const LONG_NAME_OVERLAYS = [
  {
    id: "ov-lt-long",
    kind: "lower_third" as const,
    start_sec: 754.5,
    end_sec: 825.8,
    duration_sec: 71.3,
    ref: "speaker-1",
    z: 1,
    fade_sec: 0.25,
    name: LONG_SPACED_LOWER_THIRD_NAME,
    subtitle: "Principal Distributed Systems Architect & Keynote Speaker",
    align: "center" as const,
  },
  {
    id: "ov-broll-long",
    kind: "broll" as const,
    start_sec: 125.4,
    end_sec: 204.9,
    duration_sec: 79.5,
    source_start: 63.2,
    ref: "broll-1",
    media_path: LONG_UNBROKEN_BROLL_PATH,
    z: 0,
  },
  {
    id: "ov-still-long",
    kind: "still" as const,
    start_sec: 300.1,
    end_sec: 312.7,
    duration_sec: 12.6,
    ref: "still-1",
    media_path: LONG_UNBROKEN_STILL_PATH,
    z: 2,
  },
];

async function openOverlaysTabAt200Pct(
  page: Page,
  isPhone: boolean,
): Promise<Locator> {
  await openHostProject(page);
  await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
  });
  await page.getByRole("button", { name: "Video", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Video studio" });
  await expect(dialog).toBeVisible();
  if (isPhone)
    await dialog.getByRole("radio", { name: "Workspace", exact: true }).click();
  await dialog.getByRole("tab", { name: "Overlays", exact: true }).click();
  const region = dialog.getByRole("region", { name: "Video overlays" });
  await expect(region).toBeVisible();
  return region;
}

async function fillBrollInputs(
  form: Locator,
  mediaPath: string,
): Promise<void> {
  for (const [k, v] of [
    ["File", mediaPath],
    ["Start", "12:34.5"],
    ["End", "13:45.8"],
    ["Start in clip", "1:23.4"],
  ] as const) {
    await form.getByLabel(k, { exact: true }).fill(v);
  }
}

async function expectOverlaysGeometryClean(
  page: Page,
  overlaysRegion: Locator,
  options: {
    readonly hasClipStart?: boolean;
    readonly minTimeInputWidthPx?: number;
    readonly minTouchPx?: number;
  } = {},
): Promise<void> {
  await expectNoHorizontalOverflow(page);
  const timeLabels = options.hasClipStart
    ? ["Start", "End", "Start in clip"]
    : ["Start", "End"];
  const { minTimeInputWidthPx } = options;
  const { problems, timeCount } = await overlaysRegion.evaluate(
    (reg, cfg) => {
      const rr = reg.getBoundingClientRect();
      const errs: string[] = [];
      const nodes = reg.querySelectorAll(
        "section, form, div, ul, li, p, span, label, input, select, button, h3, h4",
      );
      for (const node of nodes) {
        const el = node as HTMLElement;
        const r = el.getBoundingClientRect();
        if (r.width === 0 && r.height === 0) continue;
        const cs = getComputedStyle(el);
        if (
          el.scrollWidth > el.clientWidth + 1 &&
          el.tagName !== "INPUT" &&
          cs.overflowX !== "auto" &&
          cs.overflowX !== "scroll"
        ) {
          errs.push(`scrollX:${el.tagName}.${el.className}`);
        }
        if (
          el.scrollHeight > el.clientHeight + 1 &&
          cs.overflowY !== "auto" &&
          cs.overflowY !== "scroll"
        ) {
          errs.push(`scrollY:${el.tagName}.${el.className}`);
        }
        if (r.right > rr.right + 1 || r.left < rr.left - 1) {
          errs.push(`outsideRegion:${el.tagName}.${el.className}`);
        }
        if (el.parentElement) {
          const pr = el.parentElement.getBoundingClientRect();
          if (r.right > pr.right + 1 || r.left < pr.left - 1) {
            errs.push(`outsideParent:${el.tagName}.${el.className}`);
          }
        }
      }
      const controls = [
        ...reg.querySelectorAll("button, input, select"),
      ].filter((n) => {
        const r = n.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      });
      for (let i = 0; i < controls.length; i += 1) {
        const a = controls[i]!.getBoundingClientRect();
        for (let j = i + 1; j < controls.length; j += 1) {
          const b = controls[j]!.getBoundingClientRect();
          const ix = Math.min(a.right, b.right) - Math.max(a.left, b.left);
          const iy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
          if (ix > 2 && iy > 2) {
            errs.push(
              `overlap:${controls[i]!.tagName}/${controls[j]!.tagName}`,
            );
          }
        }
      }
      let checkedTimes = 0;
      for (const lbl of reg.querySelectorAll("label.video-overlays-field")) {
        const title = lbl.querySelector("span")?.textContent?.trim();
        if (!title || !cfg.labels.includes(title)) continue;
        const inp = lbl.querySelector("input");
        if (!inp) continue;
        checkedTimes += 1;
        if (inp.scrollWidth > inp.clientWidth + 1) {
          errs.push(`timeClip:${title}(${inp.scrollWidth}>${inp.clientWidth})`);
        }
        const w = inp.getBoundingClientRect().width;
        if (cfg.minW !== null && w < cfg.minW) {
          errs.push(`timeWidth:${title}(${Math.round(w)}<${cfg.minW})`);
        }
      }
      return { problems: errs, timeCount: checkedTimes };
    },
    { labels: timeLabels, minW: minTimeInputWidthPx ?? null },
  );
  expect(problems, "200% Overlays DOM geometry violations").toEqual([]);
  expect(timeCount).toBeGreaterThanOrEqual(timeLabels.length);

  const kinds = overlaysRegion
    .getByRole("radiogroup", { name: "Overlay kind" })
    .getByRole("radio");
  if (options.minTouchPx !== undefined) expect(await kinds.count()).toBe(3);
  for (let i = 0; i < (options.minTouchPx !== undefined ? 3 : 0); i += 1) {
    expect(
      (await kinds.nth(i).boundingBox())?.height ?? 0,
    ).toBeGreaterThanOrEqual(options.minTouchPx!);
  }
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

    test("enforces single overlay row on phone viewports with Single row pill, no Row field, and a hint that Save moves an overlay to row 1 on Chromium and WebKit", async ({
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
      await expect(
        overlaysRegion.getByLabel("Row", { exact: true }),
      ).toHaveCount(0);

      await overlaysRegion
        .getByRole("combobox", { name: "Person", exact: true })
        .selectOption({ index: 1 });
      await overlaysRegion.getByLabel("Start", { exact: true }).fill("0:06");
      await overlaysRegion.getByLabel("End", { exact: true }).fill("10");
      await overlaysRegion
        .getByRole("button", { name: "Add overlay", exact: true })
        .click();

      await expect.poll(() => stub.overlayCommandCalls.length).toBe(1);
      expect(stub.overlayCommandCalls[0]).toMatchObject({
        type: "AddOverlay",
        payload: { z: 0 },
      });
      await expect(overlaysRegion.getByText(/ · 0:06 to 0:10$/)).toBeVisible();

      await overlaysRegion
        .getByRole("button", {
          name: "Edit lower third Someone not in this episode, 0:01 to 0:05",
          exact: true,
        })
        .click();
      const editForm = overlaysRegion.getByRole("form", {
        name: "Edit lower third Someone not in this episode, 0:01 to 0:05",
      });
      await expect(editForm.getByLabel("Row", { exact: true })).toHaveCount(0);
      await expect(
        editForm.getByText(
          "On a phone, overlays share one row. Save moves this one to row 1, at the bottom.",
        ),
      ).toBeVisible();

      if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
        await expectPageAxeClean(page);
      }

      await editForm.getByRole("button", { name: "Save", exact: true }).click();
      await expect.poll(() => stub.overlayCommandCalls.length).toBe(2);
      expect(stub.overlayCommandCalls[1]).toEqual({
        type: "UpdateOverlay",
        payload: { overlay_id: "ov-high", z: 0 },
      });
      await expect(
        overlaysRegion.getByText("Someone not in this episode · 0:01 to 0:05", {
          exact: true,
        }),
      ).toBeVisible();

      await expectNoHorizontalOverflow(page);
      expect(pageErrors).toEqual([]);
    });

    test("wraps Overlays segmented controls, font picker, and m:ss.s fields cleanly at 200% text on phone 390x844 on Chromium and WebKit", async ({
      page,
      browserName,
    }) => {
      const pageErrors: Error[] = [];
      page.on("pageerror", (error) => pageErrors.push(error));

      await enableVideoCapabilityAndStubApi(page, {
        initialOverlays: LONG_NAME_OVERLAYS,
      });

      const overlaysRegion = await openOverlaysTabAt200Pct(page, true);

      await overlaysRegion
        .getByRole("button", { name: EDIT_BROLL_LABEL, exact: true })
        .click();
      await overlaysRegion
        .getByRole("radio", { name: "B-Roll", exact: true })
        .click();
      await fillBrollInputs(
        overlaysRegion.getByRole("form", { name: "Add video overlay" }),
        LONG_UNBROKEN_BROLL_PATH,
      );

      await expectOverlaysGeometryClean(page, overlaysRegion, {
        hasClipStart: true,
        minTouchPx: MIN_TOUCH_PX,
      });
      if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
        await expectPageAxeClean(page);
      }
      expect(pageErrors).toEqual([]);
    });
  });

  test("renders Overlays tab cleanly at 200% text on desktop 1280x800 and 1024x768 with long names and m:ss.s time inputs on Chromium and WebKit", async ({
    page,
    browserName,
  }) => {
    const pageErrors: Error[] = [];
    page.on("pageerror", (error) => pageErrors.push(error));

    const stub = await enableVideoCapabilityAndStubApi(page, {
      initialOverlays: LONG_NAME_OVERLAYS,
    });

    for (const vp of [
      { width: 1280, height: 800 },
      { width: 1024, height: 768 },
    ]) {
      await page.setViewportSize(vp);
      const overlaysRegion = await openOverlaysTabAt200Pct(page, false);
      for (const summary of [
        LONG_SPACED_LOWER_THIRD_NAME,
        LONG_UNBROKEN_BROLL_PATH.split("/").at(-1)!,
        LONG_UNBROKEN_STILL_PATH.split("/").at(-1)!,
      ]) {
        await expect(overlaysRegion.getByText(summary)).toBeVisible();
      }

      // Open Lower third edit form, inspect m:ss.s + wide text fields, and save an edit.
      await overlaysRegion
        .getByRole("button", { name: EDIT_LT_LABEL, exact: true })
        .click();
      const editLtForm = overlaysRegion.getByRole("form", {
        name: EDIT_LT_LABEL,
      });
      await expect(editLtForm).toBeVisible();
      await expect(editLtForm.getByLabel("Name", { exact: true })).toHaveValue(
        LONG_SPACED_LOWER_THIRD_NAME,
      );
      await expectOverlaysGeometryClean(page, overlaysRegion, {
        hasClipStart: false,
        minTimeInputWidthPx: MIN_DESKTOP_TIME_INPUT_PX,
      });

      if (vp.width === 1024) {
        const beforeCount = stub.overlayCommandCalls.length;
        await editLtForm.getByLabel("Start", { exact: true }).fill("12:30.5");
        await editLtForm
          .getByRole("button", { name: "Save", exact: true })
          .click();
        await expect
          .poll(() => stub.overlayCommandCalls.length)
          .toBe(beforeCount + 1);
        expect(stub.overlayCommandCalls[beforeCount]).toMatchObject({
          type: "TrimOverlay",
          payload: { overlay_id: "ov-lt-long", start: 750.5 },
        });
      }

      const addForm = overlaysRegion.getByRole("form", {
        name: "Add video overlay",
      });
      if (vp.width === 1024) {
        const beforeAdd = stub.overlayCommandCalls.length;
        await addForm
          .getByRole("combobox", { name: "Person", exact: true })
          .selectOption({ index: 1 });
        for (const [k, v] of [
          ["Start", "14:00.5"],
          ["End", "14:12.5"],
          ["Row", "3"],
          ["Name", LONG_SPACED_LOWER_THIRD_NAME],
        ] as const) {
          await addForm.getByLabel(k, { exact: true }).fill(v);
        }
        await addForm
          .getByRole("button", { name: "Add overlay", exact: true })
          .click();
        await expect
          .poll(() => stub.overlayCommandCalls.length)
          .toBe(beforeAdd + 1);
        expect(stub.overlayCommandCalls[beforeAdd]).toMatchObject({
          type: "AddOverlay",
          payload: {
            kind: "lower_third",
            start: 840.5,
            end: 852.5,
            z: 2,
            name: LONG_SPACED_LOWER_THIRD_NAME,
          },
        });
      }

      // Open B-Roll edit form and test B-Roll Add form with m:ss.s values + long path.
      await overlaysRegion
        .getByRole("button", { name: EDIT_BROLL_LABEL, exact: true })
        .click();
      await overlaysRegion
        .getByRole("radio", { name: "Still", exact: true })
        .click();
      await overlaysRegion
        .getByRole("radio", { name: "B-Roll", exact: true })
        .click();

      await fillBrollInputs(addForm, LONG_UNBROKEN_BROLL_PATH);
      await addForm.getByLabel("Row", { exact: true }).fill("3");

      await expectOverlaysGeometryClean(page, overlaysRegion, {
        hasClipStart: true,
        minTimeInputWidthPx: MIN_DESKTOP_TIME_INPUT_PX,
      });

      if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
        await expectPageAxeClean(page);
      }
    }
    expect(pageErrors).toEqual([]);
  });

  test("recovers Export readiness via Retry and forwards optional output_path on Export video on Chromium and WebKit", async ({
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
        await fulfillVideoRenderJob(page, route, {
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
          warnings: [],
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
        name: "Check again",
        exact: true,
      }),
    ).toBeVisible();
    await expect(exportRegion.getByRole("alert")).toHaveCount(0);

    await exportRegion.getByLabel("File name").fill("episode-final.mp4");
    await exportRegion
      .getByRole("button", { name: "Export video", exact: true })
      .click();

    await expect.poll(() => renderPayloads.length).toBe(1);
    expect(renderPayloads[0]).toMatchObject({
      preset_id: "youtube_1080p",
      output_path: "episode-final.mp4",
    });
    await expect(
      exportRegion.getByText("Exported episode-final.mp4 (102 KB, 2:01).", {
        exact: true,
      }),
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
