import path from "node:path";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { fontsReady } from "./fontsReady";
import {
  chooseHomeMenuItem,
  dismissSetupCard,
  expectHome,
  homeRecordTile,
  openHome,
} from "./home";
import { expectNoHorizontalScroll, mockBootstrap } from "./modelsMock";
import { setRootFontSize } from "./rootFontSize";

const EPISODE = "/tmp/sharecut-e2e-home-states/rosa/episode.sharecut";

const RECENT = {
  path: EPISODE,
  name: "Rosa and Maya",
  opened_at: "2026-10-27T10:00:00Z",
  edited_at: "2026-10-27T10:00:00Z",
  duration_sec: 3130,
  stage: "review",
  chip: { text: "Review 6", state: "needs-you" },
  peaks: [],
  folder_missing: false,
};

async function mockRecents(page: Page, projects: object[]): Promise<void> {
  await page.route(
    (url) => url.pathname === "/api/projects/recent",
    (route) => route.fulfill({ json: { projects } }),
  );
}

async function expectFocusedHomeAction(target: Locator): Promise<void> {
  await expect(target).toBeFocused();
  await expect
    .poll(() =>
      target.evaluate((element) => {
        const rect = element.getBoundingClientRect();
        const bar = document.querySelector(".sys-home-bar");
        const top = visualViewport?.offsetTop ?? 0;
        const bottom = top + (visualViewport?.height ?? innerHeight);
        const clearBottom = bar
          ? Math.min(bottom, bar.getBoundingClientRect().top)
          : bottom;
        return (
          rect.top >= top &&
          rect.bottom <= clearBottom + 0.5 &&
          element.contains(
            document.elementFromPoint(
              rect.left + rect.width / 2,
              rect.top + rect.height / 2,
            ),
          )
        );
      }),
    )
    .toBe(true);
}

test.describe("Home action focus at enlarged text", () => {
  test.use({
    viewport: { width: 320, height: 568 },
    isMobile: true,
    hasTouch: true,
  });

  test("removing the sole Recent row reveals the focused Import tile", async ({
    page,
  }) => {
    await mockBootstrap(page);
    let listed = [{ ...RECENT, folder_missing: true }];
    await page.route(
      (url) => url.pathname === "/api/projects/recent",
      (route) => {
        if (route.request().method() === "DELETE") {
          listed = [];
          return route.fulfill({ json: { removed: true } });
        }
        return route.fulfill({ json: { projects: listed } });
      },
    );
    await openHome(page);
    await setRootFontSize(page, 32);
    const remove = page.getByRole("button", {
      name: "Remove from list, Rosa and Maya",
      exact: true,
    });
    await remove.tap();
    await expect(remove).toHaveCount(0);
    await expectFocusedHomeAction(
      page.getByRole("button", { name: /^Import audio/ }),
    );
  });

  test("Show setup reveals Get ready above the pinned Home bar", async ({
    page,
  }) => {
    await mockBootstrap(page);
    await mockRecents(page, [
      { ...RECENT, chip: { text: "Waiting for setup", state: "needs-you" } },
    ]);
    await openHome(page);
    await setRootFontSize(page, 32);
    const show = page.getByRole("button", { name: "Show setup" });
    await show.focus();
    await show.press("Enter");
    await expectFocusedHomeAction(
      page.getByRole("button", { name: "Get ready" }),
    );
  });
});

test.describe("Returning Home Start tile fit", () => {
  test.use({ isMobile: true, hasTouch: true });

  for (const [width, height] of [
    [320, 568],
    [360, 640],
    [390, 844],
  ]) {
    test(`both Start labels and targets fit at ${width}px and enlarged text`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height });
      await mockBootstrap(page);
      await mockRecents(
        page,
        Array.from({ length: 6 }, (_, index) => ({
          ...RECENT,
          path: `/tmp/sharecut-e2e-home-states/episode-${index}/episode.sharecut`,
          name: `Episode ${index + 1}`,
        })),
      );
      await openHome(page);
      const bar = page.locator(".sys-home-bar");
      const tiles = bar.getByRole("button");
      await expect(tiles).toHaveCount(2);
      await expect(
        bar.getByRole("button", { name: /^Import audio/ }),
      ).toBeVisible();
      await expect(bar.getByRole("button", { name: /^Record/ })).toBeVisible();
      for (const fontSize of [16, 20, 24, 28, 32]) {
        await setRootFontSize(page, fontSize);
        await fontsReady(page);
        await expectNoHorizontalScroll(page);
        for (const tile of await tiles.all()) {
          await expect
            .poll(() =>
              tile.evaluate((element) => {
                const box = element.getBoundingClientRect();
                const range = document.createRange();
                range.selectNodeContents(
                  element.querySelector(".sys-start-title")!,
                );
                const viewportBottom =
                  (visualViewport?.offsetTop ?? 0) +
                  (visualViewport?.height ?? innerHeight);
                return (
                  box.width >= 44 &&
                  box.height >= 44 &&
                  box.left >= 0 &&
                  box.right <= document.documentElement.clientWidth + 0.5 &&
                  box.bottom <= viewportBottom + 0.5 &&
                  [...range.getClientRects()].every(
                    (ink) =>
                      ink.left >= box.left - 0.5 &&
                      ink.right <= box.right + 0.5 &&
                      ink.top >= box.top - 0.5 &&
                      ink.bottom <= box.bottom + 0.5,
                  ) &&
                  element.contains(
                    document.elementFromPoint(
                      box.x + box.width / 2,
                      box.y + box.height / 2,
                    ),
                  )
                );
              }),
            )
            .toBe(true);
        }
      }
    });
  }
});

