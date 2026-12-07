import { readFileSync, writeFileSync } from "node:fs";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "../e2e/env";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "../e2e/liveProject";
import { switchE2eProject } from "../e2e/shareableProject";
import { openProject } from "../e2e/stageNav";
import { trackHeaderButton, trackHeaderOf } from "../e2e/trackHeader";

const LONG = "Dr. Alexandra Montgomery-Fitzgerald (host, studio mic)";
const SHORT = "guest";

let projectPath: string;
let workspaceDir: string;

test.beforeEach(async () => {
  const fixture = createRelocatedE2eProject("sharecut-compat-track-names-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  const project = JSON.parse(readFileSync(projectPath, "utf8")) as {
    timeline: { tracks: { id: string; label?: string }[] };
  };
  for (const track of project.timeline.tracks)
    if (track.id === "reference") track.label = LONG;
  writeFileSync(projectPath, `${JSON.stringify(project, null, 2)}\n`);
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

type Box = { x: number; y: number; width: number; height: number };

async function box(locator: Locator): Promise<Box> {
  const found = await locator.boundingBox();
  if (!found) throw new Error("no box");
  return found;
}

const right = (b: Box) => b.x + b.width;
const bottom = (b: Box) => b.y + b.height;
const near = (a: number, b: number, tolerance = 1) =>
  expect(Math.abs(a - b)).toBeLessThanOrEqual(tolerance);
const overlaps = (a: Box, b: Box) =>
  !(
    right(a) <= b.x + 0.5 ||
    right(b) <= a.x + 0.5 ||
    bottom(a) <= b.y + 0.5 ||
    bottom(b) <= a.y + 0.5
  );

const longButton = (page: Page) => trackHeaderButton(page, LONG);
const shortButton = (page: Page) => trackHeaderButton(page, SHORT);
const nameOf = (button: Locator) => button.locator(".sys-track-name");
const row = (button: Locator) =>
  button.locator("xpath=ancestor::*[contains(@class,'track-column-row')][1]");
const controlsOf = (button: Locator) =>
  trackHeaderOf(button).locator(".sys-track-controls");
const muteOf = (button: Locator) =>
  trackHeaderOf(button).getByRole("button", {
    name: `Mute ${LONG}`,
    exact: true,
  });
const soloOf = (button: Locator) =>
  trackHeaderOf(button).getByRole("button", {
    name: `Solo ${LONG}`,
    exact: true,
  });
const levelOf = (button: Locator) =>
  trackHeaderOf(button).getByRole("spinbutton", { name: `${LONG} level` });
const tooltip = (page: Page) => page.getByRole("tooltip");

const clipState = (name: Locator) =>
  name.evaluate((el) => ({
    clipped:
      el.scrollWidth > el.clientWidth || el.scrollHeight > el.clientHeight,
    lines: Math.round(
      el.clientHeight / Number.parseFloat(getComputedStyle(el).lineHeight),
    ),
    overflowsLines: el.scrollHeight > el.clientHeight,
  }));

async function fieldMetrics(field: Locator) {
  return field.evaluate((el) => {
    const area = el as HTMLTextAreaElement;
    const style = getComputedStyle(area);
    const measure = (value: string) => {
      const probe = area.cloneNode() as HTMLTextAreaElement;
      probe.style.cssText =
        "position:absolute;visibility:hidden;block-size:1px;min-block-size:0;max-block-size:none;padding-block:0;border-block-width:0;overflow:hidden;field-sizing:fixed";
      probe.style.inlineSize = `${area.getBoundingClientRect().width}px`;
      probe.value = value;
      area.parentElement?.append(probe);
      const height = probe.scrollHeight;
      probe.remove();
      return height;
    };
    const line = measure("x");
    const rect = area.getBoundingClientRect();
    return {
      lines: Math.round(measure(area.value) / line),
      line,
      height: rect.height,
      padTop: Number.parseFloat(style.paddingTop),
      padBottom: Number.parseFloat(style.paddingBottom),
      border: Number.parseFloat(style.borderTopWidth),
      scrollHeight: area.scrollHeight,
      clientHeight: area.clientHeight,
      scrollWidth: area.scrollWidth,
      clientWidth: area.clientWidth,
    };
  });
}

test.describe("iPad portrait 820x1180", () => {
  test.use({
    viewport: { width: 820, height: 1180 },
    hasTouch: true,
    isMobile: true,
  });

  test("iPad header keeps two rows and clamps a long name to two lines", async ({
    page,
  }) => {
    await openProject(page, projectPath);
    const button = longButton(page);
    await expect(button).toBeVisible();
    await expect(trackHeaderOf(button)).toHaveAttribute("data-form", "default");
    const main = await box(button);
    const controls = await box(controlsOf(button));
    expect(controls.y).toBeGreaterThanOrEqual(bottom(main) - 0.5);
    const mute = await box(muteOf(button));
    const solo = await box(soloOf(button));
    const level = await box(levelOf(button));
    near(mute.width, 44);
    near(mute.height, 44);
    near(solo.width, 44);
    expect(overlaps(mute, solo)).toBe(false);
    expect(overlaps(solo, level)).toBe(false);
    const lane = await box(row(button));
    expect(bottom(controls)).toBeLessThanOrEqual(bottom(lane) + 0.5);
    const long = await clipState(nameOf(button));
    expect(long.lines).toBe(2);
    expect(long.clipped).toBe(true);
    expect(long.overflowsLines).toBe(true);
    const short = await clipState(nameOf(shortButton(page)));
    expect(short.clipped).toBe(false);
  });

  test("the Inspector Name field wraps and grows to fit a long name, and centres a short one", async ({
    page,
  }) => {
    await openProject(page, projectPath);
    await longButton(page).tap();
    const sheet = page.getByRole("dialog", { name: "Inspector", exact: true });
    const field = sheet.getByRole("textbox", { name: "Name", exact: true });
    await expect(field).toHaveValue(LONG);
    const long = await fieldMetrics(field);
    expect(long.scrollHeight).toBeLessThanOrEqual(long.clientHeight + 1);
    expect(long.scrollWidth).toBeLessThanOrEqual(long.clientWidth);
    expect(long.lines).toBeGreaterThanOrEqual(2);
    expect(long.height).toBeGreaterThan(
      long.line + long.padTop + long.padBottom,
    );
    await shortButton(page).tap();
    await expect(field).toHaveValue(SHORT);
    const short = await fieldMetrics(field);
    expect(short.lines).toBe(1);
    near(short.padTop, short.padBottom);
    near(short.padTop, (short.height - 2 * short.border - short.line) / 2);
  });
});

test.describe("short touch lane 932x432", () => {
  test.use({
    viewport: { width: 932, height: 432 },
    hasTouch: true,
    isMobile: true,
  });

  test("a short touch lane puts Mute and Solo beside the name", async ({
    page,
  }) => {
    await openProject(page, projectPath);
    const button = longButton(page);
    await expect(button).toBeVisible();
    const lane = await box(row(button));
    expect(lane.height).toBeLessThan(96);
    const main = await box(button);
    const controls = await box(controlsOf(button));
    near(controls.y + controls.height / 2, main.y + main.height / 2);
    near((await box(muteOf(button))).height, 44);
    near((await box(soloOf(button))).height, 44);
    await expect(levelOf(button)).toBeHidden();
    expect(
      await nameOf(button).evaluate((el) => getComputedStyle(el).whiteSpace),
    ).toBe("nowrap");
    expect(bottom(controls)).toBeLessThanOrEqual(bottom(lane) + 0.5);
  });
});

test.describe("desktop 1280x800", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("a cut name's tip opens at 400 ms beside the header, clear of its Mute and Solo, stays open along a one-pixel walk, and Escape closes it", async ({
    page,
  }) => {
    await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
    await openProject(page, projectPath);
    await page.clock.pauseAt(new Date("2026-01-01T00:01:00Z"));
    const button = longButton(page);
    const name = await box(nameOf(button));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(399);
    await expect(tooltip(page)).toHaveCount(0);
    await page.clock.runFor(1);
    await expect(tooltip(page)).toBeVisible();
    await expect(tooltip(page).locator(".sys-tip-title")).toHaveText(LONG);
    const main = await box(button);
    const header = await box(trackHeaderOf(button));
    const tip = await box(tooltip(page));
    near(tip.x, right(header) + 8);
    near(tip.y, main.y);
    const headers = await page.locator(".track-headers .sys-track").all();
    for (const other of headers)
      expect(overlaps(tip, await box(other))).toBe(false);
    for (const control of [muteOf(button), soloOf(button)])
      expect(overlaps(tip, await box(control))).toBe(false);
    let x = Math.round(name.x + name.width / 2);
    const y = Math.round(name.y + name.height / 2);
    while (x < tip.x + 4) {
      x += 1;
      await page.mouse.move(x, y);
      await expect(tooltip(page)).toHaveCount(1);
    }
    await expect(tooltip(page)).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(tooltip(page)).toHaveCount(0);
  });
});
