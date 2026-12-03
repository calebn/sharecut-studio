import { devices, expect, test } from "@playwright/test";
import { expectStoryAxeClean } from "../e2e/axe";
import { newFinger } from "../e2e/finger";
import { storybookUrl } from "./server";
import { storyUrl } from "./storyUrl";

/**
 * Real-layout checks for the Edit stage's touch-and-menu popovers. The jsdom
 * story run has no CSS, so the sizes the spec names are measured here.
 */

const LANE = "stages-edit-createmenu--lane";

async function open(
  page: import("@playwright/test").Page,
  id: string,
  width: number,
) {
  await page.setViewportSize({ width, height: 800 });
  await page.emulateMedia({ colorScheme: "light", reducedMotion: "reduce" });
  await page.goto(storyUrl(id, { theme: "light" }));
}

async function coarsePage(
  browser: import("@playwright/test").Browser,
  id: string,
) {
  const context = await browser.newContext({
    ...devices["Pixel 5"],
    baseURL: storybookUrl,
  });
  const page = await context.newPage();
  await page.emulateMedia({ colorScheme: "light", reducedMotion: "reduce" });
  await page.goto(storyUrl(id, { theme: "light" }));
  return { context, page };
}

const menu = (page: import("@playwright/test").Page) =>
  page.getByRole("menu", { name: "Create at 12:04.3 · Maya" });

/** Each row's rounded height, and whether the element at its four corners and centre is the row. */
function rowReach(page: import("@playwright/test").Page) {
  return page.getByRole("menuitem").evaluateAll((rows) =>
    rows.map((row) => {
      const r = row.getBoundingClientRect();
      const at = (x: number, y: number) =>
        document.elementFromPoint(x, y)?.closest("[role=menuitem]") === row;
      const inset = 2;
      return {
        height: Math.round(r.height),
        hit:
          at(r.left + inset, r.top + inset) &&
          at(r.right - inset, r.top + inset) &&
          at(r.left + inset, r.bottom - inset) &&
          at(r.right - inset, r.bottom - inset) &&
          at(r.left + r.width / 2, r.top + r.height / 2),
      };
    }),
  );
}

test("Stages/Edit/CreateMenu is 220 px wide with a 32 px header and 36 px rows, above the held point and clear of it", async ({
  page,
}) => {
  await open(page, LANE, 1280);
  await expect(menu(page)).toBeVisible();
  await expect(page.getByRole("menuitem")).toHaveCount(4);
  const box = await menu(page).boundingBox();
  expect(box?.width).toBe(220);
  const header = await page
    .locator(".edit-create-menu-title")
    .evaluate((el) => Math.round(el.getBoundingClientRect().height));
  expect(header).toBe(32);
  const reach = await rowReach(page);
  expect(reach.map((row) => row.height)).toEqual([36, 36, 36, 36]);
  expect(reach.every((row) => row.hit)).toBe(true);
  const dot = await page.locator(".edit-create-mark circle").boundingBox();
  if (!box || !dot) throw new Error("Menu did not render");
  await expect(menu(page)).toHaveAttribute("data-placement", "above");
  // The mark's circle (the held point) is a 24 px gap below the menu's foot.
  expect(dot.y + dot.height / 2 - (box.y + box.height)).toBeGreaterThanOrEqual(
    24,
  );
});

test("Stages/Edit/CreateMenu keeps 36 px rows and a 220 px width with Paste, and places it inside its box", async ({
  page,
}) => {
  await open(page, "stages-edit-createmenu--with-paste", 1280);
  await expect(page.getByRole("menuitem")).toHaveCount(5);
  expect((await menu(page).boundingBox())?.width).toBe(220);
  const reach = await rowReach(page);
  expect(reach.map((row) => row.height)).toEqual([36, 36, 36, 36, 36]);
  const inside = await menu(page).evaluate((el) => {
    const layer = el.closest(".edit-create-layer")?.parentElement;
    if (!layer) throw new Error("no box");
    const outer = layer.getBoundingClientRect();
    const r = el.getBoundingClientRect();
    return (
      r.left >= outer.left &&
      r.right <= outer.right &&
      r.top >= outer.top &&
      r.bottom <= outer.bottom
    );
  });
  expect(inside).toBe(true);
});

