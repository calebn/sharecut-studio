import { expect, type Locator, type Page } from "@playwright/test";
import { test } from "./isolatedProject";
import { openPhoneTimeline } from "./phoneTimeline";
import { settledBox } from "./settledBox";
import { inspectSelection, openProject } from "./stageNav";
import { withAppearance } from "./theme";

const VIEWPORTS = [
  { name: "phone-portrait", width: 390, height: 844 },
  { name: "phone-landscape", width: 844, height: 390 },
  { name: "desktop", width: 1280, height: 800 },
];

type Box = { x: number; y: number; width: number; height: number };

async function box(locator: Locator): Promise<Box> {
  const b = await locator.boundingBox();
  if (!b) throw new Error("no box");
  return b;
}
function expectSameBox(a: Box, b: Box, tolerance = 0.01) {
  for (const key of ["x", "y", "width", "height"] as const)
    expect(Math.abs(a[key] - b[key])).toBeLessThanOrEqual(tolerance);
}
async function blendWidth(blend: Locator): Promise<number> {
  return blend.evaluate((el) =>
    Number.parseFloat((el as SVGElement).style.width),
  );
}
async function visibleSpan(tiles: Locator, waves: Locator) {
  const clip = await box(waves);
  const boxes = [await box(tiles.nth(0)), await box(tiles.nth(1))];
  return {
    left: Math.max(clip.x, Math.min(...boxes.map((b) => b.x))),
    right: Math.min(
      clip.x + clip.width,
      Math.max(...boxes.map((b) => b.x + b.width)),
    ),
  };
}
async function centreOn(page: Page, target: Locator, at = 0.3) {
  const b = await box(target);
  const scroller = page.locator(".timeline-scroll");
  const wanted = await scroller.evaluate(
    (el, x) => {
      const r = el.getBoundingClientRect();
      const next = Math.min(
        el.scrollWidth - el.clientWidth,
        Math.max(0, el.scrollLeft + x.centre - (r.left + r.width * x.at)),
      );
      el.scrollLeft = next;
      return next;
    },
    { centre: b.x + b.width / 2, at },
  );
  await expect
    .poll(() => scroller.evaluate((el) => el.scrollLeft))
    .toBeCloseTo(wanted, 0);
}

test.use({ deviceScaleFactor: 2 });

