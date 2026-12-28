import { writeFile } from "node:fs/promises";
import { expect, type Page, type TestInfo, test } from "@playwright/test";
import { contrastRatio } from "./contrastRatio";
import { e2eProjectPath } from "./env";
import { openPhoneTimeline } from "./phoneTimeline";
import { openProject } from "./stageNav";

const GRIPS = {
  dock: {
    grip: ".sys-actions-grip",
    surface: ".edit-dock",
    pseudo: "::before",
  },
  inspector: {
    grip: ".sys-inspector-grip-bar",
    surface: ".sys-inspector-surface",
    pseudo: null,
  },
  sheet: {
    grip: ".bottom-sheet-grabber",
    surface: ".bottom-sheet",
    pseudo: null,
  },
} as const;
type Grip = keyof typeof GRIPS;

test.use({
  viewport: { width: 390, height: 844 },
  hasTouch: true,
  isMobile: true,
  deviceScaleFactor: 1,
});

async function measure(page: Page, kind: Grip) {
  const { grip, surface, pseudo } = GRIPS[kind];
  await expect(page.locator(grip)).toBeVisible();
  return page.evaluate(
    ({ grip, surface, pseudo }) => {
      const element = document.querySelector(grip)!;
      const ground = document.querySelector(surface)!;
      const style = getComputedStyle(element, pseudo);
      const canvas = document.createElement("canvas");
      canvas.width = 1;
      canvas.height = 1;
      const ctx = canvas.getContext("2d")!;
      const sample = () =>
        `rgb(${Array.from(ctx.getImageData(0, 0, 1, 1).data)
          .slice(0, 3)
          .join(", ")})`;
      // The dock and both sheet surfaces are opaque. Read the real rendered
      // surface, then composite the possibly translucent grip ink onto it.
      ctx.fillStyle = getComputedStyle(ground).backgroundColor;
      ctx.fillRect(0, 0, 1, 1);
      if (ctx.getImageData(0, 0, 1, 1).data[3] !== 255) {
        throw new Error(`Expected opaque adjacent surface: ${surface}`);
      }
      const background = sample();
      ctx.fillStyle = style.backgroundColor;
      ctx.fillRect(0, 0, 1, 1);
      const foreground = sample();
      const box = element.getBoundingClientRect();
      const point = {
        x: Math.round(box.x + box.width / 2),
        y: Math.round(
          pseudo
            ? box.y +
                Number.parseFloat(style.top) +
                Number.parseFloat(style.height) / 2
            : box.y + box.height / 2,
        ),
      };
      return { foreground, background, point, paint: style.backgroundColor };
    },
    { grip, surface, pseudo },
  );
}

async function checkGrip(
  page: Page,
  info: TestInfo,
  kind: Grip,
  name: string = kind,
) {
  const measured = await measure(page, kind);
  const ratio = contrastRatio(measured.foreground, measured.background);
  const receipt = info.outputPath(`${name}.json`);
  await writeFile(receipt, JSON.stringify({ ...measured, ratio }));
  await info.attach(name, {
    path: receipt,
    contentType: "application/json",
  });
  await page.screenshot({ path: info.outputPath(`${name}.png`) });
  expect.soft(ratio, name).toBeGreaterThanOrEqual(3);
  return measured;
}

async function systemGripColors(page: Page) {
  return page.evaluate(() => {
    const probe = document.createElement("span");
    probe.style.color = "ButtonText";
    document.body.append(probe);
    const buttonText = getComputedStyle(probe).color;
    probe.style.color = "Highlight";
    const highlight = getComputedStyle(probe).color;
    probe.remove();
    return { buttonText, highlight };
  });
}

for (const theme of ["dark", "light", "light-auto"] as const) {
  test(`phone grips retain non-text contrast in ${theme}`, async ({
    page,
  }, info) => {
    await page.emulateMedia({
      colorScheme: theme === "dark" ? "dark" : "light",
      reducedMotion: "reduce",
    });
    await openProject(page, e2eProjectPath);
    await openPhoneTimeline(page);
    await page.evaluate((value) => {
      if (value === "light-auto") delete document.documentElement.dataset.theme;
      else document.documentElement.dataset.theme = value;
    }, theme);
    const clip = page.locator(".clip-hit").first();
    await clip.tap();
    await expect(clip).toHaveAttribute("aria-pressed", "true");
    await checkGrip(page, info, "dock");
    if (theme !== "light-auto") {
      await page.emulateMedia({ forcedColors: "active" });
      await checkGrip(page, info, "dock", "forced-dock");
      await page.emulateMedia({ forcedColors: "none" });
    }
    await page.locator(".sys-actions-grip").tap();
    const inspector = page.getByRole("dialog", { name: "Inspector" });
    await expect(inspector).toBeVisible();
    await checkGrip(page, info, "inspector");
    if (theme !== "light-auto") {
      await page.emulateMedia({ forcedColors: "active" });
      await page.mouse.move(0, 0);
      const rest = await checkGrip(page, info, "inspector", "forced-rest");
      const handle = page.locator(".sys-inspector-grip");
      await handle.hover();
      const active = await checkGrip(page, info, "inspector", "forced-hover");
      const colors = await systemGripColors(page);
      expect.soft(rest.paint).toBe(colors.buttonText);
      expect.soft(active.paint).toBe(colors.highlight);
      await page.emulateMedia({ forcedColors: "none" });
    }
    await inspector.getByRole("button", { name: "Close", exact: true }).tap();
    // The same dock exposes the real Save as segment drawer's resize grip.
    await clip.tap();
    const more = page
      .getByRole("toolbar", { name: "Edit actions" })
      .getByRole("button", { name: "More", exact: true });
    await more.tap();
    await page
      .getByRole("menuitem", { name: "Save as segment", exact: true })
      .tap();
    const sheet = page.getByRole("dialog", { name: "Save as segment" });
    await expect(sheet).toBeVisible();
    await checkGrip(page, info, "sheet");
    if (theme !== "light-auto") {
      await page.emulateMedia({ forcedColors: "active" });
      const forced = await checkGrip(page, info, "sheet", "forced-sheet");
      const colors = await systemGripColors(page);
      expect.soft(forced.paint).toBe(colors.buttonText);
      await page.keyboard.press("Tab");
      await sheet.getByRole("slider", { name: "Sheet height" }).focus();
      const grabber = page.locator(".bottom-sheet-grabber");
      await expect(grabber).toHaveCSS("outline-color", colors.highlight);
      await expect(grabber).toHaveCSS("outline-style", "solid");
      await page.screenshot({
        path: info.outputPath("forced-sheet-focus.png"),
      });
      await page.emulateMedia({ forcedColors: "none" });
    }
    await sheet.getByRole("button", { name: "Cancel", exact: true }).tap();
  });
}
