import { readFileSync, writeFileSync } from "node:fs";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { e2eProjectPath } from "./env";
import { newFinger } from "./finger";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { settleAnimations } from "./motion";
import { setRootFontSize } from "./rootFontSize";
import { switchE2eProject } from "./shareableProject";
import { goToStage, openProject, phone } from "./stageNav";
import {
  inspectTrack,
  onPhoneHeader,
  trackHeaderButton,
  trackHeaderOf,
} from "./trackHeader";

const LONG = "Dr. Alexandra Montgomery-Fitzgerald (host, studio mic)";
const SHORT = "guest";

let projectPath: string;
let workspaceDir: string;

test.beforeEach(async ({ page }) => {
  const fixture = createRelocatedE2eProject("sharecut-e2e-track-names-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  const project = JSON.parse(readFileSync(projectPath, "utf8")) as {
    timeline: { tracks: { id: string; label?: string }[] };
  };
  for (const track of project.timeline.tracks)
    if (track.id === "reference") track.label = LONG;
  writeFileSync(projectPath, `${JSON.stringify(project, null, 2)}\n`);
  await switchE2eProject(projectPath);
  await page.addInitScript(() => {
    const Native = window.ResizeObserver;
    const live = new Set<Element>();
    Object.assign(window, { observedNames: () => live.size });
    window.ResizeObserver = class extends Native {
      private mine = new Set<Element>();
      observe(target: Element, options?: ResizeObserverOptions) {
        if (target.classList.contains("sys-track-name")) {
          live.add(target);
          this.mine.add(target);
        }
        super.observe(target, options);
      }
      unobserve(target: Element) {
        live.delete(target);
        this.mine.delete(target);
        super.unobserve(target);
      }
      disconnect() {
        for (const target of this.mine) live.delete(target);
        this.mine.clear();
        super.disconnect();
      }
    };
  });
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

type Box = { x: number; y: number; width: number; height: number };

const observedNames = (page: Page) =>
  page.evaluate(() =>
    (window as unknown as { observedNames: () => number }).observedNames(),
  );

async function box(locator: Locator): Promise<Box> {
  const found = await locator.boundingBox();
  if (!found) throw new Error("no box");
  return found;
}

const right = (b: Box) => b.x + b.width;
const bottom = (b: Box) => b.y + b.height;
const near = (a: number, b: number, tolerance = 1) =>
  expect(Math.abs(a - b)).toBeLessThanOrEqual(tolerance);

const tooltip = (page: Page) => page.getByRole("tooltip");
const tipTitle = (page: Page) => tooltip(page).locator(".sys-tip-title");
const STALE = "Stem out of date";
const longButton = (page: Page) => trackHeaderButton(page, LONG);
const shortButton = (page: Page) => trackHeaderButton(page, SHORT);
const headerOf = (button: Locator) => trackHeaderOf(button);
const nameOf = (button: Locator) => button.locator(".sys-track-name");
const row = (button: Locator) =>
  button.locator("xpath=ancestor::*[contains(@class,'track-column-row')][1]");
const controlsOf = (button: Locator) =>
  headerOf(button).locator(".sys-track-controls");
const muteOf = (button: Locator) =>
  headerOf(button).getByRole("button", { name: `Mute ${LONG}`, exact: true });
const soloOf = (button: Locator) =>
  headerOf(button).getByRole("button", { name: `Solo ${LONG}`, exact: true });
const levelOf = (button: Locator) =>
  headerOf(button).getByRole("spinbutton", { name: `${LONG} level` });

async function open(page: Page) {
  await openProject(page, projectPath);
  await expect(longButton(page)).toBeVisible();
}

async function openWithClock(page: Page) {
  await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
  await open(page);
  await page.clock.pauseAt(new Date("2026-01-01T00:01:00Z"));
}

async function focusByTab(page: Page, target: Locator) {
  for (let step = 0; step < 60; step += 1) {
    await page.keyboard.press("Tab");
    if (await target.evaluate((el) => el === document.activeElement)) return;
  }
  throw new Error("the keyboard never reached the target");
}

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
      centreY: rect.top + rect.height / 2,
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

const allHeaders = (page: Page) => page.locator(".track-headers .sys-track");

async function expectBeside(page: Page, button: Locator, rtl = false) {
  const header = await box(headerOf(button));
  const tipBox = await box(tooltip(page));
  if (rtl) near(right(tipBox), header.x - 8);
  else near(tipBox.x, right(header) + 8);
  near(tipBox.y, header.y, 1);
  expect(tipBox.width).toBeLessThanOrEqual(320);
  const headers = await allHeaders(page).all();
  for (const other of headers) {
    const rect = await box(other);
    expect(isOverlapping(tipBox, rect)).toBe(false);
  }
}

async function nameFits(name: Locator) {
  return name.evaluate((el) => {
    const range = document.createRange();
    range.selectNodeContents(el);
    return {
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
      scrollHeight: el.scrollHeight,
      clientHeight: el.clientHeight,
      rangeWidth: range.getBoundingClientRect().width,
      boxWidth: el.getBoundingClientRect().width,
    };
  });
}

function expectQuiet(fit: Awaited<ReturnType<typeof nameFits>>) {
  expect(fit.scrollWidth).toBeLessThanOrEqual(fit.clientWidth);
  expect(fit.scrollHeight).toBeLessThanOrEqual(fit.clientHeight);
  expect(fit.rangeWidth).toBeLessThanOrEqual(fit.boxWidth + 0.02);
}

function isOverlapping(a: Box, b: Box) {
  return !(
    right(a) <= b.x + 0.5 ||
    right(b) <= a.x + 0.5 ||
    bottom(a) <= b.y + 0.5 ||
    bottom(b) <= a.y + 0.5
  );
}

test.describe("laptop 1280x800, fine pointer", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("the button is named by the person's name alone", async ({ page }) => {
    await open(page);
    const button = longButton(page);
    expect(await button.evaluate((el) => el.textContent)).toBe(LONG);
    const tree = await page.locator(".track-headers").ariaSnapshot();
    expect(tree).toContain(`button "${LONG}"`);
    expect(tree).toContain(`button "${SHORT}"`);
    expect(await shortButton(page).evaluate((el) => el.textContent)).toBe(
      SHORT,
    );
  });

  test("a cut name opens a tip after a short delay, and the tip behaves", async ({
    page,
  }) => {
    await openWithClock(page);
    const button = longButton(page);
    const header = await box(headerOf(button));
    near(header.width, 167);
    const fit = await nameOf(button).evaluate((el) => ({
      client: el.clientWidth,
      scroll: el.scrollWidth,
    }));
    near(fit.client, 111);
    expect(fit.scroll).toBeGreaterThan(300);
    expect(await observedNames(page)).toBe(0);

    const name = await box(nameOf(button));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(150);
    await expect(tooltip(page)).toHaveCount(0);
    await page.clock.runFor(249);
    await expect(tooltip(page)).toHaveCount(0);
    await page.clock.runFor(1);
    const tip = tooltip(page);
    await expect(tip).toBeVisible();
    await expect(tipTitle(page)).toHaveText(LONG);
    expect(await observedNames(page)).toBe(1);

    const tipBox = await box(tip);
    await expectBeside(page, button);
    expect(
      await tipTitle(page).evaluate(
        (el) =>
          el.scrollHeight <= el.clientHeight &&
          el.scrollWidth <= el.clientWidth,
      ),
    ).toBe(true);
    await page.clock.resume();
    await expectPageAxeClean(page);

    await page.mouse.move(
      tipBox.x + tipBox.width / 2,
      tipBox.y + tipBox.height / 2,
    );
    await expect(tip).toBeVisible();

    await page.mouse.move(640, 700);
    await expect(tip).toBeHidden();
    await expect.poll(() => observedNames(page)).toBe(0);
  });

  test("a press dismisses the tip and still selects", async ({ page }) => {
    await openWithClock(page);
    const button = longButton(page);
    const name = await box(nameOf(button));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(400);
    await expect(tooltip(page)).toBeVisible();
    await page.mouse.down();
    await expect(tooltip(page)).toHaveCount(0);
    await page.mouse.up();
    await expect(button).toHaveAttribute("aria-pressed", "true");
  });

  test("a click on Mute leaves the name tip able to open", async ({ page }) => {
    await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
    await open(page);
    const button = longButton(page);
    await headerOf(button).hover();
    await muteOf(button).click();
    await expect(muteOf(button)).toHaveAttribute("aria-pressed", "true");
    await page.clock.pauseAt(new Date("2026-01-01T00:01:00Z"));
    const name = await box(nameOf(button));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(399);
    await expect(tooltip(page)).toHaveCount(0);
    await page.clock.runFor(1);
    await expect(tipTitle(page)).toHaveText(LONG);
  });

  test("Escape closes a hover-opened tip while focus stays on Mute", async ({
    page,
  }) => {
    await openWithClock(page);
    const button = longButton(page);
    await muteOf(button).focus();
    const name = await box(nameOf(button));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(400);
    await expect(tooltip(page)).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(tooltip(page)).toHaveCount(0);
    await expect(muteOf(button)).toBeFocused();
  });

  test("the tip covers no other header and takes no click from the one above", async ({
    page,
  }) => {
    await openWithClock(page);
    const guest = shortButton(page);
    const name = await box(nameOf(guest));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(400);
    await expect(tooltip(page)).toBeVisible();
    await expectBeside(page, guest);
    const above = muteOf(longButton(page));
    const at = await box(above);
    const hit = await page.evaluate(
      ([x, y]) => {
        const el = document.elementFromPoint(x as number, y as number);
        return {
          inTip: el?.closest(".sys-tip") != null,
          header:
            el?.closest(".sys-track")?.querySelector(".sys-track-main")
              ?.textContent ?? null,
        };
      },
      [at.x + at.width / 2, at.y + at.height / 2],
    );
    expect(hit).toEqual({ inTip: false, header: LONG });
    await page.clock.resume();
    await headerOf(longButton(page)).hover();
    await above.click();
    await expect(above).toHaveAttribute("aria-pressed", "true");
    await expect(guest).toHaveAttribute("aria-pressed", "false");
  });

  test("a press on the tip selects its own track, leaves the one above alone, and closes it", async ({
    page,
  }) => {
    await openWithClock(page);
    const guest = shortButton(page);
    const name = await box(nameOf(guest));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(400);
    const tip = tooltip(page);
    await expect(tip).toBeVisible();
    const tipBox = await box(tip);
    await page.mouse.move(
      tipBox.x + tipBox.width / 2,
      tipBox.y + tipBox.height / 2,
    );
    await page.mouse.down();
    await expect(tip).toBeVisible();
    await page.mouse.up();
    await page.clock.resume();
    await expect(guest).toHaveAttribute("aria-pressed", "true");
    await expect(longButton(page)).toHaveAttribute("aria-pressed", "false");
    await expect(muteOf(longButton(page))).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    await expect(tip).toHaveCount(0);
  });

  test("a name that fits is quiet: only its status is in the tip", async ({
    page,
  }) => {
    await openWithClock(page);
    const guest = shortButton(page);
    expectQuiet(await nameFits(nameOf(guest)));
    const name = await box(nameOf(guest));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(400);
    await expect(tipTitle(page)).toHaveText(SHORT);
    await expect(tooltip(page).locator(".sys-tip-detail")).toHaveText(STALE);
    await expect(tooltip(page).locator("> *")).toHaveCount(2);
    await expect(nameOf(guest)).not.toHaveAttribute("data-cut", /.*/);
  });

  test("keyboard focus opens the tip at once and Escape closes it", async ({
    page,
  }) => {
    await open(page);
    const button = longButton(page);
    await focusByTab(page, button);
    await expect(tooltip(page)).toBeVisible({ timeout: 500 });
    await expect(tipTitle(page)).toHaveText(LONG);
    await page.keyboard.press("Escape");
    await expect(tooltip(page)).toHaveCount(0);
    await expect(button).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(muteOf(button)).toBeFocused();
    await expect(tooltip(page)).toHaveCount(0);
  });

  test("a name that fits shows only its status, and Mute and Solo show nothing", async ({
    page,
  }) => {
    await openWithClock(page);
    const guest = shortButton(page);
    await guest.hover();
    await page.clock.runFor(400);
    await expect(tipTitle(page)).toHaveText(SHORT);
    await expect(tooltip(page).locator(".sys-tip-detail")).toHaveText(STALE);
    await page.mouse.move(640, 700);
    await expect(tooltip(page)).toHaveCount(0);
    await page.clock.runFor(300);
    await focusByTab(page, guest);
    await expect(tipTitle(page)).toHaveText(SHORT);
    await page.keyboard.press("Escape");
    await expect(tooltip(page)).toHaveCount(0);
    await page.mouse.move(640, 700);
    const long = await box(nameOf(longButton(page)));
    await page.mouse.move(long.x + long.width / 2, long.y + long.height / 2);
    await page.clock.runFor(399);
    await expect(tooltip(page)).toHaveCount(0);
    await page.clock.runFor(1);
    await expect(tipTitle(page)).toHaveText(LONG);
    await muteOf(longButton(page)).hover();
    await page.clock.runFor(1000);
    await expect(tooltip(page)).toHaveCount(0);
  });

  test("the page is axe clean with the tip closed", async ({ page }) => {
    await open(page);
    await expectPageAxeClean(page);
  });
});

test.describe("laptop 1280x800, right-to-left document", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("the tip hangs beside the mirrored column and stays on screen", async ({
    page,
  }) => {
    await open(page);
    await page.evaluate(() => {
      document.documentElement.dir = "rtl";
    });
    const button = longButton(page);
    await button.hover();
    const tip = tooltip(page);
    await expect(tip).toBeVisible();
    await expectBeside(page, button, true);
    const tipBox = await box(tip);
    expect(tipBox.x).toBeGreaterThanOrEqual(0);
    expect(right(tipBox)).toBeLessThanOrEqual(1280);
  });

  test("the tip covers no other header, takes no click from the one above, and a press on it selects its own track", async ({
    page,
  }) => {
    await openWithClock(page);
    const guest = shortButton(page);
    await page.evaluate(() => {
      document.documentElement.dir = "rtl";
    });
    const name = await box(nameOf(guest));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(400);
    await expect(tooltip(page)).toBeVisible();
    await expectBeside(page, guest, true);
    const above = await box(muteOf(longButton(page)));
    const hit = await page.evaluate(
      ([x, y]) => {
        const el = document.elementFromPoint(x as number, y as number);
        return {
          inTip: el?.closest(".sys-tip") != null,
          header:
            el?.closest(".sys-track")?.querySelector(".sys-track-main")
              ?.textContent ?? null,
        };
      },
      [above.x + above.width / 2, above.y + above.height / 2],
    );
    expect(hit).toEqual({ inTip: false, header: LONG });
    const tipBox = await box(tooltip(page));
    await page.mouse.move(
      tipBox.x + tipBox.width / 2,
      tipBox.y + tipBox.height / 2,
    );
    await page.mouse.down();
    await expect(tooltip(page)).toBeVisible();
    await page.mouse.up();
    await page.clock.resume();
    await expect(guest).toHaveAttribute("aria-pressed", "true");
    await expect(longButton(page)).toHaveAttribute("aria-pressed", "false");
    await expect(tooltip(page)).toHaveCount(0);
  });
});

