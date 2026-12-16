import { expect, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { newFinger } from "./finger";
import { openPhoneTimeline } from "./phoneTimeline";
import { openProject, openToolsIfFolded } from "./stageNav";
import { type Point, shot } from "./touchTimeline";

/*
 * On a phone the Edit corner floats over the bottom lane. Its blank panel (the padding, the gaps between
 * buttons and the empty end of a wrapped row) lets a tap through to the clip below, while the five
 * buttons keep their 44 px targets. Desktop, tablet and the Tools sheet keep a panel that takes the
 * tap. Part of #4947.
 */

type Kind = "padding" | "gap" | "end";
type Probe = { kind: Kind; at: Point; clip: string };

/**
 * Blank points of the corner panel that sit over a clip, found from the page: the corner's box minus every
 * button and coach bubble, kept where a clip block lies under it. Nothing is hardcoded to a size.
 */
async function blankProbes(page: Page): Promise<Probe[]> {
  return page.evaluate(() => {
    const corner = document.querySelector<HTMLElement>(".edit-corner");
    if (!corner) return [];
    const box = corner.getBoundingClientRect();
    const rects = (selector: string, root: ParentNode = document) =>
      [...root.querySelectorAll(selector)].map((el) =>
        el.getBoundingClientRect(),
      );
    const taken = rects(".edit-corner-btn, .sys-coach-tip", corner);
    const clips = [...document.querySelectorAll<HTMLElement>(".clip-block")];
    const inside = (r: DOMRect, x: number, y: number) =>
      x >= r.left && x <= r.right && y >= r.top && y <= r.bottom;
    const band = Math.min(...taken.map((r) => r.left - box.left), 4);
    const found: Record<string, { x: number; y: number; clip: string }[]> = {};
    for (let y = Math.ceil(box.top); y < box.bottom; y += 2) {
      for (let x = Math.ceil(box.left); x < box.right; x += 2) {
        if (taken.some((r) => inside(r, x, y))) continue;
        const under = clips
          .filter((el) => inside(el.getBoundingClientRect(), x, y))
          .sort(
            (a, b) =>
              b.getBoundingClientRect().top - a.getBoundingClientRect().top,
          )[0];
        if (!under) continue;
        const edge = Math.min(
          x - box.left,
          box.right - x,
          y - box.top,
          box.bottom - y,
        );
        const between =
          taken.some((r) => r.right <= x && x - r.right < 8) &&
          taken.some((r) => r.left >= x && r.left - x < 8);
        const kind = edge <= band ? "padding" : between ? "gap" : "end";
        (found[kind] ??= []).push({
          x,
          y,
          clip: under.dataset.clipId ?? "",
        });
      }
    }
    return (Object.keys(found) as Kind[]).map((kind) => {
      const list = found[kind]!;
      const mid = list[Math.floor(list.length / 2)]!;
      return { kind, at: { x: mid.x, y: mid.y }, clip: mid.clip };
    });
  });
}

const cornerBtn = (page: Page, name: string) =>
  page.locator(".edit-corner").getByRole("button", { name, exact: true });

const SIZES = [
  { width: 320, height: 640 },
  { width: 375, height: 667 },
  { width: 390, height: 844 },
] as const;

for (const { width, height } of SIZES) {
  test.describe(`phone corner ${width}x${height} r16`, () => {
    test.use({
      viewport: { width, height },
      hasTouch: true,
      isMobile: true,
      reducedMotion: "reduce",
    });

    async function open(page: Page) {
      await openProject(page, e2eProjectPath);
      await openPhoneTimeline(page);
      await expect(page.locator(".edit-corner")).toBeVisible();
      await expect
        .poll(async () => {
          await page.evaluate(() => {
            document.body.dispatchEvent(
              new PointerEvent("pointermove", {
                pointerType: "touch",
                bubbles: true,
              }),
            );
          });
          return page.locator(".edit-corner .edit-corner-btn").count();
        })
        .toBe(5);
    }

    const kinds: Kind[] = ["padding", "gap"];
    for (const kind of kinds) {
      test(`blank corner panel passes the ${kind} tap to the clip`, async ({
        page,
        context,
        browserName,
      }, info) => {
        await open(page);
        await shot(info, page, `corner-${width}x${height}`);
        const probe = (await blankProbes(page)).find((p) => p.kind === kind);
        if (!probe) throw new Error(`no ${kind} point over a clip`);
        await expect
          .poll(() =>
            page.evaluate(({ x, y }) => {
              const hit = document.elementFromPoint(x, y);
              return {
                corner: hit?.closest(".edit-corner") != null,
                clip:
                  hit?.closest<HTMLElement>("[data-clip-id]")?.dataset.clipId ??
                  null,
              };
            }, probe.at),
          )
          .toEqual({ corner: false, clip: probe.clip });
        await expect(page.locator(".clip-block.selected")).toHaveCount(0);
        const finger = await newFinger(context, page, browserName);
        await finger.down(probe.at);
        await finger.up();
        await expect(page.locator(".clip-block.selected")).toHaveAttribute(
          "data-clip-id",
          probe.clip,
        );
      });
    }

    test("corner buttons still take taps at 44 px", async ({ page }) => {
      await open(page);
      const buttons = page.locator(".edit-corner .edit-corner-btn");
      expect(await buttons.count()).toBe(5);
      for (const box of await buttons.evaluateAll((all) =>
        all.map((el) => {
          const r = el.getBoundingClientRect();
          return { w: r.width, h: r.height };
        }),
      )) {
        expect(box.w).toBeGreaterThanOrEqual(44);
        expect(box.h).toBeGreaterThanOrEqual(44);
      }
      const span = () =>
        page.locator(".timeline-hit-root").evaluate((el) => el.clientWidth);
      const before = await span();
      await cornerBtn(page, "Zoom in").tap();
      await expect.poll(span).toBeGreaterThan(before);
      const eye = cornerBtn(page, "View options");
      await eye.tap();
      await expect(eye).toHaveAttribute("aria-expanded", "true");
      await eye.tap();
      await expect(eye).toHaveAttribute("aria-expanded", "false");
    });
  });
}

test.describe("touch tablet corner 820x1180", () => {
  test.use({
    viewport: { width: 820, height: 1180 },
    hasTouch: true,
    isMobile: true,
    reducedMotion: "reduce",
  });

  test("the blank panel passes a tap to the clip and the buttons keep theirs", async ({
    page,
  }) => {
    await openProject(page, e2eProjectPath);
    const corner = page.locator(".edit-corner");
    await expect(corner.first()).toBeVisible();
    await expect(corner.first()).toHaveCSS("pointer-events", "none");
    await expect(corner.first().locator(".edit-corner-btn").first()).toHaveCSS(
      "pointer-events",
      "auto",
    );
    const probe = (await blankProbes(page))[0];
    if (!probe) throw new Error("no blank point over a clip");
    await expect
      .poll(() =>
        page.evaluate(({ x, y }) => {
          const hit = document.elementFromPoint(x, y);
          return {
            corner: hit?.closest(".edit-corner") != null,
            clip:
              hit?.closest<HTMLElement>("[data-clip-id]")?.dataset.clipId ??
              null,
          };
        }, probe.at),
      )
      .toEqual({ corner: false, clip: probe.clip });
  });
});

test.describe("desktop corner", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("the panel still captures a pointer at its padding", async ({
    page,
  }) => {
    await openProject(page, e2eProjectPath);
    const corner = page.locator(".edit-corner");
    await expect(corner.first()).toBeVisible();
    await expect(corner.first()).toHaveCSS("pointer-events", "auto");
    const at = await corner.first().evaluate((el) => {
      const r = el.getBoundingClientRect();
      return { x: r.left + 2, y: r.top + r.height / 2 };
    });
    await expect
      .poll(() =>
        page.evaluate(
          ({ x, y }) =>
            document.elementFromPoint(x, y)?.closest(".edit-corner") != null,
          at,
        ),
      )
      .toBe(true);
  });
});

test.describe("folded Tools sheet corner", () => {
  test.use({
    viewport: { width: 667, height: 375 },
    hasTouch: true,
    isMobile: true,
  });

  test("the sheet's corner row still captures", async ({ page }) => {
    await openProject(page, e2eProjectPath);
    await openPhoneTimeline(page);
    await expect(async () => {
      expect(await openToolsIfFolded(page)).toBe(true);
    }).toPass();
    const corner = page
      .getByRole("dialog", { name: "Tools" })
      .locator(".edit-corner");
    await expect(corner).toHaveCSS("pointer-events", "auto");
  });
});
