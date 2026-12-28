import { expect, type Locator, test } from "@playwright/test";
import { openPhoneTimeline } from "./phoneTimeline";
import { setRootFontSize } from "./rootFontSize";
import { withShareableProject } from "./shareableProject";
import {
  expectSoloVisibleAndClear,
  soloFirstTrackFromKeyboard,
} from "./soloState";
import { openProject, runPaletteCommand } from "./stageNav";

test.use({ hasTouch: true, isMobile: true, reducedMotion: "reduce" });

async function expectCenterHit(target: Locator) {
  await expect
    .poll(() =>
      target.evaluate((el) => {
        const r = el.getBoundingClientRect();
        return el.contains(
          document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2),
        );
      }),
    )
    .toBe(true);
}

test("track actions use Tools only when the folded stage cannot fit their row", async ({
  page,
}) => {
  await page.setViewportSize({ width: 914, height: 620 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await setRootFontSize(page, 32);
    await openPhoneTimeline(page);
    await soloFirstTrackFromKeyboard(page);
    const floating = page.getByRole("toolbar", { name: "Selection actions" });
    const clear = floating.getByRole("button", { name: "Clear selection" });
    await expect(floating).toBeVisible();
    await clear.focus();
    await expect(clear).toBeFocused();

    await page.setViewportSize({ width: 914, height: 331 });
    const tools = page.getByRole("button", { name: /^Tools/ });
    await expect(tools).toBeVisible();
    await expect(floating).toHaveCount(0);
    await expect(tools).toBeFocused();
    await expectSoloVisibleAndClear(page);
    const snap = page.getByRole("button", { name: "Snap to cut points" });
    await expect(snap).toBeVisible();
    const box = await snap.boundingBox();
    expect(Math.round(box!.width)).toBe(44);
    expect(Math.round(box!.height)).toBe(44);

    await tools.press("Enter");
    const sheet = page.getByRole("dialog", { name: "Tools" });
    const dock = sheet.getByRole("toolbar", { name: "Edit actions" });
    await expect(dock).toBeVisible();
    const dockClear = dock.getByRole("button", { name: "Clear selection" });
    await dockClear.scrollIntoViewIfNeeded();
    const target = await dockClear.boundingBox();
    expect(target?.width).toBeGreaterThanOrEqual(44);
    expect(target?.height).toBeGreaterThanOrEqual(44);
    await expectCenterHit(dockClear);
    await dockClear.focus();
    await expect(dockClear).toBeFocused();

    await page.setViewportSize({ width: 914, height: 620 });
    await expect(dockClear).toBeFocused();
    await expect(floating).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(sheet).toBeHidden();
    await expect(floating).toBeVisible();
    await expect(clear).toBeFocused();
    await clear.press("Enter");
    await expect(floating).toHaveCount(0);
  });
});

for (const size of [
  { width: 812, height: 375 },
  { width: 932, height: 430 },
]) {
  test(`track actions remain floating in the neighboring ${size.width}x${size.height} layout`, async ({
    page,
  }) => {
    await page.setViewportSize(size);
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await openPhoneTimeline(page);
      await soloFirstTrackFromKeyboard(page);
      await expect(
        page.getByRole("toolbar", { name: "Selection actions" }),
      ).toBeVisible();
    });
  });
}