test("Stages/Edit/CreateMenu keeps the icon-to-label gap in a row with a shortcut hint, as in one without", async ({
  page,
}) => {
  await open(page, LANE, 1280);
  await expect(menu(page)).toBeVisible();
  const gaps = await page.getByRole("menuitem").evaluateAll((rows) =>
    rows.map((row) => {
      const icon = row.querySelector("svg");
      const label = row.querySelector(".ui-menu-item-label") ?? row;
      const range = document.createRange();
      const text = [...label.childNodes].find(
        (node) => node.nodeType === Node.TEXT_NODE && node.textContent?.trim(),
      );
      if (!icon || !text) throw new Error("Row has no icon or label text");
      range.selectNodeContents(text);
      return {
        hint: row.querySelector(".ui-menu-item-label") !== null,
        gap:
          range.getBoundingClientRect().left -
          icon.getBoundingClientRect().right,
      };
    }),
  );
  const hinted = gaps.filter((row) => row.hint);
  const plain = gaps.filter((row) => !row.hint);
  expect(hinted.length).toBeGreaterThan(0);
  expect(plain.length).toBeGreaterThan(0);
  for (const row of gaps) expect(row.gap).toBeGreaterThanOrEqual(8);
  for (const row of hinted)
    expect(Math.abs(row.gap - plain[0].gap)).toBeLessThanOrEqual(1);
});

test("Stages/Edit/CreateMenu has 44 px rows that take a touch at every corner under a coarse pointer", async ({
  browser,
}) => {
  const { context, page } = await coarsePage(browser, LANE);
  await expect(menu(page)).toBeVisible();
  const reach = await rowReach(page);
  await context.close();
  expect(reach.map((row) => row.height)).toEqual([44, 44, 44, 44]);
  expect(reach.every((row) => row.hit)).toBe(true);
});

test("Stages/Edit/CreateMenu flips below a point near the top and clamps 16 px inside the side edge", async ({
  page,
}) => {
  await open(page, "stages-edit-createmenu--near-edge", 1280);
  await expect(page.getByRole("menu")).toBeVisible();
  const geometry = await page.getByRole("menu").evaluate((el) => {
    const layer = el.closest(".edit-create-layer");
    const box = layer?.parentElement;
    const dot = layer?.querySelector("circle");
    if (!box || !dot) throw new Error("no box");
    const outer = box.getBoundingClientRect();
    const r = el.getBoundingClientRect();
    const d = dot.getBoundingClientRect();
    return {
      placement: el.getAttribute("data-placement"),
      gap: r.top - (d.top + d.height / 2),
      right: outer.right - 1 - r.right,
      left: r.left - outer.left,
    };
  });
  expect(geometry.placement).toBe("below");
  expect(geometry.gap).toBe(24);
  expect(geometry.right).toBe(16);
  expect(geometry.left).toBeGreaterThanOrEqual(16);
});

test("Stages/Edit/CreateMenu on a phone is a content-height Sheet with 44 px rows and no grabber", async ({
  browser,
}) => {
  const { context, page } = await coarsePage(
    browser,
    "stages-edit-createmenu--phone",
  );
  await page.getByRole("button", { name: "Create here" }).click();
  const dialog = page.getByRole("dialog", { name: "12:04.3 · Maya" });
  await expect(dialog).toBeVisible();
  await expect(page.locator(".bottom-sheet-grabber")).toHaveCount(0);
  const rows = dialog.locator(".sys-row-btn");
  await expect(rows).toHaveCount(5);
  const heights = await rows.evaluateAll((els) =>
    els.map((el) => Math.round(el.getBoundingClientRect().height)),
  );
  const sheet = await dialog.boundingBox();
  const viewport = page.viewportSize();
  await context.close();
  expect(heights).toEqual([44, 44, 44, 44, 44]);
  // Five 44 px rows and a header: far under the half detent, yet all rows show.
  expect(sheet?.height ?? 0).toBeGreaterThan(5 * 44);
  expect(sheet?.height ?? 0).toBeLessThan((viewport?.height ?? 0) * 0.5);
});

test("Stages/Edit/CreateMenu draws its time mark in the system highlight colour under forced colors", async ({
  page,
}) => {
  await page.emulateMedia({ forcedColors: "active", reducedMotion: "reduce" });
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto(storyUrl(LANE, { theme: "light" }));
  await expect(menu(page)).toBeVisible();
  const colors = await page.evaluate(() => {
    const stroke = (selector: string) => {
      const el = document.querySelector(selector);
      if (!el) throw new Error(selector);
      return getComputedStyle(el).stroke;
    };
    const probe = document.createElement("div");
    probe.style.forcedColorAdjust = "none";
    probe.style.backgroundColor = "Highlight";
    document.body.append(probe);
    const highlight = getComputedStyle(probe).backgroundColor;
    probe.remove();
    const panel = document.querySelector(".edit-create-menu");
    if (!panel) throw new Error("no menu");
    return {
      highlight,
      line: stroke(".edit-create-mark line"),
      dot: stroke(".edit-create-mark circle"),
      border: getComputedStyle(panel).borderTopColor,
      well: getComputedStyle(panel).backgroundColor,
    };
  });
  expect(colors.line).toBe(colors.highlight);
  expect(colors.dot).toBe(colors.highlight);
  expect(colors.border).not.toBe(colors.well);
});