for (const { cell: vp, theme } of withAppearance(VIEWPORTS)) {
  test(`crossfade overlap draws two waveforms across the exact overlap at ${vp.name} in the ${theme} theme`, async ({
    page,
    isolatedProject,
  }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.addInitScript(
      (t) => localStorage.setItem("daw_theme", t),
      theme,
    );
    await page.setViewportSize({ width: 1280, height: 844 });
    await openProject(page, isolatedProject);
    await expect(page.getByRole("heading", { level: 1 })).toContainText(
      /aligned dialogue/i,
    );
    await page.keyboard.press("Shift+ArrowRight");
    await page.keyboard.press("Shift+ArrowRight");
    await page.keyboard.press("ControlOrMeta+K");
    const lane = page.locator(".lane-row").nth(1);
    await expect(lane.locator(".clip-block")).toHaveCount(2);
    await page.setViewportSize({ width: vp.width, height: vp.height });
    if (vp.width < 600) await openPhoneTimeline(page);
    const badge = lane.locator(".seam-mark .sys-seam-hit");
    await badge.click();
    await page
      .getByRole("toolbar", { name: /^(Selection|Edit) actions$/ })
      .getByRole("group", { name: "Join type" })
      .getByRole("button", { name: "Crossfade" })
      .click();
    await expect(badge).toHaveAccessibleName(/Crossfade join/);
    await page.keyboard.press("Escape");

    const blend = lane.locator(".join-blend");
    const seam = lane.locator(".join-blend-seam");
    const waves = lane.locator(".join-blend-waves");
    const tiles = waves.locator("canvas.clip-waveform-tile");
    await expect(blend).toBeAttached();
    const position = page.getByRole("slider", {
      name: "Timeline position",
    });
    await position.focus();
    await page.keyboard.press("Home");
    await centreOn(page, blend);

    const fitWidth = await blendWidth(blend);
    const fitBox = await box(blend);
    if (fitWidth < 1) {
      await expect(seam).toHaveCount(1);
      await expect(tiles).toHaveCount(0);
      const exact = Number(await seam.getAttribute("data-exact-px"));
      expect(Math.abs(exact - fitWidth)).toBeLessThan(1e-6);
      const hair = await box(seam);
      const dpr = await page.evaluate(() => window.devicePixelRatio);
      expect(Math.abs(hair.width - 1 / dpr)).toBeLessThanOrEqual(0.01);
      expect(
        Math.abs(hair.x + hair.width / 2 - (fitBox.x + fitBox.width / 2)),
      ).toBeLessThanOrEqual(0.5);
      expect(
        await seam.evaluate((el) => getComputedStyle(el).pointerEvents),
      ).toBe("none");
      expect(await seam.locator("> span").count()).toBe(2);
      expectSameBox(await box(blend), fitBox);
    }

    await position.focus();
    let mid = false;
    for (let i = 0; i < 60 && (await blendWidth(blend)) < 6; i++) {
      await page.keyboard.press("+");
      const w = await blendWidth(blend);
      if (!mid && w >= 2.5 && w < 6) {
        mid = true;
        await centreOn(page, blend);
        await position.focus();
      }
    }
    expect(mid).toBe(true);
    expect(await blendWidth(blend)).toBeGreaterThanOrEqual(6);
    await centreOn(page, blend);
    await expect(seam).toHaveCount(0);

    const badgeBefore = await box(badge);
    await expect(tiles).toHaveCount(2);
    const blendBox = await box(blend);
    expectSameBox(await box(waves), blendBox, 0.5);
    const shown = await visibleSpan(tiles, waves);
    expect(Math.abs(shown.left - blendBox.x)).toBeLessThanOrEqual(0.5);
    expect(
      Math.abs(shown.right - (blendBox.x + blendBox.width)),
    ).toBeLessThanOrEqual(0.5);
    expectSameBox(await box(badge), badgeBefore);
    expect(
      await waves.evaluate((el) => getComputedStyle(el).pointerEvents),
    ).toBe("none");
    const centre = {
      x: badgeBefore.x + badgeBefore.width / 2,
      y: badgeBefore.y + badgeBefore.height / 2,
    };
    expect(
      await page.evaluate(
        ({ x, y }) =>
          document.elementFromPoint(x, y)?.closest(".seam-mark") != null,
        centre,
      ),
    ).toBe(true);

    // The Inspector card may make the timeline scroll to keep the selection
    // clear of it, so the badge is held to its place in the lane.
    const placeInLane = async () => {
      const [mark, row] = [await box(badge), await box(lane)];
      return { ...mark, y: mark.y - row.y };
    };
    const placeBefore = await placeInLane();
    await badge.click();
    await inspectSelection(page);
    const length = page.getByRole("spinbutton", { name: "Length" });
    await expect(length).toBeVisible();
    // The card opens low, then moves clear of the selection; read it at rest.
    await settledBox(page.locator(".sys-inspector").first());
    const lengthBefore = await settledBox(length);
    const widthBefore = await blendWidth(blend);
    expectSameBox(await placeInLane(), placeBefore, 0.5);
    const badgeWith = await box(badge);
    const hide = await page.addStyleTag({
      content: ".join-blend-waves{display:none !important}",
    });
    await expect(waves).toHaveCSS("display", "none");
    expectSameBox(await box(length), lengthBefore);
    expectSameBox(await box(badge), badgeWith);
    await hide.evaluate((el) => (el as Element).remove());
    await expect(waves).not.toHaveCSS("display", "none");
    expectSameBox(await box(length), lengthBefore);
    expectSameBox(await box(badge), badgeWith);
    const grab = {
      x: lengthBefore.x + lengthBefore.width / 2,
      y: lengthBefore.y + lengthBefore.height / 2,
    };
    await page.mouse.move(grab.x, grab.y);
    await page.mouse.down();
    await page.mouse.move(grab.x + 30, grab.y, { steps: 4 });
    await expect.poll(() => blendWidth(blend)).toBeGreaterThan(widthBefore);
    const grown = await box(blend);
    expect(grown.width).toBeGreaterThan(blendBox.width);
    await expect(tiles).toHaveCount(2);
    const draft = await visibleSpan(tiles, waves);
    expect(Math.abs(draft.left - grown.x)).toBeLessThanOrEqual(0.5);
    expect(Math.abs(draft.right - (grown.x + grown.width))).toBeLessThanOrEqual(
      0.5,
    );
    await page.keyboard.press("Escape");
    await page.mouse.up();
    await position.focus();
    for (let i = 0; i < 20 && (await blendWidth(blend)) < 40; i++)
      await page.keyboard.press("+");
    await centreOn(page, blend);
    // Render tiles are source-anchored 512 px cells, so a cell edge can fall inside a
    // 40 px blend and give each of the two waveforms two tiles. The count is a pair
    // per waveform, never a lone or odd tile.
    await expect
      .poll(async () => {
        const count = await tiles.count();
        return count >= 2 && count % 2 === 0;
      })
      .toBe(true);
  });
}