test.describe("laptop 1280x800, 200 percent text", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("the collapsed name is still read in a tip over the avatar", async ({
    page,
  }) => {
    await open(page);
    await setRootFontSize(page, 32);
    const button = longButton(page);
    expect(
      await nameOf(button)
        .or(button.locator(".sr-only"))
        .first()
        .evaluate((el) => el.clientWidth),
    ).toBeLessThanOrEqual(1);
    await button.locator(".sys-track-avatar").hover();
    await expect(tooltip(page)).toBeVisible();
    await expect(tipTitle(page)).toHaveText(LONG);
  });
});

async function expectTwoRows(page: Page, nameWidth = 119) {
  const button = longButton(page);
  const header = await box(headerOf(button));
  const main = await box(button);
  near(main.x, header.x + 4);
  near(main.width, 159);
  expect(main.height).toBeGreaterThanOrEqual(43.5);
  const name = await nameOf(button).evaluate((el) => ({
    client: el.clientWidth,
    clientHeight: el.clientHeight,
    scrollHeight: el.scrollHeight,
  }));
  near(name.client, nameWidth);
  const controls = await box(controlsOf(button));
  expect(controls.y).toBeGreaterThanOrEqual(bottom(main) - 0.5 + 1);
  const mute = await box(muteOf(button));
  const solo = await box(soloOf(button));
  const level = await box(levelOf(button));
  near(mute.width, 44);
  near(mute.height, 44);
  near(mute.x, header.x + 4);
  near(solo.width, 44);
  near(solo.height, 44);
  near(solo.x, right(mute) + 4);
  near(level.width, 63);
  near(level.height, 44);
  near(level.x, right(solo) + 4);
  expect(right(level)).toBeLessThanOrEqual(right(header) - 4 + 1);
  expect(
    await levelOf(button)
      .locator(".sys-scrub-value")
      .evaluate((el, boxWidth) => el.scrollWidth <= boxWidth, level.width),
  ).toBe(true);
  for (const control of [muteOf(button), soloOf(button), levelOf(button)])
    await expect(control).toBeVisible();
  const parts = [main, mute, solo, level];
  for (let a = 0; a < parts.length; a += 1)
    for (let b = a + 1; b < parts.length; b += 1)
      expect(isOverlapping(parts[a] as Box, parts[b] as Box)).toBe(false);
  const lane = await box(row(button));
  expect(bottom(controls)).toBeLessThanOrEqual(bottom(lane) + 0.5);
  expect(main.y).toBeGreaterThanOrEqual(lane.y - 0.5);
  return name;
}