test("Stages/Edit/CreateMenu: Escape closes it and no window listener hears the key, and Tab out closes it", async ({
  page,
}) => {
  await open(page, LANE, 1280);
  await expect(menu(page)).toBeVisible();
  await expect(page.getByRole("menuitem").first()).toBeFocused();
  await page.evaluate(() => {
    const heard: string[] = [];
    Object.assign(window, { heard });
    window.addEventListener("keydown", (event) => {
      heard.push(event.key);
    });
  });
  await page.keyboard.press("ArrowDown");
  await expect(page.getByRole("menuitem").nth(1)).toBeFocused();
  await page.keyboard.press("End");
  await expect(page.getByRole("menuitem").nth(3)).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(menu(page)).toHaveCount(0);
  const heard = await page.evaluate(
    () => (window as unknown as { heard: string[] }).heard,
  );
  // The menu takes Escape before any later window listener, such as the keymap.
  expect(heard).not.toContain("Escape");
  expect(heard).toContain("End");

  await page.getByRole("button", { name: "Open the menu again" }).click();
  await expect(menu(page)).toBeVisible();
  await page.getByRole("menuitem").last().focus();
  await page.keyboard.press("Tab");
  await expect(menu(page)).toHaveCount(0);
});

/*
 * Stages/Edit/TargetChooser. The story host is a fixture with a stub grammar
 * (hold, slide, lift), so these prove the leaf's geometry and its over, pick
 * and cancel contract under a real touch, not the app's hit router. Chromium
 * only: other engines may send a click after a lift to a different element.
 */

const CHOOSER = "stages-edit-targetchooser";
const CHIPS = "[data-target-id]";

type Page = import("@playwright/test").Page;
type Rect = { x: number; y: number; width: number; height: number };

async function touchPage(
  browser: import("@playwright/test").Browser,
  id: string,
  width = 393,
) {
  const context = await browser.newContext({
    ...devices["Pixel 5"],
    viewport: { width, height: 851 },
    baseURL: storybookUrl,
  });
  const page = await context.newPage();
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto(storyUrl(id, { theme: "light" }));
  return { context, page };
}

async function box(page: Page): Promise<Rect> {
  const rect = await page.locator("[data-chooser-surface]").boundingBox();
  if (!rect) throw new Error("No press surface");
  return rect;
}

function chipRects(page: Page): Promise<(Rect & { id: string | null })[]> {
  return page.locator(CHIPS).evaluateAll((chips) =>
    chips.map((chip) => {
      const r = chip.getBoundingClientRect();
      return {
        id: chip.getAttribute("data-target-id"),
        x: r.left,
        y: r.top,
        width: r.width,
        height: r.height,
      };
    }),
  );
}

const centre = (r: Rect) => ({ x: r.x + r.width / 2, y: r.y + r.height / 2 });

const readout = (page: Page) => page.locator("p[aria-live=polite]");

/** Presses `press` (in the surface) and holds until the fan is open there. */
async function holdOpen(
  page: Page,
  finger: Awaited<ReturnType<typeof newFinger>>,
  press: { x: number; y: number },
) {
  await finger.down(press);
  await expect(page.getByRole("menu")).toHaveCount(0);
  await expect(page.getByRole("menu")).toBeVisible({ timeout: 2000 });
}

test("Stages/Edit/TargetChooser opens after a 500 ms hold with 44 px chips fanned 56 px above the finger, the outer ones 28 px clear of it", async ({
  browser,
  browserName,
}) => {
  // The Gesture story starts closed, so the hold is what opens the fan.
  const { context, page } = await touchPage(browser, `${CHOOSER}--gesture`);
  await expect(page.getByRole("menu")).toHaveCount(0);
  const finger = await newFinger(context, page, browserName);
  const surface = await box(page);
  const press = { x: surface.x + 180, y: surface.y + 270 };
  await holdOpen(page, finger, press);
  const chips = await chipRects(page);
  await finger.up();
  await context.close();
  expect(chips).toHaveLength(4);
  for (const chip of chips) {
    expect(chip.width).toBeCloseTo(44, 0);
    expect(chip.height).toBeCloseTo(44, 0);
  }
  // 52 px apart, centred on the press point.
  expect(chips.map((chip) => Math.round(centre(chip).x - press.x))).toEqual([
    -78, -26, 26, 78,
  ]);
  const [outer, inner] = [chips[0], chips[1]];
  expect(press.y - centre(outer).y).toBeCloseTo(50, 0);
  expect(press.y - centre(inner).y).toBeCloseTo(55.33, 0);
  for (const chip of chips) {
    expect(press.y - (chip.y + chip.height)).toBeGreaterThanOrEqual(27.5);
  }
  expect(press.y - (outer.y + outer.height)).toBeCloseTo(28, 0);
});