test.describe("Home states", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
  });

  test("the audio tools guide link holds the 44px touch floor", async ({
    page,
  }) => {
    await mockBootstrap(page, { ffmpeg: "missing" });
    await mockRecents(page, []);
    await openHome(page, { dismissSetup: false });
    const link = page.getByRole("link", {
      name: "Setup guide for the audio tools",
    });
    await expect(link).toBeVisible();
    const box = (await link.boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(43.5);
    expect(box.width).toBeGreaterThanOrEqual(43.5);
    await expectNoHorizontalScroll(page);
  });

  test("Home Setup recovery prose fits narrow phones at large text", async ({
    page,
  }) => {
    await mockBootstrap(page, { ffmpeg: "missing" });
    await mockRecents(page, []);
    await openHome(page, { dismissSetup: false });
    await setRootFontSize(page, 32);
    const setup = page.locator(".sys-setup");
    const detail = setup.getByText(
      "Reinstall ShareCut Studio to restore them.",
    );
    for (const width of [320, 390]) {
      await page.setViewportSize({ width, height: 844 });
      await expect(detail).toHaveCSS("font-family", /IBM Plex Sans/);
      await expect(
        setup.getByRole("button", { name: "Check again" }),
      ).toBeVisible();
      await expectNoHorizontalScroll(page);
      expect(await detail.evaluate((node) => node.scrollHeight)).toBe(
        await detail.evaluate((node) => node.clientHeight),
      );
    }
  });

  test("Models matches Home missing audio-tools copy and setup guide link", async ({
    page,
  }) => {
    await mockBootstrap(page, { ffmpeg: "missing" });
    await mockRecents(page, []);
    await openHome(page, { dismissSetup: false });

    const setup = page.locator(".sys-setup");
    await expect(setup.getByText("Audio tools are missing.")).toBeVisible();
    await expect(
      setup.getByText("Reinstall ShareCut Studio to restore them."),
    ).toBeVisible();
    const homeGuide = setup.getByRole("link", {
      name: "Setup guide for the audio tools",
    });
    await expect(homeGuide).toBeVisible();

    await chooseHomeMenuItem(page, "Settings");
    await page.getByRole("button", { name: "Models" }).click();
    const models = page.getByRole("dialog", { name: "Models" });
    await expect(models.getByText("Audio tools are missing.")).toBeVisible();
    await expect(
      models.getByText("Reinstall ShareCut Studio to restore them."),
    ).toBeVisible();
    const modelsGuide = models.getByRole("link", {
      name: "Setup guide for the audio tools",
    });
    await expect(modelsGuide).toBeVisible();
    await expect(modelsGuide).toHaveAttribute("target", "_blank");
    await expect(modelsGuide).toHaveAttribute(
      "href",
      (await homeGuide.getAttribute("href"))!,
    );

    await setRootFontSize(page, 32);
    await page.setViewportSize({ width: 320, height: 844 });
    await expect(modelsGuide).toBeVisible();
    await expectNoHorizontalScroll(page);
  });

  test("Home setup retry keeps keyboard focus on the available action", async ({
    page,
  }) => {
    const status: { ffmpeg: "missing" | "installed" } = { ffmpeg: "missing" };
    await mockBootstrap(page, status);
    await mockRecents(page, []);
    await openHome(page, { dismissSetup: false });
    const retry = page.getByRole("button", { name: "Check again" });
    const checked = () =>
      page.waitForResponse(
        (response) =>
          new URL(response.url()).pathname === "/api/bootstrap/status",
      );
    await retry.focus();
    const stillMissing = checked();
    await page.keyboard.press("Enter");
    await stillMissing;
    await expect(retry).toBeFocused();

    status.ffmpeg = "installed";
    const toolsFound = checked();
    await page.keyboard.press("Enter");
    await toolsFound;
    await expect(page.getByRole("button", { name: "Get ready" })).toBeFocused();
  });

  test("an Open other path error stays above Recent on a phone", async ({
    page,
  }, info) => {
    await mockRecents(page, [RECENT]);
    await page.route("**/api/project/pick", (route) =>
      route.fulfill({ json: { unavailable: true } }),
    );
    await openHome(page);
    const recent = page.getByRole("list", { name: "Recent episodes" });
    await expect(recent).toBeVisible();
    await page.getByRole("button", { name: "Open other…" }).tap();
    const form = page.getByRole("form", { name: "Open another episode" });
    await form
      .getByRole("textbox", { name: "Folder of the episode" })
      .fill(path.join(path.dirname(e2eProjectPath), "Unopened episode"));
    await form.getByRole("button", { name: "Open" }).tap();
    await expect(form.getByRole("alert")).toHaveText(
      /Studio couldn't find that folder/,
    );
    const formBox = (await form.boundingBox())!;
    const recentBox = (await recent.boundingBox())!;
    expect(formBox.y + formBox.height).toBeLessThanOrEqual(recentBox.y);
    await expectNoHorizontalScroll(page);
    await page.screenshot({
      path: info.outputPath("home-open-other-iphone.png"),
    });
  });

  test("a tap on Remove from list takes a moved row off Home, and a failed remove puts it back", async ({
    page,
  }) => {
    const MOVED_ROW = {
      ...RECENT,
      path: `${EPISODE}.moved`,
      name: "Moved interview",
      folder_missing: true,
    };
    let listed: object[] = [RECENT, MOVED_ROW];
    let failNext = false;
    let heldFailure: Promise<void> | undefined;
    let releaseFailure = () => {};
    const forgotten: string[] = [];
    await mockBootstrap(page);
    await page.route(
      (url) => url.pathname === "/api/projects/recent",
      async (route) => {
        if (route.request().method() !== "DELETE") {
          return route.fulfill({ json: { projects: listed } });
        }
        if (failNext) {
          await heldFailure;
          return route.fulfill({ status: 500, json: { detail: "no" } });
        }
        const path = new URL(route.request().url()).searchParams.get("path");
        forgotten.push(path ?? "");
        listed = listed.filter(
          (row) => (row as { path: string }).path !== path,
        );
        return route.fulfill({ json: { removed: true } });
      },
    );
    await openHome(page);
    const remove = page.getByRole("button", {
      name: "Remove from list, Moved interview",
    });
    await expect(remove).toBeVisible();
    const box = (await remove.boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(43.5);
    expect(box.width).toBeGreaterThanOrEqual(43.5);
    const neighbour = page.getByRole("button", { name: /^Rosa and Maya/ });
    failNext = true;
    heldFailure = new Promise<void>((resolve) => {
      releaseFailure = resolve;
    });
    await remove.focus();
    await page.keyboard.press("Enter");
    try {
      await expect(neighbour).toBeFocused();
    } finally {
      releaseFailure();
    }
    await expect(
      page.getByText("That episode is still listed. Try again."),
    ).toBeVisible();
    await expect(remove).toBeFocused();
    await expect(
      page.getByText("Removed from list: Moved interview."),
    ).toHaveCount(0);
    heldFailure = new Promise<void>((resolve) => {
      releaseFailure = resolve;
    });
    await page.keyboard.press("Enter");
    try {
      await expect(neighbour).toBeFocused();
      await page.getByRole("button", { name: "Import audio" }).focus();
      await neighbour.focus();
    } finally {
      releaseFailure();
    }
    await expect(
      page.getByText("That episode is still listed. Try again."),
    ).toBeVisible();
    await expect(remove).toBeVisible();
    await expect(neighbour).toBeFocused();

    failNext = false;
    await remove.tap();
    await expect(remove).toHaveCount(0);
    expect(forgotten).toEqual([MOVED_ROW.path]);
    await expect(
      page.getByText("Removed from list: Moved interview."),
    ).toBeAttached();
    await expect(
      page.getByText("That episode is still listed. Try again."),
    ).toHaveCount(0);
    await expect(neighbour).toBeFocused();
  });

  test("a later refresh cannot return focus after a refusal did not restore the card", async ({
    page,
  }) => {
    const running = {
      ...RECENT,
      chip: { text: "Preparing", state: "running" },
    };
    const moved = {
      ...RECENT,
      path: `${EPISODE}.moved`,
      name: "Moved interview",
      folder_missing: true,
    };
    let readsAfterRefusal = 0;
    let refused = false;
    let releaseFailure = () => {};
    const heldFailure = new Promise<void>((resolve) => {
      releaseFailure = resolve;
    });
    await mockBootstrap(page);
    await page.route(
      (url) => url.pathname === "/api/projects/recent",
      async (route) => {
        if (route.request().method() === "DELETE") {
          await heldFailure;
          refused = true;
          return route.fulfill({ status: 500, json: { detail: "no" } });
        }
        const projects =
          refused && ++readsAfterRefusal === 1 ? [running] : [running, moved];
        return route.fulfill({ json: { projects } });
      },
    );
    await openHome(page);
    const remove = page.getByRole("button", {
      name: "Remove from list, Moved interview",
    });
    const neighbour = page.getByRole("button", { name: /^Rosa and Maya/ });
    await remove.focus();
    await page.keyboard.press("Enter");
    try {
      await expect(neighbour).toBeFocused();
      await expect(remove).toHaveCount(0);
    } finally {
      releaseFailure();
    }
    await expect(
      page.getByText("That episode is still listed. Try again."),
    ).toBeVisible();
    await expect(remove).toBeVisible();
    expect(readsAfterRefusal).toBeGreaterThanOrEqual(2);
    await expect(neighbour).toBeFocused();
  });

  test("opening a card marks it busy and moves nothing", async ({ page }) => {
    await mockBootstrap(page);
    await mockRecents(page, [RECENT]);
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route(
      (url) => url.pathname === "/api/project/open",
      async (route) => {
        await held;
        await route.fulfill({ status: 500, json: { detail: "held" } });
      },
    );
    try {
      await openHome(page);
      const card = page.getByRole("button", { name: /^Rosa and Maya/ });
      await expect(card).toBeVisible();
      const before = (await card.boundingBox())!;
      await card.click();
      await expect(
        page.getByRole("status").getByText("Opening…"),
      ).toBeVisible();
      await expect(card).toHaveAttribute("aria-busy", "true");
      const after = (await card.boundingBox())!;
      expect(after.y).toBe(before.y);
      expect(after.height).toBe(before.height);
    } finally {
      release();
    }
    await expect(
      page.getByRole("button", { name: /^Rosa and Maya/ }),
    ).not.toHaveAttribute("aria-busy", "true");
  });
});