test.describe("iPad portrait 820x1180", () => {
  test.use({
    viewport: { width: 820, height: 1180 },
    hasTouch: true,
    isMobile: true,
  });

  async function preconditions(page: Page) {
    await open(page);
    expect(
      await page.evaluate(() => matchMedia("(pointer: coarse)").matches),
    ).toBe(true);
    const button = longButton(page);
    await expect(headerOf(button)).toHaveAttribute("data-form", "default");
    expect(
      await row(button).evaluate((el) => el.clientHeight),
    ).toBeGreaterThanOrEqual(104);
  }

  test("the name keeps the column over a second row of controls", async ({
    page,
  }) => {
    await preconditions(page);
    const name = await expectTwoRows(page);
    near(name.clientHeight, 35);
    expect(name.scrollHeight).toBeGreaterThan(name.clientHeight);
    const guest = await shortButton(page)
      .locator(".sys-track-name")
      .evaluate((el) => el.clientHeight);
    near(guest, 17.5);
    expectQuiet(await nameFits(nameOf(shortButton(page))));
    await expectPageAxeClean(page);
  });

  test("a tap selects, opens the Inspector with the whole name, and shows no tip", async ({
    page,
  }) => {
    await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
    await preconditions(page);
    await page.clock.pauseAt(new Date("2026-01-01T00:01:00Z"));
    const button = longButton(page);
    await button.dispatchEvent("pointerover", {
      pointerType: "touch",
      bubbles: true,
    });
    await page.clock.runFor(600);
    await expect(tooltip(page)).toHaveCount(0);
    await button.tap();
    await expect(button).toHaveAttribute("aria-pressed", "true");
    const sheet = page.getByRole("dialog", { name: "Inspector", exact: true });
    await expect(sheet).toBeVisible();
    const field = sheet.getByRole("textbox", { name: "Name", exact: true });
    await expect(field).toHaveValue(LONG);
    await page.clock.runFor(600);
    await expect(tooltip(page)).toHaveCount(0);
    const fit = await fieldMetrics(field);
    expect(fit.scrollHeight, JSON.stringify(fit)).toBeLessThanOrEqual(
      fit.clientHeight + 1,
    );
    expect(fit.scrollWidth, JSON.stringify(fit)).toBeLessThanOrEqual(
      fit.clientWidth,
    );
    expect(fit.lines, JSON.stringify(fit)).toBeGreaterThanOrEqual(2);
    expect(fit.lines).toBeLessThanOrEqual(3);
    expect(fit.height).toBeGreaterThan(fit.line + fit.padTop + fit.padBottom);
  });

  test("a short name's Inspector field centres its one line", async ({
    page,
  }) => {
    await preconditions(page);
    await shortButton(page).tap();
    const sheet = page.getByRole("dialog", { name: "Inspector", exact: true });
    const field = sheet.getByRole("textbox", { name: "Name", exact: true });
    await expect(field).toHaveValue(SHORT);
    const fit = await fieldMetrics(field);
    expect(fit.lines).toBe(1);
    near(fit.padTop, fit.padBottom);
    near(fit.height, 44);
    near(fit.padTop, (fit.height - 2 * fit.border - fit.line) / 2);
    const close = sheet
      .locator(".sys-inspector-header")
      .getByRole("button", { name: /^(Close|Done)$/ })
      .first();
    const closeBox = await box(close);
    near(fit.centreY, closeBox.y + closeBox.height / 2, 1);
  });

  test("a vertical swipe that starts on the level leaves it unchanged", async ({
    page,
    context,
    browserName,
  }) => {
    await preconditions(page);
    const level = levelOf(longButton(page));
    const before = await level.getAttribute("aria-valuenow");
    const at = await box(level);
    const finger = await newFinger(context, page, browserName);
    const x = at.x + at.width / 2;
    await finger.flick(
      { x, y: at.y + at.height / 2 },
      { x, y: at.y + at.height / 2 - 60 },
      8,
      16,
    );
    await expect(level).toHaveAttribute("aria-valuenow", before ?? "0");
  });
});