test("Stages/Edit/TargetChooser: sliding onto a chip marks it with its caption and lifting there picks it once", async ({
  browser,
  browserName,
}) => {
  const { context, page } = await touchPage(
    browser,
    `${CHOOSER}--four-targets`,
  );
  const finger = await newFinger(context, page, browserName);
  const surface = await box(page);
  await holdOpen(page, finger, { x: surface.x + 180, y: surface.y + 270 });
  const second = (await chipRects(page))[1];
  await finger.slide(centre(second), 6, 30);
  await expect(page.locator(`${CHIPS}.is-over`)).toHaveAttribute(
    "data-target-id",
    second.id ?? "",
  );
  await expect(page.locator(".edit-target-chooser-caption")).toHaveText(
    "Cut at 12:04.3",
  );
  await finger.up();
  await expect(page.getByRole("menu")).toHaveCount(0);
  await expect(readout(page)).toHaveText("Picked: Cut at 12:04.3");
  await expect(readout(page)).toHaveAttribute("data-picks", "1");
  await expect(readout(page)).toHaveAttribute("data-cancels", "0");
  await context.close();
});

const HINT = "Tap an item, or tap away";

const hintBox = (page: Page) =>
  page.locator(".edit-target-chooser-caption[data-hint]").evaluate((el) => {
    const r = el.getBoundingClientRect();
    return {
      clipped: el.scrollWidth > el.clientWidth,
      left: r.left,
      right: r.right,
      top: r.top,
      bottom: r.bottom,
    };
  });

test("Stages/Edit/TargetChooser: lifting anywhere but on a chip keeps it open with the hint; a tap away cancels and picks nothing", async ({
  browser,
  browserName,
}) => {
  const { context, page } = await touchPage(
    browser,
    `${CHOOSER}--four-targets`,
  );
  const finger = await newFinger(context, page, browserName);
  const surface = await box(page);
  const press = { x: surface.x + 180, y: surface.y + 270 };
  await holdOpen(page, finger, press);
  await finger.slide({ x: press.x, y: press.y + 30 }, 4, 30);
  await expect(page.locator(`${CHIPS}.is-over`)).toHaveCount(0);
  await finger.up();
  await expect(page.getByRole("menu")).toBeVisible();
  const caption = page.locator(".edit-target-chooser-caption");
  await expect(caption).toHaveText(HINT);
  expect((await hintBox(page)).clipped).toBe(false);
  await expect(page.locator(`${CHIPS}.is-over`)).toHaveCount(0);
  // A key makes the first chip's ring eligible; the ring stays off beside the hint.
  await page.keyboard.press("ArrowDown");
  const first = page.locator(CHIPS).first();
  await expect(first).toBeFocused();
  expect(await first.evaluate((el) => el.matches(":focus-visible"))).toBe(true);
  const rings = () =>
    page
      .locator(CHIPS)
      .evaluateAll((els) => els.map((el) => getComputedStyle(el).outlineStyle));
  expect(await rings()).toEqual(["none", "none", "none", "none"]);
  await expect(readout(page)).toHaveAttribute("data-cancels", "0");
  await expect(readout(page)).toHaveAttribute("data-picks", "0");
  await finger.down({ x: surface.x + 20, y: surface.y + 20 });
  await finger.up();
  await expect(page.getByRole("menu")).toHaveCount(0);
  await expect(readout(page)).toHaveText("Cancelled");
  await expect(readout(page)).toHaveAttribute("data-picks", "0");
  await expect(readout(page)).toHaveAttribute("data-cancels", "1");
  await context.close();
});

test("Stages/Edit/TargetChooser keeps the keyboard focus ring on the focused chip while no hint shows", async ({
  browser,
}) => {
  const { context, page } = await touchPage(
    browser,
    `${CHOOSER}--four-targets`,
  );
  await expect(page.getByRole("menu")).toBeVisible();
  await page.keyboard.press("ArrowRight");
  await expect(page.locator(CHIPS).nth(1)).toBeFocused();
  await expect(page.locator("[data-hint]")).toHaveCount(0);
  const ring = await page
    .locator(CHIPS)
    .nth(1)
    .evaluate((el) => getComputedStyle(el).outlineStyle);
  await context.close();
  expect(ring).not.toBe("none");
});

test("Stages/Edit/TargetChooser lifted at large text wraps the hint inside 16 px gutters and clear of the chips", async ({
  browser,
}) => {
  const { context, page } = await touchPage(
    browser,
    `${CHOOSER}--phone-lifted-large-text`,
    360,
  );
  await expect(page.getByRole("menu")).toBeVisible();
  await expect(page.locator(".edit-target-chooser-caption")).toHaveText(HINT);
  const surface = await box(page);
  const hint = await hintBox(page);
  const chips = await chipRects(page);
  await context.close();
  expect(hint.clipped).toBe(false);
  expect(hint.left).toBeGreaterThanOrEqual(surface.x + 16);
  expect(hint.right).toBeLessThanOrEqual(surface.x + surface.width - 16);
  for (const chip of chips) {
    const apart =
      hint.right <= chip.x ||
      chip.x + chip.width <= hint.left ||
      hint.bottom <= chip.y ||
      chip.y + chip.height <= hint.top;
    expect(apart, `${chip.id} meets the hint`).toBe(true);
  }
});