test("the exact short large-text frame keeps direct Snap and Clear solo usable", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 914, height: 331 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await setRootFontSize(page, 32);
    await openPhoneTimeline(page);
    await soloFirstTrackFromKeyboard(page);
    await expectSoloVisibleAndClear(page);
    const snap = page.getByRole("button", { name: "Snap to cut points" });
    const rect = await snap.boundingBox();
    expect(Math.round(rect!.width)).toBe(44);
    expect(Math.round(rect!.height)).toBe(44);
    const toast = page.locator(".ui-toast").filter({ hasText: "Solo on." });
    await expect(toast).toHaveCount(0);
    await expectCenterHit(snap);
    await page.screenshot({
      path: testInfo.outputPath("compact-direct-controls.png"),
    });
    const pressed = await snap.getAttribute("aria-pressed");
    await snap.tap();
    await expect(snap).not.toHaveAttribute("aria-pressed", pressed ?? "");
    const clear = page
      .getByRole("group", { name: "Player" })
      .getByRole("button", { name: "Clear solo", exact: true });
    await expectCenterHit(clear);
    await clear.tap();
    await expect(page.locator(".sys-player-solo")).toHaveCount(0);
    await expect(page.locator(".sys-track[data-selected]")).toHaveCount(1);
    await expect(
      page.getByRole("toolbar", { name: "Selection actions" }),
    ).toHaveCount(0);
    await page.getByRole("button", { name: /^Tools/ }).tap();
    const dockClear = page
      .getByRole("dialog", { name: "Tools" })
      .getByRole("toolbar", { name: "Edit actions" })
      .getByRole("button", { name: "Clear selection" });
    await dockClear.scrollIntoViewIfNeeded();
    await expectCenterHit(dockClear);
    await dockClear.tap();
    await expect(
      page.locator(".track-headers .sys-track[data-selected]"),
    ).toHaveCount(0);
  });
});

