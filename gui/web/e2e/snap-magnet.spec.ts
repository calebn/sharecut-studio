import { expect, type Locator, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { withSharedProject } from "./guestLink";
import { openPhoneTimeline } from "./phoneTimeline";
import { setRootFontSize } from "./rootFontSize";
import { openGuestShare } from "./shareNavigation";
import {
  expectSoloVisibleAndClear,
  soloFirstTrackFromKeyboard,
} from "./soloState";
import { openProject, openToolsIfFolded, runPaletteCommand } from "./stageNav";

const NAME = "Snap to cut points";
const TOUCH_MIN = 44;

const magnet = (page: Page) => page.getByRole("button", { name: NAME });

type Box = { x: number; y: number; width: number; height: number };

async function box(target: Locator): Promise<Box> {
  const b = await target.boundingBox();
  if (!b) throw new Error("no box");
  return b;
}

async function takesTheTapAtItsCentre(page: Page, target: Locator) {
  const b = await box(target);
  return page.evaluate(
    ({ x, y }) => {
      const hit = document.elementFromPoint(x, y);
      return (
        hit?.closest("button")?.getAttribute("aria-label") ??
        hit?.getAttribute("aria-label") ??
        null
      );
    },
    { x: b.x + b.width / 2, y: b.y + b.height / 2 },
  );
}

async function contrast(page: Page, a: string, b: string): Promise<number> {
  return page.evaluate(
    ({ a, b }) => {
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 1;
      const ctx = canvas.getContext("2d", { willReadFrequently: true })!;
      const luminance = (color: string) => {
        ctx.clearRect(0, 0, 1, 1);
        ctx.fillStyle = "#000";
        ctx.fillRect(0, 0, 1, 1);
        ctx.fillStyle = color;
        ctx.fillRect(0, 0, 1, 1);
        const [r, g, bl] = [...ctx.getImageData(0, 0, 1, 1).data].map((v) => {
          const c = v / 255;
          return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
        });
        return 0.2126 * r! + 0.7152 * g! + 0.0722 * bl!;
      };
      const [hi, lo] = [luminance(a), luminance(b)].sort((p, q) => q - p);
      return (hi! + 0.05) / (lo! + 0.05);
    },
    { a, b },
  );
}

function inside(inner: Box, outer: Box, slack = 0.5): boolean {
  return (
    inner.x >= outer.x - slack &&
    inner.y >= outer.y - slack &&
    inner.x + inner.width <= outer.x + outer.width + slack &&
    inner.y + inner.height <= outer.y + outer.height + slack
  );
}

function overlaps(a: Box, b: Box): boolean {
  return (
    Math.min(a.x + a.width, b.x + b.width) > Math.max(a.x, b.x) &&
    Math.min(a.y + a.height, b.y + b.height) > Math.max(a.y, b.y)
  );
}

async function expectClearOfTrackOne(page: Page, rootPx: number, side: number) {
  await setRootFontSize(page, rootPx);
  const snap = magnet(page);
  await expect(snap).toBeVisible();
  const cell = page.locator(".track-headers-chrome");
  const first = page.locator(".track-headers .track-column-row").first();
  await expect
    .poll(async () => inside(await box(snap), await box(cell)))
    .toBe(true);
  const b = await box(snap);
  expect(overlaps(b, await box(first))).toBe(false);
  expect(Math.round(b.width)).toBe(side);
  expect(Math.round(b.height)).toBe(side);
  expect(await takesTheTapAtItsCentre(page, snap)).toBe(NAME);
  const corners = await snap.evaluate((el) => {
    const r = el.getBoundingClientRect();
    return [
      [r.left + r.width * 0.2, r.top + r.height * 0.2],
      [r.left + r.width * 0.8, r.top + r.height * 0.2],
      [r.left + r.width * 0.2, r.top + r.height * 0.8],
      [r.left + r.width * 0.8, r.top + r.height * 0.8],
    ].map(([x, y]) => el.contains(document.elementFromPoint(x!, y!)));
  });
  expect(corners).toEqual([true, true, true, true]);
}

async function scrollLanes(page: Page): Promise<number> {
  const scrolled = await page.locator(".timeline-scroll").evaluate((el) => {
    el.scrollTop = 200;
    return el.scrollTop;
  });
  await page.evaluate(
    () => new Promise((done) => requestAnimationFrame(() => done(null))),
  );
  return scrolled;
}

async function headerAndLaneTops(page: Page) {
  return page.evaluate(() => {
    const tops = (selector: string) =>
      [...document.querySelectorAll(selector)].map((el) =>
        Math.round(el.getBoundingClientRect().top),
      );
    return {
      headers: tops(".track-headers .track-column-row"),
      lanes: tops(".timeline-scroll .lane-row"),
      cellBottom: Math.round(
        document.querySelector(".track-headers-chrome")!.getBoundingClientRect()
          .bottom,
      ),
      pinnedBottom: Math.round(
        document.querySelector(".marker-lane")!.getBoundingClientRect().bottom,
      ),
      markerHeight: Math.round(
        document.querySelector(".marker-lane")!.getBoundingClientRect().height,
      ),
    };
  });
}

const TOUCH_SIZES = [
  { width: 320, height: 640 },
  { width: 344, height: 882 },
  { width: 360, height: 800 },
  { width: 390, height: 844 },
] as const;

for (const { width, height } of TOUCH_SIZES) {
  test.describe(`Snap magnet on touch ${width}x${height}`, () => {
    test.use({
      viewport: { width, height },
      hasTouch: true,
      isMobile: true,
      reducedMotion: "reduce",
    });

    test("is one 44 px target in the corner cell and takes the tap", async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await openPhoneTimeline(page);
      await expect(magnet(page)).toHaveCount(1);
      const snap = magnet(page);
      await expect(snap).toBeVisible();
      const b = await box(snap);
      expect(b.width).toBeGreaterThanOrEqual(TOUCH_MIN);
      expect(b.height).toBeGreaterThanOrEqual(TOUCH_MIN);
      await expect(
        page.locator(".track-headers-chrome").getByRole("button", {
          name: NAME,
        }),
      ).toHaveCount(1);
      expect(await takesTheTapAtItsCentre(page, snap)).toBe(NAME);
      const was = await snap.getAttribute("aria-pressed");
      await snap.tap();
      await expect(snap).not.toHaveAttribute("aria-pressed", was ?? "");
    });

    for (const rootPx of [16, 24, 32]) {
      test(`is exactly 44 px, inside the corner cell and clear of track 1 at ${rootPx / 0.16}% text`, async ({
        page,
      }) => {
        await openProject(page, e2eProjectPath);
        await openPhoneTimeline(page);
        await expectClearOfTrackOne(page, rootPx, TOUCH_MIN);
      });
    }

    test("the Edit corner buttons share one row clear of lane 1", async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await openPhoneTimeline(page);
      const corner = page.locator(".edit-corner");
      await expect(corner).toBeVisible();
      const tops = await corner
        .locator(".edit-corner-btn")
        .evaluateAll((all) =>
          all.map((el) => Math.round(el.getBoundingClientRect().top)),
        );
      expect(tops.length).toBeGreaterThan(0);
      expect(new Set(tops).size).toBe(1);
      const lane = page.locator(".lane-row").first();
      if ((await lane.count()) > 0) {
        const c = await box(corner);
        const l = await box(lane);
        const overlap =
          Math.min(c.x + c.width, l.x + l.width) > Math.max(c.x, l.x) &&
          Math.min(c.y + c.height, l.y + l.height) > Math.max(c.y, l.y);
        expect(overlap).toBe(false);
      }
    });
  });
}