test.describe("Home first card ring", () => {
  test("the accent ring follows focus, not the first card", async ({
    page,
  }) => {
    await mockBootstrap(page);
    await mockRecents(page, [
      { ...RECENT, path: `${EPISODE}.moved`, folder_missing: true },
      RECENT,
    ]);
    await openHome(page);
    const cards = page.locator(".sys-project");
    await expect(cards).toHaveCount(2);
    const outline = (index: number) =>
      cards.nth(index).evaluate((el) => getComputedStyle(el).outlineStyle);
    await expect.poll(() => outline(1)).toBe("solid");
    expect(await outline(0)).toBe("none");
    await homeRecordTile(page).focus();
    await expect.poll(() => outline(1)).toBe("none");
    expect(await outline(0)).toBe("none");
  });
});

test.describe("Home at a large root font", () => {
  test.use({
    viewport: { width: 360, height: 740 },
    isMobile: true,
    hasTouch: true,
  });

  test("the phone layout does not scroll sideways at a 32px root", async ({
    page,
  }) => {
    await mockBootstrap(page);
    await mockRecents(page, [RECENT]);
    await openHome(page);
    const row = ["ShareCut app menu", "Record"].map((name) =>
      page.getByRole("button", { name, exact: name !== "Record" }).first(),
    );
    const heights = () =>
      Promise.all(
        row.map(async (button) => (await button.boundingBox())!.height),
      );
    const normal = await heights();
    await setRootFontSize(page, 32);
    await expect
      .poll(async () =>
        (await heights()).every((height, i) => height > normal[i]! * 1.5),
      )
      .toBe(true);
    await expectNoHorizontalScroll(page);
    for (const name of ["ShareCut app menu", "Record"]) {
      const box = (await page
        .getByRole("button", { name, exact: name !== "Record" })
        .first()
        .boundingBox())!;
      expect(box.x + box.width).toBeLessThanOrEqual(360);
    }
  });
});

