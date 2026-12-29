import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "../e2e/axe";
import { openHostProject } from "../e2e/overlayReachability";
import { type BrowserName, ownsStudioAxe } from "../e2e/studioAxeOwnership";
import {
  DEFAULT_STUDIO_PROGRAM,
  enableVideoCapabilityAndStubApi,
  STUDIO_CAMERAS,
} from "./videoStudioFixtures";

const SUBPIXEL_TOLERANCE = 1;
const LONG_SPACED_CAMERA =
  "Host Overhead Main Camera Sony FX30 Studio Angle Wide With Boom Reference";
const LONG_UNBROKEN_CAMERA =
  "Cam_Studio_Overhead_Main_FX30_4K_PrimaryAngle_Unbroken_01_LongIdentifier";

async function stubDesktopLongCameras(
  page: Page,
  fourCameras = false,
): Promise<void> {
  const baseCams = DEFAULT_STUDIO_PROGRAM.cameras;
  const programCameras = [
    { ...baseCams[0], label: LONG_SPACED_CAMERA },
    { ...baseCams[1], label: LONG_UNBROKEN_CAMERA },
    ...(fourCameras
      ? [
          {
            ...baseCams[0],
            id: "cam-3",
            label: "Close Up Side Angle Presenter Lens",
            media_ids: ["media-3"],
            synced_media_ids: ["media-3"],
            proposed_starts: {},
          },
          {
            ...baseCams[1],
            id: "cam-4",
            label: "Cam_Tight_Reverse_Channel_04_UnbrokenTokenLabel",
            media_ids: ["media-4"],
            synced_media_ids: ["media-4"],
            proposed_starts: {},
          },
        ]
      : []),
  ];
  await enableVideoCapabilityAndStubApi(page, {
    programVideo: {
      ...DEFAULT_STUDIO_PROGRAM,
      cameras: programCameras,
    },
  });
  const ingestCameras = [
    { ...STUDIO_CAMERAS[0], label: LONG_SPACED_CAMERA },
    { ...STUDIO_CAMERAS[1], label: LONG_UNBROKEN_CAMERA },
    ...(fourCameras
      ? [
          {
            ...STUDIO_CAMERAS[0],
            camera_id: "cam-3",
            label: "Close Up Side Angle Presenter Lens",
            media: [
              {
                ...STUDIO_CAMERAS[0].media[0],
                media_id: "media-3",
                source_id: "src-3",
                quick_fp: "fp-cam-3",
                label:
                  "Camera 3 Long File Overhead_FX30_Primary_2026_Take_03.mp4",
              },
            ],
          },
          {
            ...STUDIO_CAMERAS[1],
            camera_id: "cam-4",
            label: "Cam_Tight_Reverse_Channel_04_UnbrokenTokenLabel",
            media: [
              {
                ...STUDIO_CAMERAS[1].media[0],
                media_id: "media-4",
                source_id: "src-4",
                quick_fp: "fp-cam-4",
                label:
                  "Cam_Tight_Reverse_Channel_04_LongUnbrokenFilename_Take01_4K.mp4",
              },
            ],
          },
        ]
      : []),
  ];
  await page.route(
    (url) => url.pathname === "/api/video/cameras",
    async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          visible: true,
          cameras: ingestCameras,
        }),
      });
    },
  );
}

