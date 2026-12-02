import {
  expect,
  type Locator,
  type Page,
  type Route,
  test,
} from "@playwright/test";
import { dismissSetupCard } from "./home";
import { expectNoHorizontalScroll, mockBootstrap } from "./modelsMock";

type Box = { x: number; y: number; width: number; height: number };

const WIDTHS = [
  { width: 1280, height: 800, touch: false },
  { width: 820, height: 1180, touch: true },
  { width: 390, height: 844, touch: true },
] as const;

function recent(index: number) {
  return {
    path: `/tmp/sharecut-e2e-home-loading-shape/episode-${index}/episode.sharecut`,
    name: `Episode ${index}`,
    opened_at: "2026-10-27T10:00:00Z",
    edited_at: "2026-10-27T10:00:00Z",
    duration_sec: 3130,
    stage: "review",
    chip: { text: "Review 6", state: "needs-you" },
    peaks: [],
    folder_missing: false,
  };
}

const recents = (count: number) =>
  Array.from({ length: count }, (_, index) => recent(index + 1));

/** The recent list answers when the returned function is called, not before. */
async function holdRecents(
  page: Page,
  respond: (route: Route) => Promise<void>,
): Promise<() => void> {
  let release = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route(
    (url) => url.pathname === "/api/projects/recent",
    async (route) => {
      await gate;
      await respond(route);
    },
  );
  return release;
}

const answerWith = (projects: object[]) => (route: Route) =>
  route.fulfill({ json: { projects } });

const boxes = (locator: Locator, count: number) =>
  locator.evaluateAll(
    (nodes, limit) =>
      nodes.slice(0, limit).map((node) => {
        const { x, y, width, height } = node.getBoundingClientRect();
        return { x, y, width, height };
      }),
    count,
  );

function expectSameBoxes(actual: Box[], expected: Box[]) {
  expect(actual).toHaveLength(expected.length);
  expected.forEach((box, at) => {
    expect(Math.abs(actual[at].x - box.x)).toBeLessThanOrEqual(1);
    expect(Math.abs(actual[at].y - box.y)).toBeLessThanOrEqual(1);
    expect(Math.abs(actual[at].width - box.width)).toBeLessThanOrEqual(1);
    expect(Math.abs(actual[at].height - box.height)).toBeLessThanOrEqual(1);
  });
}

async function recordShift(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const shift = { sum: 0 };
    (window as unknown as { __shift: typeof shift }).__shift = shift;
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        const change = entry as PerformanceEntry & {
          value: number;
          hadRecentInput: boolean;
        };
        if (!change.hadRecentInput) shift.sum += change.value;
      }
    }).observe({ type: "layout-shift", buffered: true });
  });
}

const shiftSum = (page: Page) =>
  page.evaluate(
    () =>
      new Promise<number>((resolve) => {
        requestAnimationFrame(() =>
          requestAnimationFrame(() =>
            resolve(
              (window as unknown as { __shift: { sum: number } }).__shift.sum,
            ),
          ),
        );
      }),
  );

async function holdsInstallHint(page: Page): Promise<void> {
  await page.addInitScript(() => {
    Object.defineProperty(window.navigator, "standalone", { value: false });
    window.localStorage.setItem("sharecut.homeVisits", "1");
  });
}