test.describe("Home Recent rows at a large root font", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
  });

  const ROWS = [
    {
      ...RECENT,
      path: `${EPISODE}.notes`,
      name: "Solo_notes",
      chip: { text: "Waiting for setup", state: "needs-you" },
    },
    {
      ...RECENT,
      path: `${EPISODE}.moved`,
      name: "Episode_12_interview_moved",
      folder_missing: true,
    },
    RECENT,
    {
      ...RECENT,
      path: `${EPISODE}.token`,
      name: `Episode_${"x".repeat(40)}`,
      duration_sec: 1e24,
      chip: { text: `Waiting_${"y".repeat(40)}`, state: "needs-you" },
    },
  ];

  /** Index of the moved row in ROWS. */
  const MOVED = 1;

  type Box = { x: number; y: number; r: number; b: number };

  async function measureRows(page: Page) {
    return page.evaluate(() => {
      const box = (el: Element): Box => {
        const rect = el.getBoundingClientRect();
        return { x: rect.x, y: rect.y, r: rect.right, b: rect.bottom };
      };
      const hits = (a: Box, b: Box) =>
        a.x < b.r - 0.5 &&
        b.x < a.r - 0.5 &&
        a.y < b.b - 0.5 &&
        b.y < a.b - 0.5;
      return [...document.querySelectorAll(".sys-project--row")].map((row) => {
        const rowBox = box(row);
        const parts = (
          [
            ["name", ".sys-project-name"],
            ["meta", ".sys-project-meta"],
            ["chip", ".sys-pill-text"],
            ["forget", ".sys-project-forget"],
            ["find", ".sys-project-find"],
          ] as const
        )
          .map(
            ([label, selector]) =>
              [label, row.querySelector(selector)] as const,
          )
          .filter((entry): entry is [(typeof entry)[0], Element] => !!entry[1]);
        const clipped = parts
          .filter(
            ([, el]) =>
              el.scrollWidth > el.clientWidth + 0.5 ||
              el.scrollHeight > el.clientHeight + 1.5,
          )
          .map(([label]) => label);
        const outside = parts
          .filter(([, el]) => {
            const b = box(el);
            return (
              b.x < rowBox.x - 0.5 ||
              b.r > rowBox.r + 0.5 ||
              b.b > rowBox.b + 0.5
            );
          })
          .map(([label]) => label);
        const isAction = (label: string) =>
          label === "find" || label === "forget";
        const text = parts.filter(([label]) => !isAction(label));
        const actions = parts.filter(([label]) => isAction(label));
        const actionOverlaps = actions.flatMap(([label, action]) => [
          ...text
            .filter(([, el]) => hits(box(el), box(action)))
            .map(([l]) => `${label}:${l}`),
          ...actions
            .filter(
              ([other, el]) => other > label && hits(box(el), box(action)),
            )
            .map(([l]) => `${label}:${l}`),
        ]);
        const forget = parts.find(([label]) => label === "forget");
        const find = parts.find(([label]) => label === "find");
        const meta = row.querySelector(".sys-project-meta");
        const targets = [...row.querySelectorAll("button")]
          .filter((b) => b.offsetParent)
          .map((b) => {
            const rect = b.getBoundingClientRect();
            return { w: rect.width, h: rect.height };
          });
        return {
          height: rowBox.b - rowBox.y,
          clipped,
          outside,
          actionOverlaps,
          actionsBelowText: actions.every(
            ([, el]) =>
              box(el).y >= Math.max(...text.map(([, el]) => box(el).b)) - 0.5,
          ),
          hasActions: actions.length > 0,
          hasForget: !!forget,
          hasFind: !!find,
          forgetBeforeFind:
            !!forget && !!find ? box(forget[1]).x < box(find[1]).x : true,
          // The 21rem container query makes meta wrap; it governs healthy rows.
          metaWraps: meta
            ? getComputedStyle(meta).whiteSpace === "normal"
            : false,
          targets,
        };
      });
    });
  }

  test("rows show the whole name, meta and chip, and Remove from list and Find sit under them", async ({
    page,
  }, info) => {
    await mockBootstrap(page);
    await mockRecents(page, ROWS);
    await openHome(page);
    const list = page.locator(".sys-project--row");
    await expect(list).toHaveCount(ROWS.length);
    await fontsReady(page);
    const normal = await measureRows(page);
    // Healthy rows are 74 px. The moved row stacks its actions under the text at every
    // width (a deliberate change from the single 72 px line of the frozen spec), so it is taller.
    expect(
      normal.filter((_, i) => i !== MOVED).map((row) => row.height),
    ).toEqual(ROWS.filter((_, i) => i !== MOVED).map(() => 74));
    // About 108 px (fine) to 126 px (coarse) at a 16 px root: taller than healthy, still compact.
    expect(normal[MOVED]!.height).toBeGreaterThan(74);
    expect(normal[MOVED]!.height).toBeLessThan(140);
    for (const [i, row] of normal.entries()) {
      expect(row.hasForget).toBe(i === MOVED);
      expect(row.hasFind).toBe(i === MOVED);
      if (i === MOVED) {
        expect(row.actionsBelowText).toBe(true);
        expect(row.actionOverlaps).toEqual([]);
        expect(row.outside).toEqual([]);
        expect(row.forgetBeforeFind).toBe(true);
      }
      // At 100% names and the long-token row's meta ellipsize by design; only the large layout wraps them.
      const ellipsized = i === ROWS.length - 1 ? ["name", "meta"] : ["name"];
      expect(row.clipped.filter((part) => !ellipsized.includes(part))).toEqual(
        [],
      );
      expect(row.targets.every((t) => t.h >= 43.5 && t.w >= 43.5)).toBe(true);
    }
    await page.screenshot({ path: info.outputPath("home-rows-100.png") });

    await setRootFontSize(page, 32);
    await expectNoHorizontalScroll(page);
    await expect
      .poll(async () => (await measureRows(page))[0]!.height)
      .toBeGreaterThan(normal[0]!.height * 1.5);
    const large = await measureRows(page);
    expect(large.some((row) => row.hasForget && row.hasFind)).toBe(true);
    for (const row of large) {
      expect(row.clipped).toEqual([]);
      expect(row.outside).toEqual([]);
      expect(row.actionOverlaps).toEqual([]);
      expect(row.actionsBelowText).toBe(true);
      expect(row.forgetBeforeFind).toBe(true);
      expect(row.targets.every((t) => t.h >= 43.5 && t.w >= 43.5)).toBe(true);
    }
    await page.screenshot({ path: info.outputPath("home-rows-200.png") });
  });

  // The large-text row layout is `@container sys-home (max-width: 21rem)`. Home spans the
  // viewport, so 390px is 21rem at a root of 390/21 = 18.57px. 18.5px and 18.75px sit within
  // 1% either side of that (both exact in binary, so the computed size reads back as set);
  // a threshold anywhere outside 20.8rem to 21.08rem flips one of them.
  test("the large-text row layout starts at a 21rem Home container", async ({
    page,
  }) => {
    await mockBootstrap(page);
    await mockRecents(page, ROWS);
    await openHome(page);
    await expect(page.locator(".sys-project--row")).toHaveCount(ROWS.length);
    expect(
      await page.locator(".sys-home").evaluate((el) => el.clientWidth),
    ).toBe(390);

    // The moved row's actions are under its text at every width; the 21rem query is
    // observed on a healthy row, whose meta line wraps only inside it.
    const healthy = async () => (await measureRows(page))[0]!;
    const expectWrapping = async (wraps: boolean) => {
      await expect.poll(async () => (await healthy()).metaWraps).toBe(wraps);
      const moved = (await measureRows(page))[MOVED]!;
      expect(moved.actionsBelowText).toBe(true);
      expect(moved.actionOverlaps).toEqual([]);
    };

    await expectWrapping(false);
    await setRootFontSize(page, 18.5);
    await expectWrapping(false);
    await setRootFontSize(page, 18.75);
    await expectWrapping(true);
    await setRootFontSize(page, 20);
    await expectWrapping(true);
  });

  test("rows keep their 100% height on a phone", async ({ page }) => {
    await mockBootstrap(page);
    await mockRecents(page, [RECENT]);
    await openHome(page);
    const row = page.locator(".sys-project--row").first();
    await expect(row).toBeVisible();
    expect((await row.boundingBox())!.height).toBe(74);
  });
});