test("Stages/Edit/TargetChooser: a finger that moves before the hold ends never opens it", async ({
  browser,
  browserName,
}) => {
  const { context, page } = await touchPage(browser, `${CHOOSER}--two-targets`);
  // A fake clock, so the hold's 500 ms timer fires at once if the move did not
  // cancel it, instead of the test waiting on real time.
  await page.clock.install();
  const finger = await newFinger(context, page, browserName);
  const surface = await box(page);
  const press = { x: surface.x + 180, y: surface.y + 270 };
  await finger.down(press);
  await finger.move({ x: press.x + 14, y: press.y });
  await page.clock.fastForward(1500);
  await expect(page.getByRole("menu")).toHaveCount(0);
  await finger.up();
  await expect(readout(page)).toHaveText("");
  await context.close();
});

test("Stages/Edit/TargetChooser keeps its chips 16 px inside the box at a side edge without flipping", async ({
  browser,
}) => {
  const { context, page } = await touchPage(browser, `${CHOOSER}--near-edge`);
  await expect(page.getByRole("menu")).toBeVisible();
  const outer = await box(page);
  const chips = await chipRects(page);
  const placement = await page.getByRole("menu").getAttribute("data-placement");
  await context.close();
  expect(placement).toBe("above");
  expect(chips).toHaveLength(4);
  expect(chips[0].x - outer.x).toBeCloseTo(16, 0);
});

test("Stages/Edit/TargetChooser flips below a point near the top, 28 px clear of it at the outer chips", async ({
  browser,
}) => {
  const { context, page } = await touchPage(browser, `${CHOOSER}--near-top`);
  await expect(page.getByRole("menu")).toBeVisible();
  const outer = await box(page);
  const chips = await chipRects(page);
  const placement = await page.getByRole("menu").getAttribute("data-placement");
  await context.close();
  expect(placement).toBe("below");
  const pressY = outer.y + 40;
  for (const chip of chips) {
    expect(chip.y - pressY).toBeGreaterThanOrEqual(27.5);
  }
});

test("Stages/Edit/TargetChooser on a phone holds five 44 px chips inside 16 px gutters, each taking a touch at every corner", async ({
  browser,
}) => {
  const { context, page } = await touchPage(browser, `${CHOOSER}--phone`, 360);
  await expect(page.getByRole("menu")).toBeVisible();
  const outer = await box(page);
  const reach = await page.locator(CHIPS).evaluateAll((chips) =>
    chips.map((chip) => {
      const r = chip.getBoundingClientRect();
      const at = (x: number, y: number) =>
        document.elementFromPoint(x, y)?.closest("[data-target-id]") === chip;
      const inset = 4;
      return {
        size: [
          (chip as HTMLElement).offsetWidth,
          (chip as HTMLElement).offsetHeight,
        ],
        hit:
          at(r.left + r.width / 2, r.top + r.height / 2) &&
          at(r.left + inset, r.top + r.height / 2) &&
          at(r.right - inset, r.top + r.height / 2) &&
          at(r.left + r.width / 2, r.top + inset) &&
          at(r.left + r.width / 2, r.bottom - inset),
      };
    }),
  );
  const chips = await chipRects(page);
  await context.close();
  expect(reach.map((chip) => chip.size)).toEqual(Array(5).fill([44, 44]));
  expect(reach.every((chip) => chip.hit)).toBe(true);
  expect(chips[0].x - outer.x).toBeGreaterThanOrEqual(16);
  const last = chips[4];
  expect(outer.x + outer.width - (last.x + last.width)).toBeGreaterThanOrEqual(
    16,
  );
});

test("Stages/Edit/TargetChooser pressed 6 px from the left edge of a 360 px phone keeps the leftmost chip 16 px in and the rightmost at 268 px from the box edge", async ({
  browser,
}) => {
  const { context, page } = await touchPage(
    browser,
    `${CHOOSER}--phone-edge`,
    360,
  );
  await expect(page.getByRole("menu")).toBeVisible();
  const outer = await box(page);
  const chips = await chipRects(page);
  await context.close();
  expect(chips).toHaveLength(5);
  expect(chips[0].x - outer.x).toBeCloseTo(16, 0);
  const last = chips[4];
  // Five chips 52 px apart from the 16 px gutter: the last ends at 38 + 4 * 52 + 22.
  expect(last.x + last.width - outer.x).toBeCloseTo(268, 0);
});