test.describe("iPad landscape 1180x820", () => {
  test.use({
    viewport: { width: 1180, height: 820 },
    hasTouch: true,
    isMobile: true,
  });

  test("the same two rows fit the lane", async ({ page }) => {
    await open(page);
    await expect(headerOf(longButton(page))).toHaveAttribute(
      "data-form",
      "default",
    );
    await expectTwoRows(page);
  });
});

test.describe("iPad portrait at 125 percent text", () => {
  test.use({
    viewport: { width: 820, height: 1180 },
    hasTouch: true,
    isMobile: true,
  });

  test("Mute and Solo scale and stay in two rows", async ({ page }) => {
    await open(page);
    await setRootFontSize(page, 20);
    const button = longButton(page);
    await expect(headerOf(button)).toHaveAttribute("data-form", "default");
    expect(
      await nameOf(button).evaluate((el) => el.clientWidth),
    ).toBeGreaterThan(1);
    const lane = await box(row(button));
    expect(lane.height).toBeGreaterThanOrEqual(120);
    const main = await box(button);
    const controls = await box(controlsOf(button));
    const mute = await box(muteOf(button));
    const solo = await box(soloOf(button));
    near(mute.width, 55);
    near(mute.height, 55);
    near(solo.width, 55);
    near(solo.height, 55);
    expect(controls.y).toBeGreaterThanOrEqual(bottom(main) - 0.5);
    expect(bottom(controls)).toBeLessThanOrEqual(bottom(lane) + 0.5);
  });
});

