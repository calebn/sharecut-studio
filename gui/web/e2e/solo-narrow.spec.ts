import { expect, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { openPhoneTimeline } from "./phoneTimeline";
import { setRootFontSize } from "./rootFontSize";
import { withShareableProject } from "./shareableProject";
import {
  clearIsReachable,
  expectAvatarBadge,
  expectCornerChipText,
  expectSoloVisibleAndClear,
  soloFirstTrack,
  soloFirstTrackFromKeyboard,
} from "./soloState";
import {
  goToStage,
  isPhoneShell,
  openProject,
  runPaletteCommand,
} from "./stageNav";

async function narrowTimeline(page: Page) {
  await page
    .locator(".timeline-area")
    .first()
    .evaluate((el) => {
      el.style.inlineSize = "28rem";
      el.style.flex = "none";
    });
  await expect(page.locator(".track-headers-chrome .solo-chip")).toBeHidden();
}

type Scenario = {
  name: string;
  viewport: { width: number; height: number };
  touch: boolean;
  rootPx: 16 | 24 | 32;
  narrow: boolean;
  badge: "controls" | "badge" | "none";
  chip: "none" | "two-line" | "one-line";
  fit: number;
  palette?: true;
};

// The e2e config pauses the automatic mix rebuild (AUTO_MIX_PREF_KEY), so a mix
// that is behind shows Refresh in the Player's right group until fit level 6
// hides it. The fit levels below include that link.
const phone = (
  width: number,
  height: number,
  rootPx: 16 | 32,
  fit: number,
): Scenario => ({
  name: `${width}x${height} phone at ${rootPx / 0.16}% text`,
  viewport: { width, height },
  touch: true,
  rootPx,
  narrow: false,
  badge: "badge",
  chip: "none",
  fit,
});

const SCENARIOS: Scenario[] = [
  {
    name: "narrow desktop timeline at 100% text",
    viewport: { width: 1280, height: 800 },
    touch: false,
    rootPx: 16,
    narrow: true,
    badge: "badge",
    chip: "none",
    fit: 0,
  },
  {
    name: "narrow desktop timeline at 200% text",
    viewport: { width: 1280, height: 800 },
    touch: false,
    rootPx: 32,
    narrow: true,
    badge: "badge",
    chip: "none",
    fit: 6,
  },
  {
    name: "820x1180 tablet at 100% text",
    viewport: { width: 820, height: 1180 },
    touch: true,
    rootPx: 16,
    narrow: false,
    badge: "controls",
    chip: "two-line",
    fit: 3,
  },
  {
    name: "820x1180 tablet at 200% text",
    viewport: { width: 820, height: 1180 },
    touch: true,
    rootPx: 32,
    narrow: false,
    badge: "badge",
    chip: "one-line",
    fit: 8,
  },
  {
    name: "844x390 landscape phone at 100% text",
    viewport: { width: 844, height: 390 },
    touch: true,
    rootPx: 16,
    narrow: false,
    badge: "controls",
    chip: "two-line",
    fit: 0,
  },
  {
    name: "844x390 landscape phone at 200% text",
    viewport: { width: 844, height: 390 },
    touch: true,
    rootPx: 32,
    narrow: false,
    badge: "badge",
    chip: "one-line",
    fit: 0,
  },
  phone(320, 640, 32, 10),
  phone(360, 800, 16, 8),
  phone(360, 800, 32, 6),
  phone(390, 844, 16, 8),
  phone(390, 844, 32, 6),
  {
    name: "914x331 landscape phone at 100% text",
    viewport: { width: 914, height: 331 },
    touch: true,
    rootPx: 16,
    narrow: false,
    badge: "controls",
    chip: "none",
    fit: 0,
  },
  {
    name: "914x331 landscape phone at 200% text",
    viewport: { width: 914, height: 331 },
    touch: true,
    rootPx: 32,
    narrow: false,
    badge: "badge",
    chip: "none",
    fit: 0,
    palette: true,
  },
  {
    name: "640x320 landscape phone at 100% text",
    viewport: { width: 640, height: 320 },
    touch: true,
    rootPx: 16,
    narrow: false,
    badge: "badge",
    chip: "none",
    fit: 0,
  },
  {
    name: "640x320 landscape phone at 200% text",
    viewport: { width: 640, height: 320 },
    touch: true,
    rootPx: 32,
    narrow: false,
    badge: "badge",
    chip: "none",
    fit: 0,
    palette: true,
  },
];

async function openEdit(page: Page, scenario: Scenario) {
  await openProject(page, e2eProjectPath);
  if (scenario.rootPx !== 16) await setRootFontSize(page, scenario.rootPx);
  await goToStage(page, "edit");
  if (await isPhoneShell(page)) await openPhoneTimeline(page);
  if (scenario.narrow) await narrowTimeline(page);
}

for (const scenario of SCENARIOS) {
  test.describe(`Solo state with a narrow timeline: ${scenario.name}`, () => {
    test.use({
      viewport: scenario.viewport,
      hasTouch: scenario.touch,
      isMobile: scenario.touch,
      reducedMotion: "reduce",
    });

    test("shows the avatar badge and the Player glyph and clear, and clears from the keyboard", async ({
      page,
    }) => {
      await openEdit(page, scenario);
      if (scenario.palette) {
        await soloFirstTrackFromKeyboard(page);
        // The keyboard leaves the track selected, and its floating Action bar
        // sits over the Player in a short frame (over Play too). Drop the
        // selection so the hit test sees the Player bar itself.
        await page.keyboard.press("Escape");
        await expect(page.locator(".sys-actions-row")).toHaveCount(0);
      } else await soloFirstTrack(page);
      expect(await expectAvatarBadge(page, "solo")).toBe(scenario.badge);
      await expectSoloVisibleAndClear(page);
      const host = page.locator(".sys-player-host").first();
      await expect
        .poll(async () => Number(await host.getAttribute("data-fit")))
        .toBe(scenario.fit);
      if (scenario.chip !== "none") {
        await expectCornerChipText(page, scenario.chip === "one-line");
      } else if (!scenario.narrow) {
        await expect(
          page.locator(".track-headers-chrome .solo-chip"),
        ).toHaveCount(scenario.touch && scenario.viewport.width >= 820 ? 1 : 0);
      }
      await clearIsReachable(page);
      await expect(page.locator(".track-headers .sys-track-badge")).toHaveCount(
        0,
      );
    });
  });
}

test.describe("Mute badge in a narrow desktop timeline", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("shows a muted track on its avatar", async ({ page }) => {
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await goToStage(page, "edit");
      await narrowTimeline(page);
      await page.locator(".track-headers .sys-track-main").first().click();
      await runPaletteCommand(page, "Toggle track mute");
      expect(await expectAvatarBadge(page, "mute")).toBe("badge");
    });
  });
});