async function collectHorizontalAndClipIssues(
  page: Page,
  label: string,
): Promise<string[]> {
  return page.evaluate((stepLabel) => {
    const issues: string[] = [];
    const containers = [
      ["documentElement", "html"],
      ["sys-sheet-scroll", ".sys-sheet-scroll"],
      ["video-workspace-panel", ".video-workspace-panel"],
      ["video-monitor", ".video-monitor"],
      ["video-program-panel", ".video-program-panel"],
      ["video-ingest-panel", ".video-ingest-panel"],
    ] as const;
    for (const [name, sel] of containers) {
      const el =
        sel === "html"
          ? document.documentElement
          : document.querySelector<HTMLElement>(sel);
      if (el && el.scrollWidth > el.clientWidth + 1) {
        issues.push(
          `${stepLabel}: ${name} scrollWidth=${el.scrollWidth} > clientWidth=${el.clientWidth}`,
        );
      }
    }

    const sheet = document.querySelector<HTMLElement>(".video-studio-sheet");
    const sheetRect = sheet?.getBoundingClientRect() ?? null;
    const vw = document.documentElement.clientWidth;
    const boundRight = sheetRect ? Math.min(sheetRect.right, vw) : vw;

    const scopes = [
      document.querySelector<HTMLElement>(".program-bar"),
      document.querySelector<HTMLElement>(".video-studio-sheet"),
    ];
    for (const scope of scopes) {
      if (!scope) continue;
      const scopeRect = scope.getBoundingClientRect();
      const limitRight = scope.classList.contains("program-bar")
        ? Math.min(scopeRect.right, vw)
        : boundRight;
      for (const el of scope.querySelectorAll<HTMLElement>(
        "button, select, input, textarea, strong, .pill, .ui-segmented, .video-monitor-slot, .video-monitor-slot-top, .video-program-tile-content, .video-program-live-banner, .video-ingest-card, .video-ingest-row, .video-ingest-field",
      )) {
        const rect = el.getBoundingClientRect();
        if (rect.width === 0 || rect.height === 0) continue;
        if (rect.right > limitRight + 1.5) {
          const text = el.textContent?.trim().slice(0, 32) ?? "";
          issues.push(
            `${stepLabel}: ${el.tagName.toLowerCase()}.${el.className} right=${Math.round(rect.right)} > limit=${Math.round(limitRight)} (${text})`,
          );
        }
        if (
          (el.matches(
            "button, select, .pill, .ui-segmented, .video-monitor-slot, .video-monitor-slot-label",
          ) ||
            el.classList.contains("video-program-tile-content")) &&
          el.scrollWidth > el.clientWidth + 2
        ) {
          const cs = getComputedStyle(el);
          if (cs.textOverflow !== "ellipsis" && cs.overflowX !== "auto") {
            const text = el.textContent?.trim().slice(0, 32) ?? "";
            issues.push(
              `${stepLabel}: clipped-x ${el.tagName.toLowerCase()}.${el.className} scrollW=${el.scrollWidth}>clientW=${el.clientWidth} (${text})`,
            );
          }
        }
        if (
          el.matches(
            ".video-monitor-slot, .video-monitor-slot-top, button, .ui-segmented",
          ) &&
          el.scrollHeight > el.clientHeight + 2
        ) {
          const text = el.textContent?.trim().slice(0, 32) ?? "";
          issues.push(
            `${stepLabel}: clipped-y ${el.tagName.toLowerCase()}.${el.className} scrollH=${el.scrollHeight}>clientH=${el.clientHeight} (${text})`,
          );
        }
      }
    }
    return issues;
  }, label);
}