const LONG_MOVED = {
  ...RECENT,
  path: `${EPISODE}.long`,
  name: "Live from the studio with a very long guest name that wraps",
  folder_missing: true,
  duration_sec: 3870,
};

for (const pointer of ["fine", "coarse"] as const) {
  test.describe(`Home moved card, ${pointer} pointer`, () => {
    test.use({
      viewport: { width: 1280, height: 900 },
      hasTouch: pointer === "coarse",
      isMobile: pointer === "coarse",
    });

    for (const root of [16, 32]) {
      test(`Remove from list and Find stay clear of the name, meta and chip at a ${root}px root`, async ({
        page,
      }) => {
        await mockBootstrap(page);
        await mockRecents(page, [RECENT, LONG_MOVED]);
        await openHome(page);
        await page.addStyleTag({
          content:
            ".sys-home .sys-project-list--card{grid-template-columns:repeat(auto-fill,15rem)!important}",
        });
        if (root !== 16) await setRootFontSize(page, root);
        const card = page.locator(".sys-project--card[data-missing]");
        await expect(card).toBeVisible();
        await fontsReady(page);
        const m = await card.evaluate((el) => {
          const rect = (selector: string) =>
            el.querySelector(selector)!.getBoundingClientRect();
          const hits = (a: DOMRect, b: DOMRect) =>
            a.left < b.right - 0.5 &&
            b.left < a.right - 0.5 &&
            a.top < b.bottom - 0.5 &&
            b.top < a.bottom - 0.5;
          const card = el.getBoundingClientRect();
          const text = [".sys-project-name", ".sys-project-meta", ".sys-pill"];
          const buttons = [".sys-project-forget", ".sys-project-find"];
          const forget = el.querySelector<HTMLElement>(".sys-project-forget")!;
          const name = el.querySelector<HTMLElement>(".sys-project-name")!;
          const probe = document.createElement("span");
          probe.style.color = "var(--color-text-secondary)";
          document.body.append(probe);
          const secondary = getComputedStyle(probe).color;
          probe.remove();
          const style = getComputedStyle(forget);
          return {
            width: card.width,
            height: card.height,
            overlaps: buttons.flatMap((b) =>
              [...text, ...buttons.filter((o) => o > b)]
                .filter((t) => hits(rect(b), rect(t)))
                .map((t) => `${b} x ${t}`),
            ),
            outside: [...text, ...buttons].filter((s) => {
              const r = rect(s);
              return (
                r.left < card.left - 0.5 ||
                r.right > card.right + 0.5 ||
                r.bottom > card.bottom + 0.5
              );
            }),
            nameClipped: name.scrollHeight > name.clientHeight + 0.5,
            sizes: buttons.map((b) => {
              const r = rect(b);
              return { w: r.width, h: r.height };
            }),
            forgetColor: style.color,
            secondary,
            decoration: style.textDecorationLine,
            stripDisplay: getComputedStyle(
              el.querySelector(".sys-project-strip")!,
            ).display,
          };
        });
        const rem = root;
        expect(m.width).toBeCloseTo(15 * rem, 0);
        expect(m.height).toBeCloseTo(9.5 * rem, 0);
        expect(m.overlaps).toEqual([]);
        expect(m.outside).toEqual([]);
        expect(m.nameClipped).toBe(false);
        expect(m.stripDisplay).toBe("none");
        // Quiet: the secondary text colour and no underline until hover or focus.
        expect(m.forgetColor).toBe(m.secondary);
        expect(m.decoration).toBe("none");
        for (const size of m.sizes) {
          // 24px (1.5rem) fine floor, 44px (2.75rem) coarse floor, both scaled by the root.
          const floor = pointer === "coarse" ? 2.75 * rem : 1.5 * rem;
          expect(size.h).toBeGreaterThanOrEqual(floor - 0.5);
        }

        if (pointer === "fine" && root === 16) {
          const remove = card.getByRole("button", {
            name: `Remove from list, ${LONG_MOVED.name}`,
            exact: true,
          });
          await remove.hover();
          await expect(remove).toHaveCSS("text-decoration-line", "underline");
          await page.mouse.move(0, 0);
          await expect(remove).toHaveCSS("text-decoration-line", "none");
          await card.locator("[data-project-open]").press("Tab");
          await expect(remove).toBeFocused();
          await expect(remove).toHaveCSS("text-decoration-line", "underline");
        }
      });
    }
  });
}

