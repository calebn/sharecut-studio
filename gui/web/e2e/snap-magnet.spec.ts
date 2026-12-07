import { expect, type Locator, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { withSharedProject } from "./guestLink";
import { openPhoneTimeline } from "./phoneTimeline";
import { openGuestShare } from "./shareNavigation";
import { openProject, openToolsIfFolded, runPaletteCommand } from "./stageNav";

/*
 * Snap is one magnet in the corner cell above the track headers, the same place at every width and
 * frame, for the host and for a guest. Part of #4947.
 */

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

    test("stays 44 px and pinned while the lanes scroll, and the Tools sheet has no Snap", async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await openPhoneTimeline(page);
      const snap = magnet(page);
      await expect(snap).toBeVisible();
      const before = await box(snap);
      expect(before.width).toBeGreaterThanOrEqual(TOUCH_MIN);
      expect(before.height).toBeGreaterThanOrEqual(TOUCH_MIN);
      await page.locator(".timeline-scroll").evaluate((el) => {
        el.scrollTop = 200;
      });
      await page.evaluate(
        () => new Promise((done) => requestAnimationFrame(() => done(null))),
      );
      expect(await box(snap)).toEqual(before);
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
