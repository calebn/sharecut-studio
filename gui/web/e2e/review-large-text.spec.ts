import fs from "node:fs";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { createRelocatedE2eProject } from "./liveProject";
import { setRootFontSize } from "./rootFontSize";
import { withShareableProject } from "./shareableProject";
import { openProject } from "./stageNav";

const DECISION = {
  proposal_origin: "programmatic",
  boundary_intent: "programmatic",
  track_id: "reference",
  type: "remove",
  applied: false,
  review_required: true,
};

const UNSURE_WORDS = [1, 15, 20];
const CUTS = 14;

function reviewProject(prefix: string) {
  const copy = createRelocatedE2eProject(prefix);
  const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8"));
  data.editorial.edit_decisions = Array.from({ length: CUTS }, (_, i) => ({
    ...DECISION,
    id: `long-${i}`,
    start: 1 + i * 1.5,
    end: 1.2 + i * 1.5,
    reason: "filler:um",
  }));
  data.editorial.edit_log = [];
  const track = data.transcripts.per_track.find(
    (t: { track_id: string }) => t.track_id === "reference",
  );
  for (const index of UNSURE_WORDS) track.words[index].confidence = 0.4;
  fs.writeFileSync(copy.projectPath, `${JSON.stringify(data, null, 2)}\n`);
  return copy;
}

const VERB = /^(Cut|Looks right)/;

const verb = (page: Page): Locator =>
  page
    .locator(".rv-stage .rv-card .sys-actions")
    .getByRole("button", { name: VERB })
    .first();

async function openReview(page: Page, projectPath: string, phone: boolean) {
  await openProject(page, projectPath, { stage: "review" });
  await expect(page.locator(".rv-stage")).toBeVisible();
  const sheet = page.getByRole("dialog", { name: "Review queue" });
  if (phone) {
    await page.locator(".rv-phone-top").getByRole("button").first().click();
    await expect(sheet).toBeVisible();
  }
  const rows = (phone ? sheet : page.locator(".rv-queue")).locator(
    ".sys-queue-main",
  );
  // Unsure words join the queue above the cuts once the transcript words load,
  // and a pick is kept, so a click before then holds a cut.
  await expect(rows).toHaveCount(CUTS + UNSURE_WORDS.length);
  await rows.first().click();
  if (phone) await expect(sheet).toBeHidden();
  await expect(verb(page)).toBeVisible();
}

async function geometry(page: Page) {
  return verb(page).evaluate((button) => {
    const rect = button.getBoundingClientRect();
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    const hit = document.elementFromPoint(cx, cy);
    let scroller: string | null = null;
    for (
      let el: HTMLElement | null = button.parentElement;
      el;
      el = el.parentElement
    ) {
      const overflowY = getComputedStyle(el).overflowY;
      if (
        !el.classList.contains("sys-actions") &&
        (overflowY === "auto" || overflowY === "scroll")
      ) {
        scroller = el.className;
        break;
      }
    }
    const tops = [".rv-main", ".rv-queue", ".rv-card", ".stage-host-panel"].map(
      (selector) => {
        const el = document.querySelector(selector);
        return [selector, el ? el.scrollTop : 0] as const;
      },
    );
    const decision = document.querySelector(".sys-decision");
    return {
      rect: {
        top: rect.top,
        bottom: rect.bottom,
        left: rect.left,
        right: rect.right,
      },
      viewport: { width: window.innerWidth, height: window.innerHeight },
      hitIsButton: hit !== null && button.contains(hit),
      scroller,
      tops,
      scrollY: window.scrollY,
      decisionOverflow: decision ? getComputedStyle(decision).overflowY : null,
      scrollWidth: document.documentElement.scrollWidth,
    };
  });
}

async function expectReachableWithoutScrolling(
  page: Page,
  nearestScroller: string,
) {
  const g = await geometry(page);
  expect(g.rect.top).toBeGreaterThanOrEqual(0);
  expect(g.rect.left).toBeGreaterThanOrEqual(0);
  expect(g.rect.bottom).toBeLessThanOrEqual(g.viewport.height);
  expect(g.rect.right).toBeLessThanOrEqual(g.viewport.width);
  expect(g.hitIsButton).toBe(true);
  expect(g.scrollY).toBe(0);
  for (const [selector, top] of g.tops) {
    expect(top, `${selector} scrollTop`).toBe(0);
  }
  expect(g.scroller).toContain(nearestScroller);
  expect(g.decisionOverflow).toBe("clip");
  expect(g.scrollWidth).toBeLessThanOrEqual(g.viewport.width);
}

async function verbInScrollport(page: Page) {
  return verb(page).evaluate((button) => {
    const card = button.closest(".rv-card");
    if (!card) return { inside: false, hit: false, scrollable: false };
    const b = button.getBoundingClientRect();
    const c = card.getBoundingClientRect();
    const hit = document.elementFromPoint(
      b.left + b.width / 2,
      b.top + b.height / 2,
    );
    return {
      inside: b.top >= c.top - 0.5 && b.bottom <= c.bottom + 0.5,
      hit: hit !== null && button.contains(hit),
      scrollable: card.scrollHeight > card.clientHeight,
    };
  });
}

async function expectVerbInScrollport(page: Page) {
  const card = page.locator(".rv-stage .rv-card");
  await card.evaluate((el) => {
    el.scrollTop = 0;
  });
  const top = await verbInScrollport(page);
  if (!top.inside) expect(top.scrollable).toBe(true);
  await verb(page).evaluate((button) => {
    const scroller = button.closest(".rv-card");
    if (!scroller) return;
    const b = button.getBoundingClientRect();
    const c = scroller.getBoundingClientRect();
    scroller.scrollTop += b.top - c.top - (c.height - b.height) / 2;
  });
  await expect
    .poll(async () => {
      const end = await verbInScrollport(page);
      return end.inside && end.hit;
    })
    .toBe(true);
}

