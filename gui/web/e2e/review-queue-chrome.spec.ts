import fs from "node:fs";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectSurfaceAxeClean } from "./axe";
import { fontsReady } from "./fontsReady";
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

function chromeProject(prefix: string) {
  const copy = createRelocatedE2eProject(prefix);
  const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8"));
  data.editorial.edit_decisions = Array.from({ length: 8 }, (_, i) => ({
    ...DECISION,
    track_id: i >= 4 && i <= 7 ? "guest" : DECISION.track_id,
    id: `chrome-${i}`,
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

function denseChromeProject(prefix: string) {
  const copy = createRelocatedE2eProject(prefix);
  const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8"));
  data.editorial.edit_decisions = Array.from({ length: 123 }, (_, i) => ({
    ...DECISION,
    track_id: i % 2 === 1 ? "guest" : DECISION.track_id,
    id: `dense-${i}`,
    start: 1 + i * 0.25,
    end: 1.1 + i * 0.25,
    reason: "filler:um",
  }));
  data.editorial.edit_log = [];
  data.review.comments = Array.from({ length: 105 }, (_, i) => ({
    id: `dense-c-${i}`,
    body: `Note ${i}`,
    author: "Host",
    created_at: "2026-01-01T00:00:00Z",
    timeline_start: 1 + i * 0.25,
    resolved: false,
  }));
  const track = data.transcripts.per_track.find(
    (t: { track_id: string }) => t.track_id === "reference",
  );
  track.words = Array.from({ length: 105 }, (_, i) => ({
    text: "um",
    start: 0.1 + i * 0.1,
    end: 0.15 + i * 0.1,
    confidence: 0.4,
  }));
  fs.writeFileSync(copy.projectPath, `${JSON.stringify(data, null, 2)}\n`);
  return copy;
}

const LAPTOP_REM = 5.5;
const TOUCH_REM = 6.75 + 0.01;
const TOUCH_MIN = 44;

async function openQueue(
  page: Page,
  projectPath: string,
  phone: boolean,
): Promise<Locator> {
  await openProject(page, projectPath, { stage: "review" });
  await expect(page.locator(".rv-stage")).toBeVisible();
  if (phone) {
    await page.locator(".rv-phone-top").getByRole("button").first().click();
    const sheet = page.getByRole("dialog", { name: "Review queue" });
    await expect(sheet).toBeVisible();
    const queue = sheet.locator(".rv-queue");
    await expect(queue.locator(".sys-queue-row").first()).toBeVisible();
    return queue;
  }
  const queue = page.locator(".rv-queue");
  await expect(queue.locator(".sys-queue-row").first()).toBeVisible();
  await fontsReady(page);
  return queue;
}

async function measureHeader(queue: Locator) {
  return queue.evaluate((section) => {
    const root = Number.parseFloat(
      getComputedStyle(document.documentElement).fontSize,
    );
    const top = section.getBoundingClientRect().top;
    const head = section.querySelector(".rv-head") as HTMLElement;
    const headBox = head.getBoundingClientRect();
    const tabs = Array.from(
      head.querySelectorAll<HTMLElement>(".rv-kind-filter button"),
    );
    const controls = Array.from(
      head.querySelectorAll<HTMLElement>("button"),
    ).map((b) => {
      const r = b.getBoundingClientRect();
      return {
        name: b.getAttribute("aria-label") ?? b.textContent,
        h: r.height,
        w: r.width,
      };
    });
    const row = section.querySelector(".sys-queue-row") as HTMLElement;
    const rowBox = row.getBoundingClientRect();
    return {
      root,
      chromeRem: (headBox.bottom - top) / root,
      tabTops: new Set(
        tabs.map((t) => Math.round(t.getBoundingClientRect().top)),
      ).size,
      tabCount: tabs.length,
      controls,
      rowTop: rowBox.top,
      rowBottom: rowBox.bottom,
      rowTopFromQueue: rowBox.top - top,
      viewportHeight: window.innerHeight,
      headOverflow: head.scrollWidth - head.clientWidth,
      pageOverflow:
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth,
    };
  });
}

async function rowsFullyVisible(queue: Locator): Promise<number> {
  return queue.evaluate((section) => {
    let area: Element | null = section;
    while (area) {
      const overflow = getComputedStyle(area).overflowY;
      if (
        (overflow === "auto" || overflow === "scroll") &&
        area.scrollHeight > area.clientHeight
      )
        break;
      area = area.parentElement;
    }
    const box = (area ?? document.documentElement).getBoundingClientRect();
    const bottom = area ? box.bottom : window.innerHeight;
    return Array.from(section.querySelectorAll(".sys-queue-row")).filter(
      (row) => {
        const r = row.getBoundingClientRect();
        return r.top >= box.top - 0.5 && r.bottom <= bottom + 0.5;
      },
    ).length;
  });
}

test.describe("laptop 1280x800", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("the queue header fits the spec budget and the first row is on screen", async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        const queue = await openQueue(page, projectPath, false);
        const m = await measureHeader(queue);
        expect(m.chromeRem).toBeLessThanOrEqual(LAPTOP_REM);
        expect(m.tabCount).toBeGreaterThanOrEqual(2);
        expect(m.tabTops).toBe(1);
        expect(m.rowTop).toBeGreaterThanOrEqual(0);
        expect(m.rowBottom).toBeLessThanOrEqual(m.viewportHeight);
        expect(m.pageOverflow).toBeLessThanOrEqual(0);
        expect(await rowsFullyVisible(queue)).toBeGreaterThanOrEqual(3);
        await expect(
          queue.getByRole("button", { name: "Find more" }),
        ).toContainText("Find more");
      },
      undefined,
      chromeProject,
    );
  });

  test("at 200% text the header still fits its column", async ({ page }) => {
    await withShareableProject(
      async (projectPath) => {
        const queue = await openQueue(page, projectPath, false);
        await setRootFontSize(page, 32);
        const m = await measureHeader(queue);
        expect(m.headOverflow).toBeLessThanOrEqual(0);
        expect(m.pageOverflow).toBeLessThanOrEqual(0);
        expect(m.chromeRem).toBeLessThanOrEqual(LAPTOP_REM * 2);
        await expect(
          queue.getByRole("button", { name: "Find more" }),
        ).toBeVisible();
        await expect(
          queue.getByRole("button", { name: /^Sort/ }),
        ).toBeVisible();
      },
      undefined,
      chromeProject,
    );
  });
});

