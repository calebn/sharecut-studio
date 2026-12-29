import { devices, expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "../e2e/axe";
import { openHostProject } from "../e2e/overlayReachability";
import { type BrowserName, ownsStudioAxe } from "../e2e/studioAxeOwnership";
import {
  DEFAULT_STUDIO_PROGRAM,
  enableVideoCapabilityAndStubApi,
  STUDIO_CAMERAS,
} from "./videoStudioFixtures";

const { defaultBrowserType: _phoneEngine, ...phone } = devices["iPhone 13"];
const LONG_SPACED_CAMERA =
  "Host Overhead Main Camera Sony FX30 Studio Angle Wide With Boom Reference";
const LONG_UNBROKEN_CAMERA =
  "Cam_Studio_Overhead_Main_FX30_4K_PrimaryAngle_Unbroken_01_LongIdentifier";

async function stubLongCamerasAndClips(page: Page): Promise<void> {
  const baseCams = DEFAULT_STUDIO_PROGRAM.cameras;
  const programCameras = [
    { ...baseCams[0], label: LONG_SPACED_CAMERA },
    { ...baseCams[1], label: LONG_UNBROKEN_CAMERA },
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
  ];
  await enableVideoCapabilityAndStubApi(page, {
    programVideo: {
      ...DEFAULT_STUDIO_PROGRAM,
      cameras: programCameras,
    },
    socialClips: [
      {
        id: "clip-1",
        start: 10,
        end: 42,
        approved: true,
        title_suggestion:
          "Very_Long_Unbroken_Social_Clip_Topic_Hook_Take_01_Export_Candidate",
      },
    ],
  });
  const ingestCameras = [
    { ...STUDIO_CAMERAS[0], label: LONG_SPACED_CAMERA },
    { ...STUDIO_CAMERAS[1], label: LONG_UNBROKEN_CAMERA },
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
          label: "Camera 3 Long File.mp4",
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
          label: "Camera 4 Long File.mp4",
        },
      ],
    },
  ];
  await page.route(
    (url) => url.pathname === "/api/video/cameras",
    async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ visible: true, cameras: ingestCameras }),
      });
    },
  );
}

async function collectLayoutAndClipIssues(
  page: Page,
  stepLabel: string,
  panelSelector: ".video-reframe-panel" | ".video-export-panel",
): Promise<string[]> {
  return page.evaluate(
    ({ label, selector }) => {
      const issues: string[] = [];
      const containers = [
        ["documentElement", "html"],
        ["sys-sheet-scroll", ".sys-sheet-scroll"],
        ["video-workspace-panel", ".video-workspace-panel"],
        ["panel", selector],
      ] as const;
      for (const [name, sel] of containers) {
        const el =
          sel === "html"
            ? document.documentElement
            : document.querySelector<HTMLElement>(sel);
        if (el && el.scrollWidth > el.clientWidth + 1) {
          issues.push(
            `${label}: ${name} scrollWidth=${el.scrollWidth} > clientWidth=${el.clientWidth}`,
          );
        }
      }

      const panel = document.querySelector<HTMLElement>(selector);
      if (!panel) {
        issues.push(`${label}: missing ${selector}`);
        return issues;
      }
      const panelRect = panel.getBoundingClientRect();
      const sheet = document.querySelector<HTMLElement>(".video-studio-sheet");
      const sheetRect = sheet?.getBoundingClientRect() ?? panelRect;
      const vw = document.documentElement.clientWidth;
      const limitRight = Math.min(sheetRect.right, panelRect.right, vw);

      const controls = panel.querySelectorAll<HTMLElement>(
        "button, select, input, .pill, .ui-segmented, .video-reframe-readout, .video-reframe-meta, .video-reframe-field, .video-reframe-subpanel, .video-export-section, .video-export-field, .video-export-meta, .video-export-list, .video-colors, .video-colors-sample, .video-colors-field, .video-colors-note",
      );
      for (const el of controls) {
        const rect = el.getBoundingClientRect();
        if (rect.width === 0 || rect.height === 0) continue;
        if (rect.right > limitRight + 1.5) {
          const text = el.textContent?.trim().slice(0, 32) ?? "";
          issues.push(
            `${label}: ${el.tagName.toLowerCase()}.${el.className} right=${Math.round(rect.right)} > limit=${Math.round(limitRight)} (${text})`,
          );
        }
        if (
          el.matches(
            "button, select, .pill, .ui-segmented, .video-reframe-readout, .video-colors-sample",
          ) &&
          el.scrollWidth > el.clientWidth + 2
        ) {
          const cs = getComputedStyle(el);
          if (cs.textOverflow !== "ellipsis" && cs.overflowX !== "auto") {
            const text = el.textContent?.trim().slice(0, 32) ?? "";
            issues.push(
              `${label}: clipped-x ${el.tagName.toLowerCase()}.${el.className} scrollW=${el.scrollWidth}>clientW=${el.clientWidth} (${text})`,
            );
          }
        }
        if (
          el.matches("button, .ui-segmented, .pill, .video-colors-sample") &&
          el.scrollHeight > el.clientHeight + 2
        ) {
          const text = el.textContent?.trim().slice(0, 32) ?? "";
          issues.push(
            `${label}: clipped-y ${el.tagName.toLowerCase()}.${el.className} scrollH=${el.scrollHeight}>clientH=${el.clientHeight} (${text})`,
          );
        }
      }

      // Check pairwise control overlaps within segmented groups & flex rows.
      for (const group of panel.querySelectorAll<HTMLElement>(
        ".ui-segmented, .video-reframe-header, .video-reframe-toolbar, .video-reframe-row, .video-export-header, .video-export-row, .video-export-clips, .video-colors",
      )) {
        const items = Array.from(
          group.querySelectorAll<HTMLElement>(
            ":scope > button, :scope > select, :scope > input, :scope > label",
          ),
        ).filter((node) => {
          const r = node.getBoundingClientRect();
          return r.width > 0 && r.height > 0;
        });
        for (let i = 0; i < items.length; i += 1) {
          const a = items[i]!.getBoundingClientRect();
          for (let j = i + 1; j < items.length; j += 1) {
            const b = items[j]!.getBoundingClientRect();
            const overlapX =
              Math.min(a.right, b.right) - Math.max(a.left, b.left);
            const overlapY =
              Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
            if (overlapX > 2 && overlapY > 2) {
              issues.push(
                `${label}: overlap (${Math.round(overlapX)}x${Math.round(overlapY)}) between "${items[i]!.textContent?.trim().slice(0, 20)}" and "${items[j]!.textContent?.trim().slice(0, 20)}"`,
              );
            }
          }
        }
      }

      return issues;
    },
    { label: stepLabel, selector: panelSelector },
  );
}