// The fluid grid can hand the moved card less than 15rem (iPad 820 wide at a 32px root), and
// then the Remove from list / Find band wraps to two rows. The card must grow, not clip.
// The phone shows rows, so there the same box checks run on the moved row.
const SCREENS = [
  { name: "iPad", width: 820, height: 1180, touch: true },
  { name: "phone", width: 390, height: 844, touch: true },
  { name: "desktop", width: 1280, height: 900, touch: false },
] as const;

for (const screen of SCREENS) {
  test.describe(`Home moved card in the fluid grid, ${screen.name} ${screen.width}px`, () => {
    test.use({
      viewport: { width: screen.width, height: screen.height },
      hasTouch: screen.touch,
      isMobile: screen.touch,
    });

    for (const root of [16, 32]) {
      test(`keeps both buttons whole inside the card at a ${root}px root`, async ({
        page,
      }) => {
        await mockBootstrap(page);
        await mockRecents(page, [RECENT, LONG_MOVED]);
        await openHome(page);
        if (root !== 16) await setRootFontSize(page, root);
        const card = page.locator(".sys-project[data-missing]");
        await expect(card).toBeVisible();
        await fontsReady(page);
        const m = await card.evaluate((el) => {
          const rect = (selector: string) =>
            el.querySelector(selector)!.getBoundingClientRect();
          const hits = (a: DOMRect, b: DOMRect) =>
            a.left < b.right - 0.5 &&
            b.left < a.right - 0.5 &&
            a.top < b.bottom - 0.5 &&
            b.top < a.bottom - 0.5;
          const box = el.getBoundingClientRect();
          const text = [".sys-project-name", ".sys-project-meta", ".sys-pill"];
          const buttons = [".sys-project-forget", ".sys-project-find"];
          return {
            width: box.width,
            height: box.height,
            rem: Number.parseFloat(
              getComputedStyle(document.documentElement).fontSize,
            ),
            outside: buttons.filter((b) => {
              const r = rect(b);
              return (
                r.left < box.left - 0.5 ||
                r.right > box.right + 0.5 ||
                r.top < box.top - 0.5 ||
                r.bottom > box.bottom + 0.5
              );
            }),
            overlaps: buttons.flatMap((b) =>
              [...text, ...buttons.filter((o) => o > b)]
                .filter((t) => hits(rect(b), rect(t)))
                .map((t) => `${b} x ${t}`),
            ),
            clipped: el.scrollHeight - el.clientHeight,
          };
        });
        expect(m.rem).toBe(root);
        expect(m.outside).toEqual([]);
        expect(m.overlaps).toEqual([]);
        expect(m.clipped).toBeLessThanOrEqual(0.5);
        // A card never shrinks below its 9.5rem; the phone shows a row, which has no such floor.
        if (screen.width > 600) {
          expect(m.height).toBeGreaterThanOrEqual(9.5 * root - 0.5);
        }
        test.info().annotations.push({
          type: "size",
          description: `${m.width.toFixed(1)} x ${m.height.toFixed(1)}`,
        });
      });
    }
  });
}