test("Stages/Edit/TargetChooser ellipsizes a long caption inside 15 rem on a phone", async ({
  browser,
}) => {
  const { context, page } = await touchPage(browser, `${CHOOSER}--phone`, 360);
  const caption = page.locator(".edit-target-chooser-caption");
  await expect(caption).toBeVisible();
  const measured = await caption.evaluate((el) => ({
    clipped: el.scrollWidth > el.clientWidth,
    width: el.getBoundingClientRect().width,
    overflow: getComputedStyle(el).textOverflow,
    left: el.getBoundingClientRect().left,
    right: el.getBoundingClientRect().right,
  }));
  await context.close();
  expect(measured.clipped).toBe(true);
  expect(measured.overflow).toBe("ellipsis");
  expect(measured.width).toBeLessThanOrEqual(240);
  expect(measured.left).toBeGreaterThanOrEqual(0);
  expect(measured.right).toBeLessThanOrEqual(360);
});

const LARGE_ROOT_PX = 24;

/** Opens a large-text chooser story in a `width` px phone and measures its geometry. */
async function largeTextFan(
  browser: import("@playwright/test").Browser,
  id: string,
  width: number,
) {
  const { context, page } = await touchPage(browser, id, width);
  await page.emulateMedia({ colorScheme: "light", reducedMotion: "reduce" });
  await expect(page.getByRole("menu")).toBeVisible();
  const surface = await box(page);
  const chips = await chipRects(page);
  const caption = await page
    .locator(".edit-target-chooser-caption")
    .evaluate((el) => {
      const r = el.getBoundingClientRect();
      return {
        left: r.left,
        right: r.right,
        top: r.top,
        clipped: el.scrollWidth > el.clientWidth,
      };
    })
    .catch(() => null);
  const page_ = await page.evaluate(() => ({
    rootPx: Number.parseFloat(
      getComputedStyle(document.documentElement).fontSize,
    ),
    scrolls:
      document.documentElement.scrollWidth >
      document.documentElement.clientWidth,
  }));
  return {
    context,
    page,
    surface,
    chips,
    caption,
    captionTop: caption?.top,
    ...page_,
  };
}

/** The chip diameter the math picks in a tall box: the touch minimum, or what `count` chips fit between 16 px gutters, never under 44 px. A short box shrinks it further. */
const expectedChip = (count: number, boxWidth: number) =>
  Math.max(
    44,
    Math.min(
      2.75 * LARGE_ROOT_PX,
      Math.floor((boxWidth - 32) / (count + ((count - 1) * 2) / 11)),
    ),
  );

for (const width of [320, 393]) {
  test(`Stages/Edit/TargetChooser at a ${LARGE_ROOT_PX} px root in a ${width} px phone scales the fan with its chips: no overlap, 28 px clear, inside the gutters`, async ({
    browser,
  }) => {
    const fan = await largeTextFan(
      browser,
      `${CHOOSER}--phone-large-text`,
      width,
    );
    await expectStoryAxeClean(fan.page);
    await fan.context.close();
    const { chips, surface } = fan;
    expect(fan.rootPx).toBe(LARGE_ROOT_PX);
    expect(chips).toHaveLength(5);
    const size = expectedChip(5, surface.width);
    expect(size).toBeLessThanOrEqual(66);
    expect(size).toBeGreaterThanOrEqual(44);
    if (width === 320) expect(size).toBe(49);
    const press = { x: surface.x + 160, y: surface.y + 256 };
    const edge = (chip: Rect) => ({
      left: chip.x,
      right: chip.x + chip.width,
      top: chip.y,
      bottom: chip.y + chip.height,
    });
    for (const [i, chip] of chips.entries()) {
      const over = chip.id === "word-1";
      expect(chip.width).toBeCloseTo(over ? size * 1.12 : size, 0);
      expect(chip.x - surface.x).toBeGreaterThanOrEqual(15.5);
      expect(
        surface.x + surface.width - (chip.x + chip.width),
      ).toBeGreaterThanOrEqual(15.5);
      for (const other of chips.slice(i + 1)) {
        const a = edge(chip);
        const b = edge(other);
        const apart =
          a.right <= b.left ||
          b.right <= a.left ||
          a.bottom <= b.top ||
          b.bottom <= a.top;
        expect(apart, `${chip.id} and ${other.id} overlap`).toBe(true);
      }
    }
    const outer = [chips[0], chips[4]];
    const clear = outer.map((chip) => press.y - (chip.y + chip.height));
    expect(Math.min(...clear)).toBeGreaterThanOrEqual(27.5);
    expect(Math.min(...clear)).toBeLessThanOrEqual(28.5);
    expect(fan.caption).not.toBeNull();
    expect(fan.caption?.clipped).toBe(true);
    expect(fan.caption?.left ?? 0).toBeGreaterThanOrEqual(surface.x + 15.5);
    expect(fan.caption?.right ?? 1e9).toBeLessThanOrEqual(
      surface.x + surface.width - 15.5,
    );
    expect(fan.scrolls).toBe(false);
    // A long caption is as wide as the layout allows: the 15 rem cap, or the
    // box less both gutters. It is not squeezed to the room right of its centre.
    const cap = fan.caption;
    const captionWidth = (cap?.right ?? 0) - (cap?.left ?? 0);
    const allowed = Math.min(15 * LARGE_ROOT_PX, surface.width - 32);
    expect(Math.abs(captionWidth - allowed)).toBeLessThan(1);
  });
}