test.describe("tablet 820x1180 touch", () => {
  test.use({
    viewport: { width: 820, height: 1180 },
    hasTouch: true,
    isMobile: true,
  });

  test("the queue header fits the touch budget with 44 px controls", async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        const queue = await openQueue(page, projectPath, false);
        const m = await measureHeader(queue);
        expect(m.chromeRem).toBeLessThanOrEqual(TOUCH_REM);
        expect(m.tabTops).toBe(1);
        for (const c of m.controls) {
          expect(c.h, `${c.name} height`).toBeGreaterThanOrEqual(
            TOUCH_MIN - 0.5,
          );
          expect(c.w, `${c.name} width`).toBeGreaterThanOrEqual(
            TOUCH_MIN - 0.5,
          );
        }
        expect(m.rowBottom).toBeLessThanOrEqual(m.viewportHeight);
        expect(await rowsFullyVisible(queue)).toBeGreaterThanOrEqual(3);
      },
      undefined,
      chromeProject,
    );
  });
});

test.describe("phone 390x844 touch", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
  });

  test("the sheet header fits the touch budget and shows at least three rows", async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        const queue = await openQueue(page, projectPath, true);
        const m = await measureHeader(queue);
        expect(m.chromeRem).toBeLessThanOrEqual(TOUCH_REM);
        expect(m.tabTops).toBe(1);
        for (const c of m.controls) {
          expect(c.h, `${c.name} height`).toBeGreaterThanOrEqual(
            TOUCH_MIN - 0.5,
          );
          expect(c.w, `${c.name} width`).toBeGreaterThanOrEqual(
            TOUCH_MIN - 0.5,
          );
        }
        expect(m.rowTop).toBeGreaterThanOrEqual(0);
        expect(await rowsFullyVisible(queue)).toBeGreaterThanOrEqual(3);
        expect(m.pageOverflow).toBeLessThanOrEqual(0);
      },
      undefined,
      chromeProject,
    );
  });

  test("the menu works inside the sheet", async ({ page }) => {
    await withShareableProject(
      async (projectPath) => {
        const queue = await openQueue(page, projectPath, true);
        const trigger = queue.getByRole("button", {
          name: "Sort and speaker",
          exact: true,
        });
        await expect(trigger).not.toHaveAttribute("data-active", "true");
        await trigger.click();
        await page
          .getByRole("menuitemradio", { name: "guest, 4", exact: true })
          .click();
        const line = queue.getByText(/^Showing .+ only$/).first();
        await expect(line).toBeVisible();
        await expect(trigger).toHaveAttribute("data-active", "true");
        await expect(trigger).toBeFocused();
        await expectSurfaceAxeClean(page, ".rv-head");
        await queue.getByRole("button", { name: "Show everyone" }).click();
        await expect(line).toBeHidden();
        await expect(trigger).not.toHaveAttribute("data-active", "true");
        await expect(trigger).toBeFocused();
        await trigger.click();
        await page
          .getByRole("menuitemradio", { name: "By time", exact: true })
          .click();
        await expect(trigger).toHaveAttribute("data-active", "true");
        await trigger.click();
        await page
          .getByRole("menuitemradio", { name: "By kind", exact: true })
          .click();
        await expect(trigger).not.toHaveAttribute("data-active", "true");
        await trigger.click();
        await expect(page.getByRole("menu")).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(page.getByRole("menu")).toBeHidden();
        await expect(
          page.getByRole("dialog", { name: "Review queue" }),
        ).toBeVisible();
      },
      undefined,
      chromeProject,
    );
  });

  test("at 150% text the sheet header still fits", async ({ page }) => {
    await withShareableProject(
      async (projectPath) => {
        const queue = await openQueue(page, projectPath, true);
        await setRootFontSize(page, 24);
        const m = await measureHeader(queue);
        expect(m.headOverflow).toBeLessThanOrEqual(0);
        expect(m.pageOverflow).toBeLessThanOrEqual(0);
        await expect(
          queue.getByRole("button", { name: "Find more" }),
        ).toBeVisible();
        await expect(
          queue.getByRole("button", { name: "Sort and speaker", exact: true }),
        ).toBeVisible();
      },
      undefined,
      chromeProject,
    );
  });

  test("at 200% text the sheet header still fits", async ({ page }) => {
    await withShareableProject(
      async (projectPath) => {
        const queue = await openQueue(page, projectPath, true);
        await setRootFontSize(page, 32);
        const m = await measureHeader(queue);
        expect(m.headOverflow).toBeLessThanOrEqual(0);
        expect(m.pageOverflow).toBeLessThanOrEqual(0);
        await expect(
          queue.getByRole("button", { name: "Find more" }),
        ).toBeVisible();
      },
      undefined,
      chromeProject,
    );
  });
});