test("a Recent card named Recording does not make Home's Record tile ambiguous", async ({
  page,
}) => {
  await mockBootstrap(page);
  await mockRecents(page, [
    { ...RECENT, path: `${EPISODE}.recording`, name: "Recording identity QA" },
  ]);
  await page.route("**/api/project/create", (route) =>
    route.fulfill({ status: 500, body: "{}" }),
  );
  await dismissSetupCard(page);
  await page.goto("/?home=1");
  await expect(
    page.getByRole("button", { name: "Recording identity QA" }),
  ).toBeVisible();
  await expectHome(page);
  const created = page.waitForRequest("**/api/project/create");
  await homeRecordTile(page).click();
  await created;
});

async function expectFitsVisualViewport(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () =>
      document.documentElement.scrollWidth -
      (window.visualViewport?.width ?? window.innerWidth),
  );
  expect(overflow).toBeLessThanOrEqual(0);
}

async function expectLabelWhole(label: Locator): Promise<void> {
  const [scroll, client] = await label.evaluate((el) => [
    el.scrollWidth,
    el.clientWidth,
  ]);
  expect(scroll).toBeLessThanOrEqual(client);
}

const EMPTY_HOME_SIZES = [
  { name: "phone", width: 390, height: 844 },
  { name: "iPad", width: 820, height: 1180 },
];

for (const size of EMPTY_HOME_SIZES) {
  test.describe(`Empty Home on a ${size.name}`, () => {
    test.use({
      viewport: { width: size.width, height: size.height },
      isMobile: true,
      hasTouch: true,
    });

    test("the tiles start in the first screen and the page does not scroll sideways", async ({
      page,
    }) => {
      await mockBootstrap(page);
      await mockRecents(page, []);
      await openHome(page);
      const import_ = page.locator(".sys-home .sys-start--import");
      const record = homeRecordTile(page);
      for (const tile of [import_, record]) {
        const box = (await tile.boundingBox())!;
        expect(box.y).toBeLessThan(300);
        expect(box.y + box.height).toBeLessThanOrEqual(size.height);
      }
      await expect(
        page.getByText("Your episodes will appear here."),
      ).toBeVisible();
      await expect(page.getByText(/Drop a file anywhere/)).toBeHidden();
      await expectNoHorizontalScroll(page);
    });
  });
}

for (const width of [390, 360]) {
  test.describe(`Empty Home at ${width}px wide`, () => {
    test.use({
      viewport: { width, height: 844 },
      isMobile: true,
      hasTouch: true,
    });

    test("both tiles stay inside the page with whole labels at a 32px root", async ({
      page,
    }) => {
      await mockBootstrap(page);
      await mockRecents(page, []);
      await openHome(page);
      await setRootFontSize(page, 32);
      await expectFitsVisualViewport(page);
      for (const tile of [
        page.locator(".sys-home .sys-start--import"),
        homeRecordTile(page),
      ]) {
        const box = (await tile.boundingBox())!;
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(width);
        await expectLabelWhole(tile.locator(".sys-start-title"));
      }
    });
  });
}