test(`Stages/Edit/TargetChooser at a ${LARGE_ROOT_PX} px root draws four 66 px chips, the inner ones 69 px above the finger and the outer ones 61 px, in a 393 px phone`, async ({
  browser,
}) => {
  const fan = await largeTextFan(browser, `${CHOOSER}--large-text`, 393);
  await fan.context.close();
  expect(fan.chips).toHaveLength(4);
  const size = expectedChip(4, fan.surface.width);
  expect(size).toBe(66);
  const seam = fan.chips.find((chip) => chip.id === "seam-1");
  const plain = fan.chips.filter((chip) => chip.id !== "seam-1");
  expect(seam?.width).toBeCloseTo(66 * 1.12, 0);
  for (const chip of plain) expect(chip.width).toBeCloseTo(66, 0);
  const pitches = plain
    .slice(1)
    .map((chip, i) => centre(chip).x - centre(plain[i]).x);
  expect(pitches.every((pitch) => pitch >= 78 - 0.5)).toBe(true);
  expect(fan.scrolls).toBe(false);
  const press = fan.surface.y + 256;
  const rises = [...fan.chips]
    .sort((a, b) => a.x - b.x)
    .map((chip) => press - centre(chip).y);
  expect(rises).toHaveLength(4);
  [61, 69, 69, 61].forEach((rise, i) => {
    expect(Math.abs(rises[i] - rise)).toBeLessThan(1);
  });
});

test("Stages/Edit/TargetChooser at a 24 px root in a short box shrinks the chips and keeps the fan and caption inside it", async ({
  browser,
}) => {
  const fan = await largeTextFan(browser, `${CHOOSER}--short-large-text`, 393);
  await fan.context.close();
  const { surface, chips } = fan;
  expect(chips).toHaveLength(5);
  const over = chips.find((chip) => chip.id === "word-1");
  const plain = chips.filter((chip) => chip.id !== "word-1");
  expect(plain[0].width).toBeCloseTo(56, 0);
  expect(over?.width).toBeCloseTo(56 * 1.12, 0);
  for (const chip of chips) {
    expect(chip.y).toBeGreaterThanOrEqual(surface.y + 16 - 0.5);
  }
  expect(fan.captionTop ?? 0).toBeGreaterThanOrEqual(surface.y);
});

test("Stages/Edit/TargetChooser outlines the chip under a finger in the system highlight colour under forced colors, and keeps a visible border", async ({
  page,
}) => {
  await page.emulateMedia({ forcedColors: "active" });
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto(storyUrl(`${CHOOSER}--four-targets`, { theme: "light" }));
  await expect(page.locator(`${CHIPS}.is-over`)).toBeVisible();
  const colors = await page.evaluate(() => {
    const probe = (color: string) => {
      const el = document.createElement("div");
      el.style.forcedColorAdjust = "none";
      el.style.backgroundColor = color;
      document.body.append(el);
      const value = getComputedStyle(el).backgroundColor;
      el.remove();
      return value;
    };
    const over = document.querySelector(".edit-target-chooser-chip.is-over");
    if (!over) throw new Error("no chip is over");
    const style = getComputedStyle(over);
    return {
      highlight: probe("Highlight"),
      canvasText: probe("CanvasText"),
      outline: style.outlineColor,
      outlineWidth: style.outlineWidth,
      borderWidth: style.borderTopWidth,
      borderColor: style.borderTopColor,
    };
  });
  expect(colors.outline).toBe(colors.highlight);
  expect(colors.outlineWidth).not.toBe("0px");
  expect(colors.borderWidth).toBe("3px");
  expect(colors.borderColor).toBe(colors.canvasText);
});

test("Stages/Edit/TargetChooser: while a finger slides over a chip, only that chip is marked and the first chip's keyboard ring is hidden", async ({
  browser,
  browserName,
}) => {
  const { context, page } = await touchPage(browser, `${CHOOSER}--gesture`);
  const finger = await newFinger(context, page, browserName);
  const surface = await box(page);
  await holdOpen(page, finger, { x: surface.x + 180, y: surface.y + 270 });
  const chipsLocator = page.locator(CHIPS);
  await expect(chipsLocator.first()).toBeFocused();
  const second = (await chipRects(page))[1];
  await finger.slide(centre(second), 6, 30);
  await expect(page.locator(`${CHIPS}.is-over`)).toHaveAttribute(
    "data-target-id",
    second.id ?? "",
  );
  const outlines = await chipsLocator.evaluateAll((chips) => ({
    focused: chips.map((chip) => chip === document.activeElement),
    outline: chips.map((chip) => getComputedStyle(chip).outlineStyle),
  }));
  await finger.up();
  await context.close();
  expect(outlines.focused).toEqual([true, false, false, false]);
  expect(outlines.outline).toEqual(["none", "none", "none", "none"]);
});