test.describe("phone 320x568 touch", () => {
  test.use({
    viewport: { width: 320, height: 568 },
    hasTouch: true,
    isMobile: true,
  });

  test("3-digit counts keep the menu trigger beside the filter strip with 44 px targets and no overflow", async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        const queue = await openQueue(page, projectPath, true);
        await expect(
          queue.getByRole("button", { name: /^Suggestions, 123$/ }),
        ).toBeVisible();
        const m = await measureHeader(queue);
        expect(m.headOverflow).toBeLessThanOrEqual(0);
        expect(m.pageOverflow).toBeLessThanOrEqual(0);
        for (const c of m.controls) {
          expect(c.h, `${c.name} height`).toBeGreaterThanOrEqual(
            TOUCH_MIN - 0.5,
          );
          expect(c.w, `${c.name} width`).toBeGreaterThanOrEqual(
            TOUCH_MIN - 0.5,
          );
        }
        const placement = await queue.evaluate((section) => {
          const strip = section
            .querySelector(".rv-kind-filter")!
            .getBoundingClientRect();
          const trigger = section
            .querySelector('.rv-filter button[aria-haspopup="menu"]')!
            .getBoundingClientRect();
          return {
            stripRight: strip.right,
            stripTop: strip.top,
            stripBottom: strip.bottom,
            triggerLeft: trigger.left,
            triggerTop: trigger.top,
            triggerBottom: trigger.bottom,
          };
        });
        expect(placement.triggerLeft).toBeGreaterThanOrEqual(
          placement.stripRight,
        );
        expect(placement.triggerTop).toBeGreaterThanOrEqual(
          placement.stripTop - 1,
        );
        expect(placement.triggerBottom).toBeLessThanOrEqual(
          placement.stripBottom + 1,
        );
        await expectSurfaceAxeClean(page, ".rv-head");
      },
      undefined,
      denseChromeProject,
    );
  });
});