test.describe("short touch lane 932x432", () => {
  test.use({
    viewport: { width: 932, height: 432 },
    hasTouch: true,
    isMobile: true,
  });

  test("Mute and Solo sit beside a one-line name", async ({ page }) => {
    await open(page);
    const button = longButton(page);
    await expect(headerOf(button)).toHaveAttribute("data-form", "default");
    const lane = await box(row(button));
    expect(lane.height).toBeLessThan(96);
    const main = await box(button);
    const controls = await box(controlsOf(button));
    near(controls.y + controls.height / 2, main.y + main.height / 2);
    const mute = await box(muteOf(button));
    const solo = await box(soloOf(button));
    near(mute.width, 44);
    near(mute.height, 44);
    near(solo.width, 44);
    near(solo.height, 44);
    await expect(levelOf(button)).toBeHidden();
    const name = nameOf(button);
    expect(await name.evaluate((el) => getComputedStyle(el).whiteSpace)).toBe(
      "nowrap",
    );
    near(await name.evaluate((el) => el.clientWidth), 23);
    expect(bottom(controls)).toBeLessThanOrEqual(bottom(lane) + 0.5);
    expect(
      await headerOf(button).evaluate(
        (el) => el.scrollHeight <= el.clientHeight,
      ),
    ).toBe(true);
  });
});