for (const { width, height, touch } of WIDTHS) {
  test.describe(`Home loading shape at ${width}`, () => {
    test.use({
      viewport: { width, height },
      isMobile: width < 640,
      hasTouch: touch,
    });
    const wide = width >= 640;

    test("a returning user's skeleton sits exactly where the answer lands", async ({
      page,
    }) => {
      await mockBootstrap(page);
      await dismissSetupCard(page);
      const release = await holdRecents(page, answerWith(recents(6)));
      try {
        await page.goto("/?home=1");
        const blocks = page.locator(".sys-home .sys-skeleton-block");
        await expect(blocks.first()).toBeVisible();
        const shape = wide ? 6 : 4;
        await expect(blocks).toHaveCount(shape);
        const skeleton = await boxes(blocks, shape);
        const tiles = page.locator(".sys-home-tiles");
        const heading = page.locator("#home-recent");
        if (wide) {
          await expect(
            page.locator(".sys-home .sys-start--import"),
          ).toBeHidden();
          await expect(
            page.locator(".sys-home .sys-start--record"),
          ).toBeHidden();
          await expect(heading).toBeHidden();
        } else {
          await expect(tiles).toHaveCount(0);
        }
        const tilesBefore = wide ? await boxes(tiles, 1) : [];
        const headingBefore = wide ? await boxes(heading, 1) : [];
        await expect(page.locator(".sys-home-bar")).toHaveCount(0);

        release();
        const real = page.locator(
          wide ? ".sys-home .sys-project--card" : ".sys-home .sys-project--row",
        );
        await expect(real).toHaveCount(6);
        await expect(blocks).toHaveCount(0);
        expectSameBoxes(await boxes(real, shape), skeleton);
        if (wide) {
          expectSameBoxes(await boxes(tiles, 1), tilesBefore);
          expectSameBoxes(await boxes(heading, 1), headingBefore);
          expect(tilesBefore[0].height).toBeGreaterThan(0);
          const tile = await boxes(
            page.locator(".sys-home .sys-start--import"),
            1,
          );
          expect(Math.abs(tile[0].height - 160)).toBeLessThanOrEqual(1);
        }
        await expectNoHorizontalScroll(page);
      } finally {
        release();
      }
    });

    test("a first run shows only the skeleton, then the answer's tiles at their final size", async ({
      page,
    }) => {
      await mockBootstrap(page);
      await dismissSetupCard(page);
      const release = await holdRecents(page, answerWith([]));
      try {
        await page.goto("/?home=1");
        await expect(
          page.locator(".sys-home .sys-skeleton-block").first(),
        ).toBeVisible();
        const importTile = page.locator(".sys-home .sys-start--import");
        await expect(importTile).toBeHidden();
        await expect(page.locator(".sys-home .sys-start--record")).toBeHidden();
        release();
        await expect(importTile).toBeVisible();
        await expect(importTile).toHaveClass(/sys-start--primary/);
        await expect(page.locator(".sys-home .sys-skeleton")).toHaveCount(0);
        if (wide) {
          const tile = (await boxes(importTile, 1))[0];
          expect(Math.abs(tile.height - 220)).toBeLessThanOrEqual(1);
        }
        await expectNoHorizontalScroll(page);
      } finally {
        release();
      }
    });

    test("a first run with the Setup card still open shows no tile or card before the answer", async ({
      page,
    }) => {
      await mockBootstrap(page);
      const release = await holdRecents(page, answerWith([]));
      try {
        await page.goto("/?home=1");
        await expect(
          page.locator(".sys-home .sys-skeleton-block").first(),
        ).toBeVisible();
        const setup = page.getByRole("region", { name: "Get ShareCut ready" });
        const importTile = page.locator(".sys-home .sys-start--import");
        if (wide) {
          await expect(importTile).toBeHidden();
          await expect(page.locator(".sys-home .sys-setup")).toBeHidden();
          await expect(setup).toBeHidden();
          const status = page.locator(
            ".sys-home-hold--setup .sys-setup > .sr-only",
          );
          await expect(status).toHaveAttribute("role", "status");
          expect(
            await status.evaluate((node) => ({
              inert: node.closest("[inert]") !== null,
              visibility: getComputedStyle(node).visibility,
            })),
          ).toEqual({ inert: false, visibility: "visible" });
        } else {
          await expect(importTile).toHaveCount(0);
          await expect(setup).toBeVisible();
        }
        release();
        await expect(importTile).toBeVisible();
        await expect(setup).toBeVisible();
        await expect(page.locator(".sys-home .sys-skeleton")).toHaveCount(0);
        const tile = (await boxes(importTile, 1))[0];
        const card = (await boxes(page.locator(".sys-home .sys-setup"), 1))[0];
        expect(tile.y + tile.height).toBeLessThanOrEqual(card.y + 1);
        await expectNoHorizontalScroll(page);
      } finally {
        release();
      }
    });

    test("the answer with two episodes moves nothing that was visible", async ({
      page,
    }) => {
      await mockBootstrap(page);
      await recordShift(page);
      await dismissSetupCard(page);
      const release = await holdRecents(page, answerWith(recents(2)));
      try {
        await page.goto("/?home=1");
        await expect(
          page.locator(".sys-home .sys-skeleton-block").first(),
        ).toBeVisible();
        release();
        await expect(
          page.locator(wide ? ".sys-project--card" : ".sys-project--row"),
        ).toHaveCount(2);
        expect(await shiftSum(page)).toBeLessThan(0.01);
      } finally {
        release();
      }
    });

    test("a load that never answers shows the tiles once it is slow", async ({
      page,
    }) => {
      await mockBootstrap(page);
      await dismissSetupCard(page);
      const release = await holdRecents(page, answerWith([]));
      try {
        await page.goto("/?home=1");
        const importTile = page.locator(
          wide
            ? ".sys-home-tiles .sys-start--import"
            : ".sys-home-bar .sys-start--import",
        );
        await expect(page.getByText("Still loading…")).toBeVisible({
          timeout: 10_000,
        });
        await expect(importTile).toBeVisible();
        await expect(
          page.locator(".sys-home .sys-start--record"),
        ).toBeVisible();
        if (wide) {
          await expect(
            page.getByRole("heading", { name: "Recent" }),
          ).toBeVisible();
          const tile = (await boxes(importTile, 1))[0];
          expect(Math.abs(tile.height - 160)).toBeLessThanOrEqual(1);
          await expect(importTile).not.toHaveClass(/sys-start--primary/);
        }
        await expectNoHorizontalScroll(page);
      } finally {
        release();
      }
    });
  });
}