test.describe("laptop 1280x800", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  for (const [percent, px] of [
    [150, 24],
    [200, 32],
  ] as const) {
    test(`at ${percent}% text the verb is reachable with no scrolling`, async ({
      page,
    }) => {
      await withShareableProject(
        async (projectPath) => {
          await openReview(page, projectPath, false);
          await setRootFontSize(page, px);
          await expectReachableWithoutScrolling(page, "rv-card");
        },
        undefined,
        reviewProject,
      );
    });
  }

  test("at 300% text the keys still drive the stage and a filler verb stays reachable", async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        await openReview(page, projectPath, false);
        await setRootFontSize(page, 48);
        const stage = page.locator(".rv-stage");
        await expect
          .poll(() =>
            page.evaluate(() =>
              document
                .querySelector(".rv-stage")
                ?.contains(document.activeElement),
            ),
          )
          .toBe(true);
        const selected = page.locator('.sys-queue-main[aria-current="true"]');
        const before = await selected.textContent();
        await expect(verb(page)).toHaveText(/^Looks right/);
        await expectVerbInScrollport(page);
        await page.keyboard.press("ArrowDown");
        await expect(stage).toBeVisible();
        await expect.poll(() => selected.textContent()).not.toBe(before);
        for (let press = 0; press < 14; press += 1) {
          if (/^Cut/.test((await verb(page).innerText()).trim())) break;
          await page.keyboard.press("ArrowDown");
          await expect(selected).toHaveCount(1);
        }
        await expect(verb(page)).toHaveText(/^Cut/);
        await expectVerbInScrollport(page);
        const queueDisplay = await page
          .locator(".rv-queue")
          .evaluate((el) => getComputedStyle(el).display);
        expect(queueDisplay).toBe("none");
      },
      undefined,
      reviewProject,
    );
  });

  test("at 200% text eight ArrowDown presses keep the selected row and the verb in view", async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        await openReview(page, projectPath, false);
        await setRootFontSize(page, 32);
        const rows = page.locator(".rv-queue .sys-queue-main");
        await expect(rows.nth(11)).toBeAttached();
        const selected = page.locator('.sys-queue-main[aria-current="true"]');
        await expect(selected).toHaveCount(1);
        for (let press = 1; press <= 8; press += 1) {
          await page.keyboard.press("ArrowDown");
          await expect(selected).toHaveCount(1);
          await expect(async () => {
            const row = await selected.boundingBox();
            const queue = await page.locator(".rv-queue").boundingBox();
            if (!row || !queue) throw new Error("no box");
            expect(row.y, `row after press ${press}`).toBeGreaterThanOrEqual(
              queue.y,
            );
            expect(
              row.y + row.height,
              `row after press ${press}`,
            ).toBeLessThanOrEqual(queue.y + queue.height);
            const g = await geometry(page);
            expect(
              g.rect.top,
              `verb after press ${press}`,
            ).toBeGreaterThanOrEqual(0);
            expect(
              g.rect.bottom,
              `verb after press ${press}`,
            ).toBeLessThanOrEqual(g.viewport.height);
            expect(g.hitIsButton).toBe(true);
          }).toPass({ timeout: 2000 });
        }
      },
      undefined,
      reviewProject,
    );
  });

  test("at 100% text the queue and the card sit in two columns", async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        await openReview(page, projectPath, false);
        await setRootFontSize(page, 16);
        const queue = await page.locator(".rv-queue").boundingBox();
        const card = await page.locator(".rv-card").boundingBox();
        if (!queue || !card) throw new Error("no box");
        expect(Math.abs(queue.y - card.y)).toBeLessThanOrEqual(1);
        expect(queue.x + queue.width).toBeLessThanOrEqual(card.x + 1);
      },
      undefined,
      reviewProject,
    );
  });
});

test.describe("phone 390x844", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
  });

  test("at 200% text the verb is reachable with no scrolling", async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        await openReview(page, projectPath, true);
        await setRootFontSize(page, 32);
        await expectReachableWithoutScrolling(page, "stage-host-panel");
      },
      undefined,
      reviewProject,
    );
  });

  for (const [percent, px] of [
    [100, 16],
    [200, 32],
  ] as const) {
    test(`at ${percent}% text the dock label fits inside its button`, async ({
      page,
    }) => {
      await withShareableProject(
        async (projectPath) => {
          await openReview(page, projectPath, true);
          await setRootFontSize(page, px);
          const labels = page.locator(
            ".sys-actions--dock .sys-actions-dock-label",
          );
          await expect(labels.first()).toBeVisible();
          const fits = await labels.evaluateAll((nodes) =>
            nodes.map((label) => {
              const button = label.closest("button");
              if (!button) return { text: label.textContent, ok: false };
              const l = label.getBoundingClientRect();
              const b = button.getBoundingClientRect();
              return {
                text: label.textContent,
                ok:
                  label.scrollWidth <= button.clientWidth &&
                  label.scrollHeight <= button.clientHeight + 1 &&
                  l.left >= b.left - 0.5 &&
                  l.right <= b.right + 0.5,
              };
            }),
          );
          expect(fits.length).toBeGreaterThan(0);
          expect(fits.map((f) => f.text)).toContain("Looks right");
          for (const entry of fits)
            expect(entry, entry.text ?? "").toMatchObject({ ok: true });
        },
        undefined,
        reviewProject,
      );
    });
  }
});