async function collectSlotIssues(
  monitor: Locator,
  label: string,
): Promise<string[]> {
  const issues: string[] = [];
  const slots = monitor.locator(".video-monitor-slot:visible");
  const count = await slots.count();
  if (count === 0) {
    issues.push(`${label}: no visible slots`);
    return issues;
  }
  for (let i = 0; i < count; i += 1) {
    const slot = slots.nth(i);
    const slotBox = await slot.boundingBox();
    if (!slotBox) {
      issues.push(`${label}: slot ${i} missing boundingBox`);
      continue;
    }
    const pill = slot.locator(".video-monitor-slot-top > .pill");
    if ((await pill.count()) > 0 && (await pill.isVisible())) {
      const pillBox = await pill.boundingBox();
      if (pillBox) {
        if (
          pillBox.x + pillBox.width >
          slotBox.x + slotBox.width + SUBPIXEL_TOLERANCE
        ) {
          issues.push(
            `${label}: slot ${i} pill right ${Math.round(pillBox.x + pillBox.width)} > slot right ${Math.round(slotBox.x + slotBox.width)}`,
          );
        }
        if (
          pillBox.y + pillBox.height >
          slotBox.y + slotBox.height + SUBPIXEL_TOLERANCE
        ) {
          issues.push(
            `${label}: slot ${i} pill bottom ${Math.round(pillBox.y + pillBox.height)} > slot bottom ${Math.round(slotBox.y + slotBox.height)}`,
          );
        }
      }
    }
    const camSelect = slot.locator(".video-monitor-cam-select");
    if ((await camSelect.count()) > 0) {
      const camBox = await camSelect.boundingBox();
      if (!camBox) {
        issues.push(`${label}: slot ${i} cam-select missing boundingBox`);
      } else {
        if (camBox.width < 20) {
          issues.push(
            `${label}: slot ${i} cam-select width ${Math.round(camBox.width)} < 20`,
          );
        }
        if (
          camBox.x + camBox.width >
          slotBox.x + slotBox.width + SUBPIXEL_TOLERANCE
        ) {
          issues.push(
            `${label}: slot ${i} cam-select right ${Math.round(camBox.x + camBox.width)} > slot right ${Math.round(slotBox.x + slotBox.width)}`,
          );
        }
      }
    } else {
      const slotLabel = slot.locator(".video-monitor-slot-label");
      if ((await slotLabel.count()) > 0) {
        const labelBox = await slotLabel.boundingBox();
        if (!labelBox || labelBox.width < 20) {
          issues.push(
            `${label}: slot ${i} slot-label width ${Math.round(labelBox?.width ?? 0)} < 20`,
          );
        }
      }
    }
  }
  return issues;
}