for (const size of [
  { width: 640, height: 320 },
  { width: 914, height: 331 },
] as const) {
  test.describe(`Snap magnet folded ${size.width}x${size.height}`, () => {
    test.use({
      viewport: size,
      hasTouch: true,
      isMobile: true,
      reducedMotion: "reduce",
    });

    for (const rootPx of [16, 24, 32]) {
      test(`is exactly 44 px, inside the corner cell and clear of track 1 at ${rootPx / 0.16}% text`, async ({
        page,
      }) => {
        await openProject(page, e2eProjectPath);
        await openPhoneTimeline(page);
        await expectClearOfTrackOne(page, rootPx, TOUCH_MIN);
      });
    }

    test("shows the Player glyph and Clear solo as the visible signal with a track soloed at 200% text, and keeps the magnet 44 px", async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await setRootFontSize(page, 32);
      await openPhoneTimeline(page);
      await soloFirstTrackFromKeyboard(page);
      await expectSoloVisibleAndClear(page);
      const b = await box(magnet(page));
      expect(Math.round(b.width)).toBe(TOUCH_MIN);
      expect(Math.round(b.height)).toBe(TOUCH_MIN);
      expect(inside(b, await box(page.locator(".track-headers-chrome")))).toBe(
        true,
      );
    });

    test("stays 44 px and pinned while the lanes scroll, headers stay level with their lanes, and the Tools sheet has no Snap", async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await openPhoneTimeline(page);
      const snap = magnet(page);
      await expect(snap).toBeVisible();
      const before = await box(snap);
      expect(before.width).toBeGreaterThanOrEqual(TOUCH_MIN);
      expect(before.height).toBeGreaterThanOrEqual(TOUCH_MIN);
      const idle = await headerAndLaneTops(page);
      expect(idle.markerHeight).toBe(24);
      expect(idle.cellBottom).toBe(idle.pinnedBottom);
      expect(idle.headers).toEqual(idle.lanes);
      const scrolled = await scrollLanes(page);
      expect(scrolled).toBeGreaterThan(0);
      expect(await box(snap)).toEqual(before);
      const after = await headerAndLaneTops(page);
      expect(after.headers.length).toBeGreaterThan(0);
      expect(after.headers).toEqual(after.lanes);
      expect(after.headers[0]).toBeLessThan(idle.headers[0]!);
      expect(after.cellBottom).toBe(after.pinnedBottom);
      expect(after.cellBottom).toBe(idle.cellBottom);
      if (await openToolsIfFolded(page)) {
        await expect(
          page.getByRole("dialog", { name: "Tools" }).getByRole("button", {
            name: NAME,
          }),
        ).toHaveCount(0);
      }
    });
  });
}

