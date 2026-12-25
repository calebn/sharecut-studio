import { readFileSync, writeFileSync } from "node:fs";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { e2eProjectPath } from "./env";
import { newFinger } from "./finger";
import { pinFixedLaneHeight } from "./laneHeight";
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

test.beforeEach(async () => {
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

const tooltip = (page: Page) => page.locator(".ui-tip");
const tipTitle = (page: Page) => tooltip(page).locator(".ui-tip-text");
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

async function focusByTab(page: Page, target: Locator, key = "Tab") {
  for (let step = 0; step < 60; step += 1) {
    await page.keyboard.press(key);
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

const rootPx = (page: Page) =>
  page.evaluate(() =>
    Number.parseFloat(getComputedStyle(document.documentElement).fontSize),
  );

async function expectBeside(page: Page, button: Locator, rtl = false) {
  const main = await box(button);
  const header = await box(headerOf(button));
  const tipBox = await box(tooltip(page));
  const gap = (await rootPx(page)) / 2;
  if (rtl) near(right(tipBox), header.x - gap);
  else near(tipBox.x, right(header) + gap);
  near(tipBox.y, main.y, 1);
  expect(tipBox.width).toBeLessThanOrEqual(20 * (await rootPx(page)));
  const headers = await allHeaders(page).all();
  for (const other of headers) {
    const rect = await box(other);
    expect(isOverlapping(tipBox, rect)).toBe(false);
  }
  const toggles = await headerOf(button).locator(".sys-track-toggle").all();
  expect(toggles).toHaveLength(2);
  for (const toggle of toggles) {
    const at = await box(toggle);
    expect(isOverlapping(tipBox, at)).toBe(false);
    expect(
      await toggle.evaluate(
        (el, [x, y]) => {
          const hit = document.elementFromPoint(x as number, y as number);
          return hit !== null && el.contains(hit);
        },
        [at.x + at.width / 2, at.y + at.height / 2],
      ),
    ).toBe(true);
  }
}

async function walkOntoTip(page: Page, from: { x: number; y: number }) {
  await page.evaluate(() => {
    const flags = window as unknown as { tipLost: boolean };
    flags.tipLost = false;
    new MutationObserver((records) => {
      for (const record of records)
        for (const node of record.removedNodes)
          if (node instanceof Element && node.matches(".ui-tip"))
            flags.tipLost = true;
    }).observe(document.body, { childList: true });
  });
  const tipBox = await box(tooltip(page));
  const toX =
    from.x < tipBox.x ? Math.ceil(tipBox.x) + 4 : Math.floor(right(tipBox)) - 4;
  const toY = Math.round(tipBox.y + tipBox.height / 2);
  let x = Math.round(from.x);
  let y = Math.round(from.y);
  await page.mouse.move(x, y);
  while (x !== toX) {
    x += Math.sign(toX - x);
    await page.mouse.move(x, y);
  }
  while (y !== toY) {
    y += Math.sign(toY - y);
    await page.mouse.move(x, y);
  }
  await expect(tooltip(page)).toBeVisible();
  expect(
    await page.evaluate(
      () => (window as unknown as { tipLost: boolean }).tipLost,
    ),
  ).toBe(false);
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

    const name = await box(nameOf(button));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(150);
    await expect(tooltip(page)).toHaveCount(0);
    await page.clock.runFor(349);
    await expect(tooltip(page)).toHaveCount(0);
    await page.clock.runFor(1);
    const tip = tooltip(page);
    await expect(tip).toBeVisible();
    await expect(tipTitle(page)).toHaveText(LONG);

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

    await walkOntoTip(page, {
      x: name.x + name.width / 2,
      y: name.y + name.height / 2,
    });
    await walkOntoTip(page, { x: name.x + 2, y: bottom(name) - 1 });
    await page.mouse.move(
      tipBox.x + tipBox.width / 2,
      tipBox.y + tipBox.height / 2,
    );
    await expect(tip).toBeVisible();

    await page.mouse.move(400, 640);
    await expect(tip).toBeHidden();
  });

  test("a press dismisses the tip, still selects, and the tip stays closed until the pointer leaves the name", async ({
    page,
  }) => {
    await openWithClock(page);
    const button = longButton(page);
    const name = await box(nameOf(button));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(500);
    await expect(tooltip(page)).toBeVisible();
    await page.mouse.down();
    await expect(tooltip(page)).toHaveCount(0);
    await page.mouse.up();
    await expect(tooltip(page)).toHaveCount(0);
    await expect(button).toHaveAttribute("aria-pressed", "true");
    await expect(
      page.getByRole("textbox", { name: "Name", exact: true }),
    ).toHaveValue(LONG);
    await expect(button).not.toBeFocused();
    await page.clock.runFor(1500);
    await expect(button).toHaveAttribute("aria-pressed", "true");
    await expect(tooltip(page)).toHaveCount(0);
    const mute = await box(muteOf(button));
    await page.mouse.move(mute.x + mute.width / 2, mute.y + mute.height / 2);
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(499);
    await expect(tooltip(page)).toHaveCount(0);
    await page.clock.runFor(1);
    await expect(tipTitle(page)).toHaveText(LONG);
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
    await page.clock.runFor(499);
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
    await page.clock.runFor(500);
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
    await page.clock.runFor(500);
    await expect(tooltip(page)).toBeVisible();
    await expectBeside(page, guest);
    const above = muteOf(longButton(page));
    const at = await box(above);
    const hit = await page.evaluate(
      ([x, y]) => {
        const el = document.elementFromPoint(x as number, y as number);
        return {
          inTip: el?.closest(".ui-tip") != null,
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

  test("the tip takes no pointer: a press through it lands under it and closes it", async ({
    page,
  }) => {
    await openWithClock(page);
    const guest = shortButton(page);
    const name = await box(nameOf(guest));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(500);
    const tip = tooltip(page);
    await expect(tip).toBeVisible();
    const tipBox = await box(tip);
    const x = tipBox.x + tipBox.width / 2;
    const y = tipBox.y + tipBox.height / 2;
    expect(
      await page.evaluate(
        ([px, py]) =>
          document
            .elementFromPoint(px as number, py as number)
            ?.closest(".ui-tip") != null,
        [x, y],
      ),
    ).toBe(false);
    await page.mouse.move(x, y);
    await expect(tip).toBeVisible();
    await page.mouse.down();
    await expect(tip).toHaveCount(0);
    await page.mouse.up();
    await expect(guest).toHaveAttribute("aria-pressed", "false");
    await expect(longButton(page)).toHaveAttribute("aria-pressed", "false");
    await page.clock.resume();
    await focusByTab(page, guest);
    await expect(tipTitle(page)).toHaveText(SHORT);
  });

  test("a name that fits is quiet: only its status is in the tip", async ({
    page,
  }) => {
    await openWithClock(page);
    const guest = shortButton(page);
    expectQuiet(await nameFits(nameOf(guest)));
    const name = await box(nameOf(guest));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(500);
    await expect(tipTitle(page)).toHaveText(SHORT);
    await expect(tooltip(page).locator(".ui-tip-detail")).toHaveText(STALE);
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
    await expect(tooltip(page)).toContainText("Mute.");
  });

  test("a keyboard-moved track takes its open name tip with it", async ({
    page,
  }) => {
    await open(page);
    const button = longButton(page);
    await focusByTab(page, button);
    await expect(tipTitle(page)).toHaveText(LONG);
    const before = await box(button);
    await page.keyboard.press("Shift+ArrowDown");
    await expect
      .poll(async () => (await box(button)).y)
      .toBeGreaterThan(before.y + 10);
    await expect(button).toBeFocused();
    await expect(tooltip(page)).toHaveCount(1);
    await expect
      .poll(async () =>
        Math.abs((await box(tooltip(page))).y - (await box(button)).y),
      )
      .toBeLessThanOrEqual(1);
    await expectBeside(page, button);
  });

  test("after a click opens the Inspector, one Escape closes it, the focus it gives back opens no tip, and the next Escape clears the selection", async ({
    page,
  }) => {
    await open(page);
    const button = longButton(page);
    const name = await box(nameOf(button));
    await page.mouse.click(name.x + name.width / 2, name.y + name.height / 2);
    await expect(button).toHaveAttribute("aria-pressed", "true");
    const field = page.getByRole("textbox", { name: "Name", exact: true });
    await expect(field).toHaveValue(LONG);
    await expect(button).not.toBeFocused();
    await page.mouse.move(400, 640);
    await page.keyboard.press("Escape");
    await expect(field).toHaveCount(0);
    await expect(button).toBeFocused();
    await expect(tooltip(page)).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(button).toHaveAttribute("aria-pressed", "false");
    await expect(button).toBeFocused();
    await expect(tooltip(page)).toHaveCount(0);
    await page.keyboard.press("Tab");
    await focusByTab(page, button, "Shift+Tab");
    await expect(tipTitle(page)).toHaveText(LONG);
  });

  test("a name that fits shows only its status, and Mute and Solo show their own tips", async ({
    page,
  }) => {
    await openWithClock(page);
    const guest = shortButton(page);
    await guest.hover();
    await page.clock.runFor(500);
    await expect(tipTitle(page)).toHaveText(SHORT);
    await expect(tooltip(page).locator(".ui-tip-detail")).toHaveText(STALE);
    await page.mouse.move(400, 640);
    await expect(tooltip(page)).toHaveCount(0);
    await page.clock.runFor(300);
    await focusByTab(page, guest);
    await expect(tipTitle(page)).toHaveText(SHORT);
    await page.keyboard.press("Escape");
    await expect(tooltip(page)).toHaveCount(0);
    await page.mouse.move(400, 640);
    const long = await box(nameOf(longButton(page)));
    await page.mouse.move(long.x + long.width / 2, long.y + long.height / 2);
    await page.clock.runFor(499);
    await expect(tooltip(page)).toHaveCount(0);
    await page.clock.runFor(1);
    await expect(tipTitle(page)).toHaveText(LONG);
    await page.mouse.move(400, 640);
    await expect(tooltip(page)).toHaveCount(0);
    for (const control of [muteOf, soloOf]) {
      const button = control(longButton(page));
      await button.hover({ force: true });
      // The first move reveals the control; the engine reads the next one.
      await button.hover({ position: { x: 4, y: 4 } });
      await page.clock.runFor(1000);
      await expect(tipTitle(page)).toHaveText(
        (await button.getAttribute("data-tip"))!,
      );
    }
  });

  test("Escape cancels a level drag started under the open name tip, and nothing is saved", async ({
    page,
  }) => {
    await openWithClock(page);
    const button = longButton(page);
    const level = levelOf(button);
    const before = (await level.getAttribute("aria-valuetext")) ?? "";
    let writes = 0;
    page.on("request", (request) => {
      if (
        request.method() === "POST" &&
        request.url().includes("/api/document/command") &&
        request.postDataJSON()?.type === "SetTrackFader"
      )
        writes += 1;
    });
    const name = await box(nameOf(button));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(500);
    await expect(tipTitle(page)).toHaveText(LONG);
    await page.clock.resume();
    const at = await box(level);
    const x = at.x + at.width / 2;
    const y = at.y + at.height / 2;
    await page.mouse.move(x, y, { steps: 4 });
    await expect(tooltip(page)).toBeVisible();
    await page.mouse.down();
    await page.mouse.move(x + 60, y, { steps: 8 });
    await page.keyboard.press("Escape");
    await page.mouse.move(x + 80, y, { steps: 4 });
    await page.mouse.up();
    await expect(level).toHaveAttribute("aria-valuetext", before);
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x - 30, y, { steps: 8 });
    await page.mouse.up();
    await expect.poll(() => writes).toBe(1);
    await expect(level).not.toHaveAttribute("aria-valuetext", before);
  });

  test("Escape closes a keyboard-opened tip the pointer rests on, and it stays closed", async ({
    page,
  }) => {
    await open(page);
    const button = longButton(page);
    await focusByTab(page, button);
    const tip = tooltip(page);
    await expect(tipTitle(page)).toHaveText(LONG);
    const tipBox = await box(tip);
    const y = tipBox.y + tipBox.height / 2;
    await page.mouse.move(right(tipBox) + 24, y);
    await page.mouse.move(right(tipBox) - 4, y, { steps: 4 });
    await page.keyboard.press("Escape");
    await expect(tip).toHaveCount(0);
    await page.mouse.move(right(tipBox) - 6, y);
    await expect(tip).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(tip).toHaveCount(0);
    await expect(button).toBeFocused();
  });

  test("a tip Escape closed stays closed while the pointer crosses its header, and only one tip shows", async ({
    page,
  }) => {
    await openWithClock(page);
    const button = longButton(page);
    await focusByTab(page, button);
    await expect(tipTitle(page)).toHaveText(LONG);
    await page.keyboard.press("Escape");
    await expect(tooltip(page)).toHaveCount(0);
    const centre = (b: Box) => [b.x + b.width / 2, b.y + b.height / 2];
    const [nameX, nameY] = centre(await box(nameOf(button)));
    const [muteX, muteY] = centre(await box(muteOf(button)));
    await page.mouse.move(nameX, nameY);
    await page.clock.runFor(500);
    await page.mouse.move(muteX, muteY, { steps: 4 });
    await page.mouse.move(400, 640, { steps: 4 });
    await page.clock.runFor(500);
    await expect(tooltip(page)).toHaveCount(0);
    await page.mouse.move(muteX, muteY);
    await page.clock.runFor(500);
    await page.mouse.move(400, 640);
    await page.clock.runFor(500);
    await expect(tooltip(page)).toHaveCount(0);
    const [guestX, guestY] = centre(await box(nameOf(shortButton(page))));
    await page.mouse.move(guestX, guestY);
    await page.clock.runFor(500);
    await expect(tipTitle(page)).toHaveText(SHORT);
    await expect(tooltip(page)).toHaveCount(1);
    await expect(button).toBeFocused();
  });

  test("a press in the gap beside the header lands on the lane under it, not on the tip", async ({
    page,
  }) => {
    await openWithClock(page);
    const button = longButton(page);
    const name = await box(nameOf(button));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(500);
    await expect(tipTitle(page)).toHaveText(LONG);
    await page.clock.resume();
    const header = await box(headerOf(button));
    const tipBox = await box(tooltip(page));
    const x = (right(header) + tipBox.x) / 2;
    const y = name.y + name.height / 2;
    const under = await page.evaluate(
      ([px, py]) => {
        const el = document.elementFromPoint(px as number, py as number);
        Object.assign(window, { gapTarget: el, gapPressed: null });
        document.addEventListener(
          "pointerdown",
          (event) => Object.assign(window, { gapPressed: event.target }),
          { once: true, capture: true },
        );
        return {
          inTip: el?.closest(".ui-tip") != null,
          inHeader: el?.closest(".sys-track") != null,
        };
      },
      [x, y],
    );
    expect(under).toEqual({ inTip: false, inHeader: false });
    await page.mouse.move(x, y, { steps: 4 });
    await expect(tooltip(page)).toBeVisible();
    await page.mouse.down();
    await expect(tooltip(page)).toHaveCount(0);
    await page.mouse.up();
    expect(
      await page.evaluate(() => {
        const seen = window as unknown as {
          gapTarget: Element;
          gapPressed: Element;
        };
        const clip = (el: Element) => el.closest("[data-clip-id]");
        return {
          inTip: seen.gapPressed.closest(".ui-tip") !== null,
          inHeader: seen.gapPressed.closest(".sys-track") !== null,
          sameClip: clip(seen.gapPressed) === clip(seen.gapTarget),
        };
      }),
    ).toEqual({ inTip: false, inHeader: false, sameClip: true });
    await expect(button).toHaveAttribute("aria-pressed", "false");
  });

  test("Shift+S solos the lane a mouse range was dragged on, not a header the mouse clicked or the palette gave focus back to", async ({
    page,
  }) => {
    await open(page);
    const reference = longButton(page);
    await reference.click();
    await reference.click();
    await expect(reference).toBeFocused();
    const gap = await page.evaluate(() => {
      const lane = document.querySelector('.lane-row[data-track-id="guest"]');
      if (!lane) return null;
      const area = lane.getBoundingClientRect();
      for (let y = area.top + 4; y < area.bottom; y += 6) {
        for (let x = area.right - 120; x > area.left + 40; x -= 6) {
          const hit = document.elementFromPoint(x, y);
          if (hit && lane.contains(hit) && !hit.closest("button")) {
            return { x, y };
          }
        }
      }
      return null;
    });
    if (!gap) throw new Error("no empty gap in the guest lane");
    const from = gap.x;
    const y = gap.y;
    await page.mouse.move(from, y);
    await page.mouse.down();
    await page.mouse.move(from - 40, y, { steps: 6 });
    await page.mouse.up();
    await expect(reference).toBeFocused();
    await page.keyboard.press("/");
    await expect(page.getByRole("dialog")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toBeHidden();
    await expect(reference).toBeFocused();
    await page.keyboard.press("Shift+S");
    await expect(
      headerOf(shortButton(page)).getByRole("button", { name: "Solo guest" }),
    ).toHaveAttribute("aria-pressed", "true");
    await expect(soloOf(reference)).toHaveAttribute("aria-pressed", "false");
  });

  test("M keeps acting on the selected track after the palette hands focus back to another header's Solo", async ({
    page,
  }) => {
    await open(page);
    const reference = longButton(page);
    const guest = shortButton(page);
    const guestMute = headerOf(guest).getByRole("button", {
      name: "Mute guest",
    });
    await guest.click();
    await guest.click();
    await expect(guest).toHaveAttribute("aria-pressed", "true");
    await headerOf(reference).hover();
    await soloOf(reference).click();
    await soloOf(reference).click();
    await expect(soloOf(reference)).toBeFocused();
    await page.keyboard.press("m");
    await expect(guestMute).toHaveAttribute("aria-pressed", "true");
    await page.keyboard.press("/");
    await expect(soloOf(reference)).not.toBeFocused();
    await page.keyboard.press("Escape");
    await expect(soloOf(reference)).toBeFocused();
    await page.keyboard.press("m");
    await expect(guestMute).toHaveAttribute("aria-pressed", "false");
    await expect(muteOf(reference)).toHaveAttribute("aria-pressed", "false");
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
    const name = await box(nameOf(button));
    await walkOntoTip(page, {
      x: name.x + name.width / 2,
      y: name.y + name.height / 2,
    });
  });

  test("the tip covers no other header, and neither it nor a press on it takes the click from what is under it", async ({
    page,
  }) => {
    await openWithClock(page);
    const guest = shortButton(page);
    await page.evaluate(() => {
      document.documentElement.dir = "rtl";
    });
    const name = await box(nameOf(guest));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await page.clock.runFor(500);
    await expect(tooltip(page)).toBeVisible();
    await expectBeside(page, guest, true);
    const above = await box(muteOf(longButton(page)));
    const hit = await page.evaluate(
      ([x, y]) => {
        const el = document.elementFromPoint(x as number, y as number);
        return {
          inTip: el?.closest(".ui-tip") != null,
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
    await expect(tooltip(page)).toHaveCount(0);
    await page.mouse.up();
    await page.clock.resume();
    await expect(guest).toHaveAttribute("aria-pressed", "false");
    await expect(longButton(page)).toHaveAttribute("aria-pressed", "false");
  });
});

test.describe("laptop 1280x800, 125 percent text on the shortest lane", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("the one-row header keeps its Mute and Solo clear of the tip, and the pointer reaches the tip across them", async ({
    page,
  }) => {
    await pinFixedLaneHeight(page, 72);
    await open(page);
    await setRootFontSize(page, 20);
    const button = longButton(page);
    const main = await box(button);
    const mute = muteOf(button);
    const at = await box(mute);
    near(at.y + at.height / 2, main.y + main.height / 2, 2);
    expect(at.x).toBeGreaterThan(right(main) - 1);
    const name = await box(nameOf(button));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await expect(tipTitle(page)).toHaveText(LONG);
    await expectBeside(page, button);
    await walkOntoTip(page, {
      x: name.x + name.width / 2,
      y: name.y + name.height / 2,
    });
    await page.mouse.move(at.x + at.width / 2, at.y + at.height / 2);
    await expect(tooltip(page)).toBeVisible();
    await page.mouse.down();
    await page.mouse.up();
    await expect(mute).toHaveAttribute("aria-pressed", "true");
    await expect(button).toHaveAttribute("aria-pressed", "false");
  });
});

test.describe("laptop 1280x800, 200 percent text", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("the name stays beside the avatar in the one-row header and still opens its tip", async ({
    page,
  }) => {
    await open(page);
    await setRootFontSize(page, 32);
    const button = longButton(page);
    const name = await box(nameOf(button));
    expect(name.width).toBeGreaterThan(40);
    const header = await box(headerOf(button));
    expect(right(name)).toBeLessThanOrEqual(right(header) + 0.5);
    await button.locator(".sys-track-avatar").hover();
    await expect(tooltip(page)).toBeVisible();
    await expect(tipTitle(page)).toHaveText(LONG);
  });
});

for (const viewport of [
  { width: 1280, height: 800 },
  { width: 820, height: 1180 },
  { width: 844, height: 390 },
]) {
  const size = `${viewport.width}x${viewport.height}`;
  test.describe(`${size}, 200 percent text, keyboard focus`, () => {
    test.use({ viewport });

    test("the focus ring shows on all four sides, clear of the avatar and name", async ({
      page,
    }) => {
      await open(page);
      await setRootFontSize(page, 32);
      const button = longButton(page);
      await focusByTab(page, button);
      const ring = await button.evaluate((el) => {
        const style = getComputedStyle(el);
        return {
          style: style.outlineStyle,
          width: Number.parseFloat(style.outlineWidth),
          offset: Number.parseFloat(style.outlineOffset),
        };
      });
      expect(ring.style).toBe("solid");
      expect(ring.width).toBeGreaterThan(0);
      const main = await box(button);
      const grown = (by: number): Box => ({
        x: main.x - by,
        y: main.y - by,
        width: main.width + 2 * by,
        height: main.height + 2 * by,
      });
      const within = (inner: Box, outer: Box) => {
        expect(inner.x).toBeGreaterThanOrEqual(outer.x - 0.5);
        expect(inner.y).toBeGreaterThanOrEqual(outer.y - 0.5);
        expect(right(inner)).toBeLessThanOrEqual(right(outer) + 0.5);
        expect(bottom(inner)).toBeLessThanOrEqual(bottom(outer) + 0.5);
      };
      within(grown(ring.offset + ring.width), await box(row(button)));
      const clear = grown(Math.min(ring.offset, 0));
      within(await box(button.locator(".sys-track-avatar")), clear);
      within(await box(nameOf(button)), clear);
      expect(right(await box(nameOf(button)))).toBeLessThanOrEqual(
        right(await box(headerOf(button))) + 0.5,
      );
    });
  });
}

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

  test("a trackpad pointer reaches the tip from the foot of the name button, one pixel at a time", async ({
    page,
  }) => {
    await preconditions(page);
    const button = longButton(page);
    const name = await box(nameOf(button));
    await page.mouse.move(name.x + name.width / 2, name.y + name.height / 2);
    await expect(tipTitle(page)).toHaveText(LONG);
    await expectBeside(page, button);
    const main = await box(button);
    await walkOntoTip(page, {
      x: name.x + name.width / 2,
      y: bottom(main) - 1,
    });
  });

  test("after a tap on the name, the next keyboard focus on it shows the tip", async ({
    page,
  }) => {
    await preconditions(page);
    const button = longButton(page);
    await button.tap();
    await expect(button).toHaveAttribute("aria-pressed", "true");
    await expect(button).not.toBeFocused();
    await expect(tooltip(page)).toHaveCount(0);
    await focusByTab(page, button, "Shift+Tab");
    await expect(tipTitle(page)).toHaveText(LONG);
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

  test("a set level keeps the whole level box: a tap at its edge edits, and a double tap resets", async ({
    page,
    context,
    browserName,
  }) => {
    await preconditions(page);
    const button = longButton(page);
    const level = levelOf(button);
    await level.focus();
    for (let step = 0; step < 4; step += 1)
      await page.keyboard.press("ArrowUp");
    await expect(level).toHaveAttribute("aria-valuenow", "2");
    await expect(headerOf(button)).toHaveAttribute("data-set", "true");
    await expectTwoRows(page);
    const header = await box(headerOf(button));
    for (const reset of await headerOf(button)
      .locator(".sys-scrub-reset")
      .all()) {
      if (!(await reset.isVisible())) continue;
      const at = await box(reset);
      expect(at.x).toBeGreaterThanOrEqual(header.x - 0.5);
      expect(right(at)).toBeLessThanOrEqual(right(header) + 0.5);
      expect(isOverlapping(at, await box(level))).toBe(false);
    }
    const at = await box(level);
    const y = at.y + at.height / 2;
    for (let x = Math.ceil(at.x) + 1; x < right(at) - 1; x += 2)
      expect(
        await level.evaluate(
          (el, [px, py]) => {
            const hit = document.elementFromPoint(px as number, py as number);
            return hit !== null && el.contains(hit);
          },
          [x, y],
        ),
      ).toBe(true);
    const finger = await newFinger(context, page, browserName);
    await finger.tap({ x: right(at) - 6, y });
    const editing = headerOf(button).getByRole("textbox", {
      name: `${LONG} level`,
    });
    await expect(editing).toBeFocused();
    await expect(editing).toHaveValue("2.0");
    await page.keyboard.press("Escape");
    await expect(level).toHaveAttribute("aria-valuenow", "2");
    await finger.tap({ x: at.x + at.width / 2, y });
    await finger.tap({ x: at.x + at.width / 2, y });
    await expect(level).toHaveAttribute("aria-valuenow", "0");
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

  test("a keyboard-opened tip hangs beside the column, clear of the header's own Mute and Solo, and a tap on Mute mutes", async ({
    page,
  }) => {
    await open(page);
    const button = longButton(page);
    await focusByTab(page, button);
    await expect(tipTitle(page)).toHaveText(LONG);
    await expectBeside(page, button);
    const mute = muteOf(button);
    const at = await box(mute);
    await page.touchscreen.tap(at.x + at.width / 2, at.y + at.height / 2);
    await expect(mute).toHaveAttribute("aria-pressed", "true");
    await expect(button).toHaveAttribute("aria-pressed", "false");
  });

  test("M with keyboard focus on a header mutes that track", async ({
    page,
  }) => {
    await open(page);
    const button = longButton(page);
    await expect(
      page.locator(".track-headers .sys-track-main[aria-pressed=true]"),
    ).toHaveCount(0);
    await focusByTab(page, button);
    await expect(muteOf(button)).toHaveAttribute("aria-pressed", "false");
    await page.keyboard.press("m");
    await expect(muteOf(button)).toHaveAttribute("aria-pressed", "true");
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