test.describe("phone 390x844", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
  });

  async function openPhone(page: Page) {
    await openProject(page, projectPath);
    await phone.showTimeline(page);
    await expect(longButton(page)).toBeVisible();
  }

  test("the avatar column is named by the person's name alone and shows no tip", async ({
    page,
  }) => {
    await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
    await openPhone(page);
    await page.clock.pauseAt(new Date("2026-01-01T00:01:00Z"));
    const button = longButton(page);
    expect(await onPhoneHeader(button)).toBe(true);
    expect(await button.evaluate((el) => el.textContent)).toBe(LONG);
    const header = headerOf(button);
    const size = await header.evaluate((el) => ({
      width: el.getBoundingClientRect().width,
      scroll: el.scrollWidth,
      client: el.clientWidth,
    }));
    expect(size.width).toBeLessThanOrEqual(56);
    expect(size.scroll).toBeLessThanOrEqual(size.client);
    const target = await box(button);
    near(target.width, 44);
    near(target.height, 44);
    await button.dispatchEvent("pointerover", {
      pointerType: "touch",
      bubbles: true,
    });
    await page.clock.runFor(600);
    await expect(tooltip(page)).toHaveCount(0);
    await button.tap();
    await page.clock.runFor(600);
    await expect(tooltip(page)).toHaveCount(0);
    await page.clock.resume();
    await expectPageAxeClean(page);
  });
});