async function auditReframeAndExportAt200Pct(
  page: Page,
  browserName: BrowserName,
  width: number,
  height: number,
  phoneShell = false,
): Promise<void> {
  const pageErrors: string[] = [];
  page.on("pageerror", (err) => {
    pageErrors.push(err.stack ?? err.message);
  });
  await page.setViewportSize({ width, height });
  await stubLongCamerasAndClips(page);
  await openHostProject(page);
  await page.evaluate(() => {
    document.documentElement.style.fontSize = "200%";
  });

  await page.getByRole("button", { name: "Video", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Video studio" });
  await expect(dialog).toBeVisible();

  if (phoneShell) {
    await dialog.getByRole("radio", { name: "Workspace", exact: true }).click();
  }

  const allIssues: string[] = [];

  // Reframe & Captions tab
  await dialog.getByRole("tab", { name: "Reframe", exact: true }).click();
  const reframePanel = dialog.getByRole("region", {
    name: "Video reframe and captions",
  });
  await expect(reframePanel).toBeVisible();
  const camGroup = reframePanel.getByRole("group", {
    name: "Reframe camera",
  });
  await expect(camGroup).toBeVisible();
  await expect(
    camGroup.getByRole("button", { name: LONG_UNBROKEN_CAMERA, exact: true }),
  ).toBeVisible();
  await expect(
    reframePanel.getByRole("group", { name: "Reframe aspect" }),
  ).toBeVisible();
  await expect(
    reframePanel.getByRole("group", { name: "Change the crop of" }),
  ).toBeVisible();
  await expect(
    reframePanel.getByRole("group", { name: "Caption style" }),
  ).toBeVisible();
  await expect(
    reframePanel.getByRole("group", { name: "Caption format" }),
  ).toBeVisible();
  await expect(
    reframePanel.getByRole("group", {
      name: "Colors for name titles and captions",
    }),
  ).toBeVisible();

  const shotSelect = reframePanel.getByRole("combobox", { name: /^Shot/ });
  await expect(shotSelect).toBeVisible();
  const fontSelect = reframePanel.getByLabel(
    "Font for name titles and captions",
  );
  await expect(fontSelect).toBeVisible();

  allIssues.push(
    ...(await collectLayoutAndClipIssues(
      page,
      `${width}x${height} Reframe tab`,
      ".video-reframe-panel",
    )),
  );

  const shotBox = await shotSelect.boundingBox();
  expect(shotBox, `Shot select box at ${width}x${height}`).not.toBeNull();
  expect(shotBox!.width).toBeGreaterThanOrEqual(80);
  const fontBox = await fontSelect.boundingBox();
  expect(fontBox, `Font select box at ${width}x${height}`).not.toBeNull();
  expect(fontBox!.width).toBeGreaterThanOrEqual(80);

  // Switch camera inside Reframe camera to verify pressed state + reflow.
  const longCamBtn = camGroup.getByRole("button", {
    name: LONG_UNBROKEN_CAMERA,
    exact: true,
  });
  await longCamBtn.click();
  await expect(longCamBtn).toHaveAttribute("aria-pressed", "true");
  allIssues.push(
    ...(await collectLayoutAndClipIssues(
      page,
      `${width}x${height} Reframe long cam selected`,
      ".video-reframe-panel",
    )),
  );

  // Video Export tab
  await dialog.getByRole("tab", { name: "Export", exact: true }).click();
  const exportPanel = dialog.getByRole("region", { name: "Video export" });
  await expect(exportPanel).toBeVisible();
  await expect(
    exportPanel.getByRole("radiogroup", { name: "Video editor" }),
  ).toBeVisible();

  const clipNameInput = exportPanel.getByLabel("Clip name");
  const startInput = exportPanel.getByLabel("Start");
  const endInput = exportPanel.getByLabel("End");
  await expect(clipNameInput).toBeVisible();
  await expect(startInput).toBeVisible();
  await expect(endInput).toBeVisible();

  await exportPanel
    .getByRole("group", { name: "Clip ideas" })
    .getByRole("button")
    .first()
    .click();
  await expect(startInput).toHaveValue("0:10.0");

  const burnBtn = exportPanel.getByRole("button", {
    name: "Burn captions",
    exact: true,
  });
  await burnBtn.click();
  await expect(
    exportPanel.getByRole("button", {
      name: "Mark the word being said",
      exact: true,
    }),
  ).toBeVisible();

  for (const [fieldName, input] of [
    [
      "Format",
      exportPanel.getByRole("combobox", { name: "Format", exact: true }),
    ],
    [
      "Frame rate",
      exportPanel.getByRole("combobox", { name: "Frame rate", exact: true }),
    ],
    [
      "File name",
      exportPanel.getByRole("textbox", { name: "File name", exact: true }),
    ],
    ["Clip name", clipNameInput],
    ["Start", startInput],
    ["End", endInput],
    [
      "Shape",
      exportPanel.getByRole("combobox", { name: "Shape", exact: true }),
    ],
    [
      "Clip frame rate",
      exportPanel.getByRole("combobox", {
        name: "Clip frame rate",
        exact: true,
      }),
    ],
  ] as const) {
    const box = await input.boundingBox();
    expect(
      box,
      `${fieldName} boundingBox at ${width}x${height}`,
    ).not.toBeNull();
    expect(
      box!.width,
      `${fieldName} readable width at ${width}x${height}`,
    ).toBeGreaterThanOrEqual(80);
  }

  allIssues.push(
    ...(await collectLayoutAndClipIssues(
      page,
      `${width}x${height} Export tab`,
      ".video-export-panel",
    )),
  );

  if (ownsStudioAxe({ suite: "compat", engine: browserName })) {
    await expectPageAxeClean(page);
  }
  expect(pageErrors).toEqual([]);
  expect(allIssues, `200% issues at ${width}x${height}`).toEqual([]);
}

test("Reframe, Captions, and Export hold 200% text and very long camera names at 1280x800", async ({
  page,
  browserName,
}) => {
  await auditReframeAndExportAt200Pct(page, browserName, 1280, 800);
});

test("Reframe, Captions, and Export hold 200% text and very long camera names at narrow 1024x768", async ({
  page,
  browserName,
}) => {
  await auditReframeAndExportAt200Pct(page, browserName, 1024, 768);
});

test.describe("phone 200% Reframe and Export layout", () => {
  test.use(phone);

  test("Reframe, Captions, and Export hold 200% text and very long camera names at 390x844 phone", async ({
    page,
    browserName,
  }) => {
    await auditReframeAndExportAt200Pct(page, browserName, 390, 844, true);
  });
});