test.describe("Home with many recents on a phone", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
  });

  test("a focused last Recent row is not hidden under the bottom bar", async ({
    page,
  }) => {
    await mockBootstrap(page);
    await mockRecents(
      page,
      Array.from({ length: 8 }, (_, i) => ({
        ...RECENT,
        path: `${EPISODE}.${i}`,
        name: `Episode ${i}`,
      })),
    );
    await openHome(page);
    const last = page.getByRole("button", { name: /^Episode 7/ });
    await last.focus();
    await expect
      .poll(async () => {
        const box = (await last.boundingBox())!;
        const bar = (await page.locator(".sys-home-bar").boundingBox())!;
        return box.y + box.height <= bar.y;
      })
      .toBe(true);
  });
});

test.describe("Home while the Recent list loads on a phone", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
  });

  test("an empty result never shows the tiles at the bottom first", async ({
    page,
  }) => {
    await mockBootstrap(page);
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route(
      (url) => url.pathname === "/api/projects/recent",
      async (route) => {
        await held;
        await route.fulfill({ json: { projects: [] } });
      },
    );
    await dismissSetupCard(page);
    await page.goto("/?home=1");
    await expect(
      page.getByRole("heading", { level: 1, name: "ShareCut" }),
    ).toBeVisible();
    await page.evaluate(() => {
      const seen: number[] = [];
      (window as unknown as { __tileTops: number[] }).__tileTops = seen;
      const sample = () => {
        const tile = document.querySelector(".sys-home .sys-start--import");
        if (tile) seen.push(tile.getBoundingClientRect().top);
      };
      new MutationObserver(sample).observe(document.body, {
        childList: true,
        subtree: true,
      });
    });
    await expect(page.locator(".sys-home .sys-start--import")).toHaveCount(0);
    release();
    await expect(page.locator(".sys-home .sys-start--import")).toBeVisible();
    await expect(
      page.getByText("Your episodes will appear here."),
    ).toBeVisible();
    const tops = await page.evaluate(
      () => (window as unknown as { __tileTops: number[] }).__tileTops,
    );
    expect(tops.length).toBeGreaterThan(0);
    for (const top of tops) expect(top).toBeLessThan(300);
  });
});

test.describe("Home when the Recent list never answers on a phone", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
  });

  test("keeps keyboard focus when slow Recents resolves empty", async ({
    page,
  }) => {
    await mockBootstrap(page);
    let release = () => {};
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route(
      (url) => url.pathname === "/api/projects/recent",
      async (route) => {
        await pending;
        await route.fulfill({ json: { projects: [] } });
      },
    );
    await dismissSetupCard(page);
    await page.goto("/?home=1");
    const record = page.locator(".sys-home-bar .sys-start--record");
    await expect(record).toBeVisible({ timeout: 10_000 });
    await record.focus();
    release();
    await expect(page.locator("main .sys-start--record")).toBeFocused();
  });

  test("Import and Record become reachable once the load is slow", async ({
    page,
  }) => {
    await mockBootstrap(page);
    await page.route(
      (url) => url.pathname === "/api/projects/recent",
      () => new Promise<void>(() => {}),
    );
    await dismissSetupCard(page);
    await page.goto("/?home=1");
    await expect(page.getByText("Still loading…")).toBeVisible({
      timeout: 10_000,
    });
    await expect(
      page.locator(".sys-home-bar .sys-start--import"),
    ).toBeVisible();
    await expect(homeRecordTile(page)).toBeVisible();
    await expectNoHorizontalScroll(page);
  });
});

for (const { width, height, theme } of [
  { width: 1280, height: 800, theme: "light" },
  { width: 1280, height: 800, theme: "dark" },
  { width: 390, height: 844, theme: "light" },
] as const) {
  test(`Home setup announces retry and result at ${width} in ${theme}`, async ({
    page,
  }, info) => {
    await page.setViewportSize({ width, height });
    await page.emulateMedia({ colorScheme: theme });
    const status: { ffmpeg: "missing" | "installed" } = { ffmpeg: "missing" };
    await mockBootstrap(page, status);
    await mockRecents(page, []);
    await openHome(page, { dismissSetup: false });
    const setup = page.locator(".sys-setup");
    await setup.screenshot({ path: info.outputPath("before-retry.png") });
    const retry = setup.getByRole("button", { name: "Check again" });
    const announcement = setup.getByRole("status");
    const original = await announcement.elementHandle({ timeout: 3000 });
    let release = () => {};
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route("**/api/bootstrap/status*", async (route) => {
      await pending;
      await route.fallback();
    });
    await retry.focus();
    await page.keyboard.press("Enter");
    try {
      await expect(announcement).toHaveText("Reading the setup status");
      await setup.screenshot({ path: info.outputPath("retry-pending.png") });
    } finally {
      release();
    }
    await expect(announcement).toHaveText("Audio tools are missing.");
    await expect(retry).toBeFocused();
    expect(await original?.evaluate((node) => node.isConnected)).toBe(true);
    await setup.screenshot({ path: info.outputPath("retry-result.png") });
  });
}