test.describe("Snap magnet on desktop", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("is 32 px, keeps clear of the Clear solo chip and centres when the timeline is narrow", async ({
    page,
  }) => {
    await openProject(page, e2eProjectPath);
    const snap = magnet(page);
    await expect(snap).toBeVisible();
    const b = await box(snap);
    expect(Math.round(b.width)).toBe(32);
    expect(Math.round(b.height)).toBe(32);

    await page.locator(".track-headers .sys-track").first().hover();
    await page
      .locator(".track-headers")
      .getByRole("button", { name: /^Solo / })
      .first()
      .click();
    const chip = page.getByRole("button", { name: "Solo on · Clear solo" });
    await expect(chip).toBeVisible();
    const c = await box(chip);
    const s = await box(snap);
    const apart =
      c.x + c.width <= s.x ||
      s.x + s.width <= c.x ||
      c.y + c.height <= s.y ||
      s.y + s.height <= c.y;
    expect(apart).toBe(true);

    await page
      .locator(".timeline-area")
      .first()
      .evaluate((el) => {
        el.style.inlineSize = "28rem";
        el.style.flex = "none";
      });
    await expect(chip).toBeHidden();
    const narrow = await box(snap);
    const cell = await box(page.locator(".track-headers-chrome"));
    expect(
      Math.abs(narrow.x + narrow.width / 2 - (cell.x + cell.width / 2)),
    ).toBeLessThanOrEqual(1);
  });

  for (const [rootPx, side] of [
    [16, 32],
    [24, 44],
    [32, 44],
  ] as const) {
    test(`is ${side} px, inside the corner cell and clear of track 1 at ${rootPx / 0.16}% text`, async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await expectClearOfTrackOne(page, rootPx, side);
    });

    test(`stays ${side} px, centred and clear of track 1 in a narrow timeline at ${rootPx / 0.16}% text`, async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await page
        .locator(".timeline-area")
        .first()
        .evaluate((el) => {
          el.style.inlineSize = "28rem";
          el.style.flex = "none";
        });
      await expectClearOfTrackOne(page, rootPx, side);
      if (rootPx >= 24) return;
      const b = await box(magnet(page));
      const cell = await box(page.locator(".track-headers-chrome"));
      expect(
        Math.abs(b.x + b.width / 2 - (cell.x + cell.width / 2)),
      ).toBeLessThanOrEqual(1);
    });
  }

  test("is the first tab stop of the Tracks group, Space toggles it, the palette follows it and its pressed cue shows", async ({
    page,
  }) => {
    await openProject(page, e2eProjectPath);
    const snap = magnet(page);
    await expect(snap).toBeVisible();
    await page
      .getByRole("group", { name: "Tracks" })
      .evaluate((el) => (el as HTMLElement).focus());
    await page.keyboard.press("Tab");
    await expect(snap).toBeFocused();

    const cue = () =>
      snap.evaluate((el) => {
        const style = getComputedStyle(el);
        const cell = getComputedStyle(el.closest(".track-headers-chrome")!);
        return {
          pressed: el.getAttribute("aria-pressed"),
          background: style.backgroundColor,
          border: style.borderColor,
          color: style.color,
          cell: cell.backgroundColor,
        };
      });
    const on = await cue();
    expect(on.pressed).toBe("true");
    await page.keyboard.press("Space");
    await expect(snap).toHaveAttribute("aria-pressed", "false");
    await expect
      .poll(async () => {
        const off = await cue();
        return (
          off.background !== on.background ||
          off.border !== on.border ||
          off.color !== on.color
        );
      })
      .toBe(true);
    expect(await contrast(page, on.border, on.cell)).toBeGreaterThanOrEqual(3);
    expect(
      await contrast(page, on.color, on.background),
    ).toBeGreaterThanOrEqual(3);

    await runPaletteCommand(page, NAME);
    await expect(snap).toHaveAttribute("aria-pressed", "true");
  });

  test("keeps focus on the magnet when the frame is resized", async ({
    page,
  }) => {
    await openProject(page, e2eProjectPath);
    const snap = magnet(page);
    await expect(snap).toBeVisible();
    await snap.focus();
    await expect(snap).toBeFocused();
    for (const size of [
      { width: 1280, height: 560 },
      { width: 1440, height: 900 },
      { width: 1280, height: 800 },
    ]) {
      await page.setViewportSize(size);
      await expect(magnet(page)).toHaveCount(1);
      await expect(magnet(page)).toBeFocused();
    }
    await page
      .locator(".timeline-area")
      .first()
      .evaluate((el) => {
        el.style.inlineSize = "28rem";
        el.style.flex = "none";
      });
    await expect(
      page.getByRole("button", { name: "Solo on · Clear solo" }),
    ).toHaveCount(0);
    await expect(magnet(page)).toBeFocused();
  });
});

test("a guest's Snap magnet is enabled and toggles", async ({ browser }) => {
  await withSharedProject(
    browser,
    [{ viewport: { width: 1280, height: 800 } }],
    ["editor"],
    async ([, guest], links) => {
      await openGuestShare(guest!, links.editor!);
      const hint = guest!.getByRole("button", { name: "Dismiss hint" });
      if (await hint.isVisible()) await hint.click();
      const snap = magnet(guest!);
      await expect(snap).toBeVisible();
      await expect(snap).toBeEnabled();
      const was = await snap.getAttribute("aria-pressed");
      await snap.click();
      await expect(snap).not.toHaveAttribute("aria-pressed", was ?? "");
    },
  );
});