async function auditDesktopStudioAt200Pct(
  page: Page,
  browserName: BrowserName,
  width: number,
  height: number,
): Promise<void> {
  const pageErrors: string[] = [];
  page.on("pageerror", (err) => {
    pageErrors.push(err.stack ?? err.message);
  });
  await page.setViewportSize({ width, height });
  await stubDesktopLongCameras(page, true);
  await openHostProject(page);
  await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
  });

  const allIssues: string[] = [];

  // Check inline Edit-stage ProgramBar before opening Video studio sheet.
  allIssues.push(
    ...(await collectHorizontalAndClipIssues(
      page,
      `${width}x${height} edit ProgramBar`,
    )),
  );

  // Exercise Live pin with long unbroken camera name on Edit ProgramBar.
  const playBtn = page.getByRole("button", { name: /^Play\b/ }).first();
  await expect(playBtn).toBeEnabled();
  await playBtn.click();
  const pauseBtn = page.getByRole("button", { name: /^Pause\b/ }).first();
  await expect(pauseBtn).toBeVisible();
  await page.keyboard.press("2");
  const livePill = page.locator(".program-bar").getByText(/Live · /);
  await expect(livePill.first()).toBeVisible();
  allIssues.push(
    ...(await collectHorizontalAndClipIssues(
      page,
      `${width}x${height} edit ProgramBar Live pin`,
    )),
  );
  await page
    .locator(".program-bar")
    .getByRole("button", { name: /^End\b/ })
    .first()
    .click();
  await pauseBtn.click();
  await expect(playBtn).toBeVisible();

  await page.getByRole("button", { name: "Video", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Video studio" });
  await expect(dialog).toBeVisible();

  const monitor = dialog.getByRole("region", { name: "Video monitor" });
  await expect(monitor).toBeVisible();
  const stage = monitor.locator(".video-monitor-stage");
  await expect(stage).toBeVisible();
  const layoutGroup = monitor.getByRole("group", { name: "Monitor layout" });

  const monitorLayouts = [
    ["Program", "single"],
    ["Single", "single"],
    ["Split", "split_2up"],
    ["3-up", "grid_3up"],
    ["4-up", "grid_4up"],
    ["PiP", "pip"],
  ] as const;

  for (const [layoutName, dataLayout] of monitorLayouts) {
    const layoutBtn = layoutGroup.getByRole("button", {
      name: layoutName,
      exact: true,
    });
    await layoutBtn.click();
    await expect(layoutBtn).toHaveAttribute("aria-pressed", "true");
    await expect(stage).toHaveAttribute("data-layout", dataLayout);
    allIssues.push(
      ...(await collectHorizontalAndClipIssues(
        page,
        `${width}x${height} Monitor ${layoutName} 16:9`,
      )),
    );
    allIssues.push(
      ...(await collectSlotIssues(
        monitor,
        `${width}x${height} Monitor ${layoutName} 16:9`,
      )),
    );
  }

  // Portrait 9:16 in 4-up and PiP puts maximum pressure on slot tops & angle strip.
  const aspectGroup = monitor.getByRole("group", {
    name: "Monitor aspect ratio",
  });
  await aspectGroup.getByRole("button", { name: "9:16", exact: true }).click();
  await expect(stage).toHaveAttribute("data-aspect", "9:16");

  for (const [layoutName, dataLayout] of [
    ["4-up", "grid_4up"],
    ["PiP", "pip"],
  ] as const) {
    await layoutGroup
      .getByRole("button", { name: layoutName, exact: true })
      .click();
    await expect(stage).toHaveAttribute("data-layout", dataLayout);
    allIssues.push(
      ...(await collectHorizontalAndClipIssues(
        page,
        `${width}x${height} Monitor 9:16 ${layoutName}`,
      )),
    );
    allIssues.push(
      ...(await collectSlotIssues(
        monitor,
        `${width}x${height} Monitor 9:16 ${layoutName}`,
      )),
    );
  }

  // Review switches in ProgramBar inside desktop Video studio sheet.
  await dialog
    .getByRole("button", { name: /Review switches/i })
    .first()
    .click();
  await expect(
    dialog.getByRole("button", { name: "Mark reviewed" }),
  ).toBeVisible();
  allIssues.push(
    ...(await collectHorizontalAndClipIssues(
      page,
      `${width}x${height} ProgramBar review`,
    )),
  );

  // Program director tab with long camera names and selected shot inspector.
  await dialog.getByRole("tab", { name: "Program", exact: true }).click();
  const programPanel = dialog.getByRole("region", {
    name: "Program director",
  });
  await expect(programPanel).toBeVisible();
  const shotsGroup = programPanel.getByRole("group", { name: "Program shots" });
  await expect(shotsGroup).toBeVisible();
  await shotsGroup.getByRole("button").first().click();
  await expect(
    programPanel.getByRole("region", { name: "Shot inspector" }),
  ).toBeVisible();
  allIssues.push(
    ...(await collectHorizontalAndClipIssues(
      page,
      `${width}x${height} Program tab`,
    )),
  );

  // Cameras tab with long camera names + Keep files + Sync buttons + metadata.
  await dialog.getByRole("tab", { name: "Cameras", exact: true }).click();
  const ingestPanel = dialog.getByRole("region", { name: "Video cameras" });
  await expect(ingestPanel).toBeVisible();
  await expect(
    ingestPanel.getByRole("group", { name: "Keep files" }),
  ).toBeVisible();
  await expect(
    ingestPanel.getByRole("textbox", {
      name: `Name of ${LONG_UNBROKEN_CAMERA}`,
      exact: true,
    }),
  ).toBeVisible();
  allIssues.push(
    ...(await collectHorizontalAndClipIssues(
      page,
      `${width}x${height} Cameras tab`,
    )),
  );

  if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
    await expectPageAxeClean(page);
  }
  expect(pageErrors).toEqual([]);
  expect(allIssues, `Desktop 200% issues at ${width}x${height}`).toEqual([]);
}

test("desktop Video studio holds 200% text and very long camera names cleanly at 1280x800", async ({
  page,
  browserName,
}) => {
  await auditDesktopStudioAt200Pct(page, browserName, 1280, 800);
});

test("desktop Video studio holds 200% text and very long camera names cleanly at narrow 1024x768", async ({
  page,
  browserName,
}) => {
  await auditDesktopStudioAt200Pct(page, browserName, 1024, 768);
});