for (const open of [false, true]) {
  test(`a cold folded track selection recovers focus on grow with Tools ${open ? "open" : "closed"}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 914, height: 331 });
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await setRootFontSize(page, 32);
      await openPhoneTimeline(page);
      await soloFirstTrackFromKeyboard(page);
      const tools = page.getByRole("button", { name: /^Tools/ });
      const floating = page.getByRole("toolbar", { name: "Selection actions" });
      await expect(floating).toHaveCount(0);
      await tools.focus();
      if (open) {
        await tools.press("Enter");
        const dock = page
          .getByRole("dialog", { name: "Tools" })
          .getByRole("toolbar", { name: "Edit actions" });
        await expect(dock).toBeVisible();
        await dock.getByRole("button", { name: "Clear selection" }).focus();
      }
      await page.setViewportSize({ width: 914, height: 620 });
      if (open) await page.keyboard.press("Escape");
      await expect(floating).toBeVisible();
      await expect
        .poll(() =>
          floating.evaluate((el) => el.contains(document.activeElement)),
        )
        .toBe(true);
    });
  });
}

for (const route of ["keyboard", "palette"] as const) {
  test(`folded track More opens from the ${route} and restores focus in order`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 914, height: 331 });
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await setRootFontSize(page, 32);
      await openPhoneTimeline(page);
      await soloFirstTrackFromKeyboard(page);
      const floating = page.getByRole("toolbar", { name: "Selection actions" });
      await expect(floating).toHaveCount(0);
      const tools = page.getByRole("button", { name: /^Tools/ });
      const sheet = page.getByRole("dialog", { name: "Tools" });
      const more = sheet
        .getByRole("toolbar", { name: "Edit actions" })
        .getByRole("button", { name: "More", exact: true });
      const menu = page.getByRole("menu", { name: "More actions" });
      if (route === "keyboard") await page.keyboard.press(".");
      else await runPaletteCommand(page, "More");
      await expect(sheet).toBeVisible();
      await expect(menu).toBeVisible();
      await expect
        .poll(() => menu.evaluate((el) => el.contains(document.activeElement)))
        .toBe(true);
      await page.keyboard.press("Escape");
      await expect(menu).toBeHidden();
      await expect(sheet).toBeVisible();
      await expect(more).toBeFocused();
      await page.keyboard.press("Escape");
      await expect(sheet).toBeHidden();
      await expect(tools).toBeFocused();
      await tools.press("Enter");
      await expect(sheet).toBeVisible();
      await expect(menu).toBeHidden();
      await more.press("Enter");
      await expect(menu).toBeVisible();
      await page.setViewportSize({ width: 914, height: 620 });
      await expect(menu).toBeVisible();
      await expect(floating).toHaveCount(0);
      await page.keyboard.press("Escape");
      await expect(menu).toBeHidden();
      await expect(more).toBeFocused();
      await page.keyboard.press("Escape");
      await expect(sheet).toBeHidden();
      const inlineMore = floating.getByRole("button", {
        name: "More",
        exact: true,
      });
      await expect(inlineMore).toBeFocused();
      await expect(menu).toBeHidden();
      await page.keyboard.press(".");
      await expect(menu).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(menu).toBeHidden();
      await expect(inlineMore).toBeFocused();
    });
  });
}

test("a consumed More request does not replay when Tools is reopened", async ({
  page,
}) => {
  await page.setViewportSize({ width: 914, height: 331 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await setRootFontSize(page, 32);
    await openPhoneTimeline(page);
    await soloFirstTrackFromKeyboard(page);
    await page.keyboard.press(".");

    const tools = page.getByRole("button", { name: /^Tools/ });
    const sheet = page.getByRole("dialog", { name: "Tools" });
    const menu = page.getByRole("menu", { name: "More actions" });
    await expect(menu).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(menu).toBeHidden();
    await expect(sheet).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(sheet).toBeHidden();
    await expect(tools).toBeFocused();

    await tools.press("Enter");
    await expect(sheet).toBeVisible();
    await expect(menu).toBeHidden();
  });
});

test("a separate Mix sheet survives grow and the More shortcut does not replace it", async ({
  page,
}) => {
  await page.setViewportSize({ width: 914, height: 331 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await setRootFontSize(page, 32);
    await openPhoneTimeline(page);
    await soloFirstTrackFromKeyboard(page);
    const tools = page.getByRole("button", { name: /^Tools/ });
    const sheet = page.getByRole("dialog", { name: "Tools" });
    const mix = page.getByRole("dialog", { name: "Mix", exact: true });
    await tools.press("Enter");
    await sheet
      .getByRole("button", { name: "Mix", exact: true })
      .press("Enter");
    await expect(mix).toBeVisible();
    await expect(sheet).toBeHidden();
    const mixClose = mix.getByRole("button", { name: "Close", exact: true });
    await mixClose.focus();
    await expect(mixClose).toBeFocused();
    await page.keyboard.press(".");
    await expect(mix).toBeVisible();
    await expect(sheet).toBeHidden();
    await page.setViewportSize({ width: 914, height: 620 });
    await expect(mix).toBeVisible();
    await expect(mixClose).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(mix).toBeHidden();
    await expect(
      page.getByRole("toolbar", { name: "Selection actions" }),
    ).toBeVisible();
    await expect(page.getByRole("menu", { name: "More actions" })).toBeHidden();
  });
});

test("floating More fallback keeps focus when compact track actions move to Tools", async ({
  page,
}) => {
  await page.addInitScript(() => {
    Object.defineProperty(HTMLElement.prototype, "showPopover", {
      value: undefined,
      configurable: true,
    });
    Object.defineProperty(HTMLElement.prototype, "hidePopover", {
      value: undefined,
      configurable: true,
    });
  });
  await page.setViewportSize({ width: 914, height: 620 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await setRootFontSize(page, 32);
    await openPhoneTimeline(page);
    await soloFirstTrackFromKeyboard(page);
    const floating = page.getByRole("toolbar", { name: "Selection actions" });
    await expect(floating).toBeVisible();
    await floating
      .getByRole("button", { name: "More", exact: true })
      .press("Enter");
    const menu = page.getByRole("menu", { name: "More actions" });
    await expect(menu).toBeVisible();
    await expect(menu).toHaveAttribute("data-menu-mode", "fallback");
    await expect
      .poll(() => menu.evaluate((el) => el.contains(document.activeElement)))
      .toBe(true);
    await page.setViewportSize({ width: 914, height: 331 });
    const tools = page.getByRole("button", { name: /^Tools/ });
    await expect(floating).toHaveCount(0);
    await expect(menu).toBeHidden();
    await expect(tools).toBeFocused();
    await page.setViewportSize({ width: 914, height: 620 });
    await expect(
      floating.getByRole("button", { name: "More", exact: true }),
    ).toBeFocused();
  });
});