test.describe("Home loading shape on a tablet with the install hint", () => {
  test.use({
    viewport: { width: 820, height: 1180 },
    hasTouch: true,
  });

  test("holds the hint with the rest and lands it where it was", async ({
    page,
  }) => {
    await mockBootstrap(page);
    await holdsInstallHint(page);
    await dismissSetupCard(page);
    const release = await holdRecents(page, answerWith(recents(2)));
    try {
      await page.goto("/?home=1");
      await expect(
        page.locator(".sys-home .sys-skeleton-block").first(),
      ).toBeVisible();
      const hint = page.getByText("then Add to Home Screen.");
      await expect(hint).toBeHidden();
      const before = await boxes(page.locator(".sys-home .sys-card"), 1);
      release();
      await expect(hint).toBeVisible();
      await expect(page.locator(".sys-project--card")).toHaveCount(2);
      expectSameBoxes(
        await boxes(page.locator(".sys-home .sys-card"), 1),
        before,
      );
    } finally {
      release();
    }
  });
});

test.describe("Home loading shape on a laptop after a failed read", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("Try again keeps the tiles and the Recent head in place", async ({
    page,
  }) => {
    await mockBootstrap(page);
    await dismissSetupCard(page);
    let calls = 0;
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route(
      (url) => url.pathname === "/api/projects/recent",
      async (route) => {
        calls += 1;
        if (calls === 1) {
          await route.fulfill({ status: 500, json: { detail: "down" } });
          return;
        }
        await gate;
        await route.fulfill({ json: { projects: recents(2) } });
      },
    );
    try {
      await page.goto("/?home=1");
      await page.getByRole("button", { name: "Try again" }).click();
      await expect(page.locator(".sys-home .sys-skeleton")).toBeVisible();
      await expect(page.locator(".sys-home .sys-start--import")).toBeVisible();
      await expect(page.getByRole("heading", { name: "Recent" })).toBeVisible();
      release();
      await expect(page.locator(".sys-project--card")).toHaveCount(2);
    } finally {
      release();
    }
  });
});