for (const { width, height } of [
  { width: 320, height: 568 },
  { width: 320, height: 640 },
]) {
  test.describe(`phone sheet ${width}x${height}`, () => {
    test.use({
      viewport: { width, height },
      hasTouch: true,
      isMobile: true,
      reducedMotion: "reduce",
    });

    test("a long name keeps one header row, and the first two fields stay in view", async ({
      page,
    }) => {
      await openProject(page, projectPath);
      await goToStage(page, "edit");
      await phone.showTimeline(page);
      await inspectTrack(page, LONG, "tap");
      const sheet = page.getByRole("dialog", {
        name: "Inspector",
        exact: true,
      });
      await expect(sheet).toBeVisible();
      if ((await sheet.getAttribute("data-detent")) !== "half") {
        const grip = sheet.getByRole("slider", { name: "Sheet height" });
        await grip.focus();
        await grip.press("ArrowDown");
      }
      await expect(sheet).toHaveAttribute("data-detent", "half");
      await settleAnimations(sheet);
      const field = sheet.getByRole("textbox", { name: "Name", exact: true });
      await expect(field).toHaveValue(LONG);
      const fit = await fieldMetrics(field);
      expect(fit.scrollHeight, JSON.stringify(fit)).toBeLessThanOrEqual(
        fit.clientHeight + 1,
      );
      expect(fit.scrollWidth).toBeLessThanOrEqual(fit.clientWidth);
      const measured = await sheet.evaluate((el) => {
        const header = el.querySelector<HTMLElement>(".sys-inspector-header");
        const name = header?.querySelector<HTMLElement>("textarea");
        const scroll = el.querySelector<HTMLElement>(".sys-inspector-scroll");
        const headerRect = header?.getBoundingClientRect();
        const nameRect = name?.getBoundingClientRect();
        const scrollRect = scroll?.getBoundingClientRect();
        const style = header ? getComputedStyle(header) : null;
        const rows = [...el.querySelectorAll<HTMLElement>(".sys-inspector-row")]
          .slice(0, 2)
          .map((row) => {
            const rect = row.getBoundingClientRect();
            const hit = document.elementFromPoint(
              rect.left + rect.width / 2,
              rect.top + rect.height / 2,
            );
            return {
              inside:
                scrollRect !== undefined &&
                rect.top >= scrollRect.top - 0.5 &&
                rect.bottom <= scrollRect.bottom + 0.5,
              hit: hit !== null && row.contains(hit),
            };
          });
        const buttons = [
          ...(header?.querySelectorAll<HTMLElement>("button") ?? []),
        ].map((button) => {
          const rect = button.getBoundingClientRect();
          return {
            top: rect.top,
            bottom: rect.bottom,
          };
        });
        return {
          headerHeight: headerRect?.height ?? 0,
          nameHeight: nameRect?.height ?? 0,
          padding:
            Number.parseFloat(style?.paddingTop ?? "0") +
            Number.parseFloat(style?.paddingBottom ?? "0"),
          headerTop: headerRect?.top ?? 0,
          headerBottom: headerRect?.bottom ?? 0,
          buttons,
          scrollTop: scroll?.scrollTop ?? -1,
          rows,
          docOverflow:
            document.documentElement.scrollWidth -
            document.documentElement.clientWidth,
        };
      });
      expect(measured.docOverflow).toBeLessThanOrEqual(0);
      expect(measured.headerHeight).toBeLessThanOrEqual(
        Math.max(measured.nameHeight, 44) + measured.padding + 1,
      );
      for (const button of measured.buttons) {
        expect(button.top).toBeGreaterThanOrEqual(measured.headerTop - 0.5);
        expect(button.bottom).toBeLessThanOrEqual(measured.headerBottom + 0.5);
      }
      expect(measured.scrollTop).toBe(0);
      expect(measured.rows).toHaveLength(2);
      for (const row of measured.rows) {
        expect(row.inside).toBe(true);
        expect(row.hit).toBe(true);
      }
      await expectPageAxeClean(page, ".sys-inspector--phone");
    });
  });
}
