import { expect, type Locator, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { openPhoneTimeline } from "./phoneTimeline";
import { setRootFontSize } from "./rootFontSize";
import {
  closeTools,
  goToStage,
  isPhoneShell,
  openProject,
  openToolsIfFolded,
  runPaletteCommand,
} from "./stageNav";

type Box = { x: number; y: number; width: number; height: number };

const player = (page: Page) => page.getByRole("group", { name: "Player" });

async function box(target: Locator): Promise<Box> {
  const b = await target.boundingBox();
  if (!b) throw new Error("no box");
  return b;
}

function overlaps(a: Box, b: Box): boolean {
  return (
    Math.min(a.x + a.width, b.x + b.width) > Math.max(a.x, b.x) &&
    Math.min(a.y + a.height, b.y + b.height) > Math.max(a.y, b.y)
  );
}

async function soloFirstTrack(page: Page) {
  const headers = page.locator(".track-headers");
  const direct = headers.getByRole("button", { name: /^Solo / }).first();
  await headers.locator(".sys-track").first().hover();
  if (await direct.isVisible()) {
    await direct.click();
    return;
  }
  const mix = page.getByRole("button", { name: "Mix", exact: true });
  const folded = await openToolsIfFolded(page, mix);
  if (await mix.isVisible()) {
    await mix.click();
    const sheet = page.getByRole("dialog", { name: "Mix", exact: true });
    await expect(sheet).toBeVisible();
    await sheet
      .getByRole("button", { name: /^Solo / })
      .first()
      .click();
    await sheet.getByRole("button", { name: "Close", exact: true }).click();
    await expect(sheet).toBeHidden();
    return;
  }
  if (folded) await closeTools(page);
  await headers.locator(".sys-track-main").first().click();
  await runPaletteCommand(page, "Toggle track solo");
}

async function clearIsReachable(page: Page) {
  const bar = player(page);
  const play = bar.getByRole("button", { name: /^(Play|Pause)$/ });
  const clear = bar.getByRole("button", { name: "Clear solo" });
  await play.focus();
  let reached = false;
  for (let i = 0; i < 40 && !reached; i++) {
    await page.keyboard.press("Tab");
    reached = await clear.evaluate((el) => el === document.activeElement);
  }
  expect(reached).toBe(true);
  await page.keyboard.press("Enter");
  await expect(bar.locator(".sys-player-solo")).toHaveCount(0);
  await expect(play).toBeFocused();
}

async function expectSoloVisibleAndClear(page: Page) {
  const bar = player(page);
  const pill = bar.locator(".sys-player-solo");
  await expect(pill).toHaveCount(1);
  const glyph = pill.locator("svg").first();
  const clear = bar.getByRole("button", { name: "Clear solo" });
  await expect(glyph).toBeVisible();
  await expect(clear).toBeVisible();
  const play = bar.getByRole("button", { name: /^(Play|Pause)$/ });
  const others = [
    play,
    bar.locator(".sys-player-time, .sys-player-now").first(),
    bar.locator(".sys-player-expand"),
  ];
  for (const other of others) {
    if ((await other.count()) === 0 || !(await other.first().isVisible()))
      continue;
    const o = await box(other.first());
    expect(overlaps(await box(glyph), o)).toBe(false);
    expect(overlaps(await box(clear), o)).toBe(false);
  }
  const frame = await box(bar);
  const c = await box(clear);
  expect(c.x).toBeGreaterThanOrEqual(frame.x - 0.5);
  expect(c.x + c.width).toBeLessThanOrEqual(frame.x + frame.width + 0.5);
}

async function expectAvatarBadge(page: Page) {
  const row = page.locator(".track-headers .sys-track").first();
  const controls = row.locator(".sys-track-controls");
  if (await controls.isVisible()) {
    await expect(row.getByRole("button", { name: /^Solo / })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    return;
  }
  const badge = row.locator(".sys-track-badge");
  await expect(badge).toBeVisible();
  await expect(badge.locator("svg")).toBeVisible();
}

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

const SCENARIOS = [
  {
    name: "narrow desktop timeline at 100% text",
    viewport: { width: 1280, height: 800 },
    touch: false,
    rootPx: 16,
    narrow: true,
  },
  {
    name: "narrow desktop timeline at 200% text",
    viewport: { width: 1280, height: 800 },
    touch: false,
    rootPx: 32,
    narrow: true,
  },
  {
    name: "tablet at 200% text",
    viewport: { width: 820, height: 1180 },
    touch: true,
    rootPx: 32,
    narrow: false,
  },
  {
    name: "320 px phone at 200% text",
    viewport: { width: 320, height: 640 },
    touch: true,
    rootPx: 32,
    narrow: false,
  },
  {
    name: "914x331 landscape phone",
    viewport: { width: 914, height: 331 },
    touch: true,
    rootPx: 16,
    narrow: false,
  },
  {
    name: "640x320 landscape phone",
    viewport: { width: 640, height: 320 },
    touch: true,
    rootPx: 16,
    narrow: false,
  },
] as const;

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
      await openProject(page, e2eProjectPath);
      if (scenario.rootPx !== 16) await setRootFontSize(page, scenario.rootPx);
      await goToStage(page, "edit");
      if (await isPhoneShell(page)) await openPhoneTimeline(page);
      if (scenario.narrow) await narrowTimeline(page);
      await soloFirstTrack(page);
      await expectAvatarBadge(page);
      await expectSoloVisibleAndClear(page);
      const host = page.locator(".sys-player-host").first();
      const fit = Number(await host.getAttribute("data-fit"));
      expect(fit).toBeGreaterThanOrEqual(0);
      await clearIsReachable(page);
      await expect(page.locator(".track-headers .sys-track-badge")).toHaveCount(
        0,
      );
    });
  });
}

test.describe("Solo state in a squeezed Player", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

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
        .toBeGreaterThanOrEqual(width === "30rem" ? 0 : 7);
      await expectSoloVisibleAndClear(page);
      await clearIsReachable(page);
    });
  }

  test("reaches fit level 9 and still shows Clear solo", async ({ page }) => {
    await openProject(page, e2eProjectPath);
    await goToStage(page, "edit");
    await soloFirstTrack(page);
    const host = page.locator(".sys-player-host").first();
    await host.evaluate((el) => {
      el.style.inlineSize = "16rem";
      el.style.maxInlineSize = "16rem";
      el.style.flex = "none";
    });
    await expect(host).toHaveAttribute("data-fit", "9");
    await expectSoloVisibleAndClear(page);
  });
});