test.describe("Solo state in a squeezed Player", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  const FIT: Record<string, number> = {
    "30rem": 8,
    "24rem": 9,
    "21rem": 9,
    "16rem": 10,
  };
  for (const width of ["30rem", "24rem", "21rem", "16rem"]) {
    test(`keeps the Solo glyph and Clear solo at ${width}`, async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await goToStage(page, "edit");
      await soloFirstTrack(page);
      const host = page.locator(".sys-player-host").first();
      await host.evaluate((el, w) => {
        el.style.inlineSize = w;
        el.style.maxInlineSize = w;
        el.style.flex = "none";
      }, width);
      await expect
        .poll(async () => Number(await host.getAttribute("data-fit")))
        .toBe(FIT[width]);
      await expectSoloVisibleAndClear(page);
      await clearIsReachable(page);
    });
  }

  test("reaches the last fit level and still shows Clear solo", async ({
    page,
  }) => {
    await openProject(page, e2eProjectPath);
    await goToStage(page, "edit");
    await soloFirstTrack(page);
    const host = page.locator(".sys-player-host").first();
    await host.evaluate((el) => {
      el.style.inlineSize = "16rem";
      el.style.maxInlineSize = "16rem";
      el.style.flex = "none";
    });
    await expect(host).toHaveAttribute("data-fit", "10");
    await expectSoloVisibleAndClear(page);
  });
});