// The keymap hold (Escape not also clearing the selection) is proved in
// TargetChooser.keymap.test.tsx; this only proves the keys reach the fan and
// that no later window listener hears Escape.
test("Stages/Edit/TargetChooser: Left, Right, Home and End move between chips, Escape cancels and no later window listener hears it, and Tab out cancels", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto(storyUrl(`${CHOOSER}--four-targets`, { theme: "light" }));
  const chips = page.getByRole("menuitem");
  await expect(chips.first()).toBeFocused();
  await page.evaluate(() => {
    const heard: string[] = [];
    Object.assign(window, { heard });
    window.addEventListener("keydown", (event) => {
      heard.push(event.key);
    });
  });
  await page.keyboard.press("ArrowRight");
  await expect(chips.nth(1)).toBeFocused();
  await page.keyboard.press("End");
  await expect(chips.nth(3)).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(chips.first()).toBeFocused();
  await page.keyboard.press("ArrowLeft");
  await expect(chips.nth(3)).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("menu")).toHaveCount(0);
  await expect(readout(page)).toHaveText("Cancelled");
  const heard = await page.evaluate(
    () => (window as unknown as { heard: string[] }).heard,
  );
  expect(heard).not.toContain("Escape");
  expect(heard).toContain("End");

  await page.getByRole("button", { name: "Open the chooser again" }).click();
  await expect(page.getByRole("menu")).toBeVisible();
  await page.getByRole("menuitem").last().focus();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("menu")).toHaveCount(0);
  await expect(readout(page)).toHaveAttribute("data-cancels", "2");
});

type TagBox = { left: number; right: number; top: number; bottom: number };

/** Measures the chips, tags and caption of an envelope-point chooser story. */
async function taggedFan(
  browser: import("@playwright/test").Browser,
  id: string,
  width: number,
) {
  const { context, page } = await touchPage(browser, id, width);
  await expect(page.getByRole("menu")).toBeVisible();
  const surface = await box(page);
  const measured = await page.evaluate(() => {
    const rect = (el: Element): TagBox => {
      const r = el.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom };
    };
    const caption = document.querySelector(".edit-target-chooser-caption");
    return {
      tags: [...document.querySelectorAll(".edit-target-chooser-tag")].map(
        rect,
      ),
      caption: caption ? rect(caption) : null,
      chips: [...document.querySelectorAll("[data-target-id]")].map((chip) => ({
        width: (chip as HTMLElement).offsetWidth,
        height: (chip as HTMLElement).offsetHeight,
      })),
    };
  });
  await context.close();
  return { surface, ...measured };
}

const overlaps = (a: TagBox, b: TagBox) =>
  a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;

for (const width of [320, 390]) {
  test(`Stages/Edit/TargetChooser draws envelope-point tags inside the 16 px gutters and clear of the caption and each other in a ${width} px phone`, async ({
    browser,
  }) => {
    const fan = await taggedFan(browser, `${CHOOSER}--envelope-points`, width);
    expect(fan.tags).toHaveLength(2);
    expect(fan.caption).not.toBeNull();
    for (const tag of fan.tags) {
      expect(tag.left - fan.surface.x).toBeGreaterThanOrEqual(16);
      expect(
        fan.surface.x + fan.surface.width - tag.right,
      ).toBeGreaterThanOrEqual(16);
      expect(overlaps(tag, fan.caption as TagBox)).toBe(false);
    }
    expect(overlaps(fan.tags[0], fan.tags[1])).toBe(false);
    for (const chip of fan.chips)
      expect([chip.width, chip.height]).toEqual([44, 44]);
  });
}

test("Stages/Edit/TargetChooser draws envelope-point tags below a point near the top at a 24 px root inside the gutters and clear of the caption", async ({
  browser,
}) => {
  const fan = await taggedFan(
    browser,
    `${CHOOSER}--envelope-points-below`,
    393,
  );
  expect(fan.tags).toHaveLength(2);
  expect(fan.caption).not.toBeNull();
  for (const tag of fan.tags) {
    expect(tag.left - fan.surface.x).toBeGreaterThanOrEqual(16);
    expect(
      fan.surface.x + fan.surface.width - tag.right,
    ).toBeGreaterThanOrEqual(16);
    expect(overlaps(tag, fan.caption as TagBox)).toBe(false);
  }
  // F4: chips overlap at 200% text
  for (const chip of fan.chips) expect(chip.width).toBe(chip.height);
});
