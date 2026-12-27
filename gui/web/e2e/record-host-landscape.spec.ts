import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectReadingSurfaceAxeClean } from "./axe";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import { ensureHostRecordCommand, joinAsGuest, roomPill } from "./recordRoom";
import { inRoom, LAPTOP, phoneAt } from "./recordRoomPages";
import { setTheme } from "./theme";

/**
 * #4660: the host Record room on a short landscape phone. The phone shell holds
 * a landscape room (a 2x3 rail on the right edge, one header row, four tiles in
 * one row, the Comments peek under them); the frame folds its tab bar into the
 * header on Record when the room does not fit, so nothing covers the rail.
 */

test.use({ launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] } });

type Phase = "idle" | "live" | "paused";
type Room = Parameters<Parameters<typeof inRoom>[2]>[0];

const room = (page: Page) => page.locator(".sys-room-view[data-embedded]");
const dock = (page: Page) => page.locator(".sys-room-view-dock");
const peek = (page: Page) => page.locator(".sys-room-view-peek");
const sheet = (page: Page) => page.getByRole("dialog", { name: /^Comments/ });
const slot = (page: Page, name: string) =>
  dock(page).locator(`[data-slot="${name}"]`);

// A tile of four in one row this short must still read as a person.
const MIN_TILE_HEIGHT = 96;

type Rect = { left: number; top: number; right: number; bottom: number };

async function rectOf(locator: Locator): Promise<Rect> {
  return locator.evaluate((el) => {
    const r = el.getBoundingClientRect();
    return { left: r.left, top: r.top, right: r.right, bottom: r.bottom };
  });
}

/** Whether the element is what the browser finds at its own centre. */
async function hitsItself(locator: Locator): Promise<boolean> {
  return locator.evaluate((el) => {
    const r = el.getBoundingClientRect();
    const hit = document.elementFromPoint(
      r.left + r.width / 2,
      r.top + r.height / 2,
    );
    return hit !== null && (hit === el || el.contains(hit));
  });
}

/**
 * Forces the pan the way `useViewportPan` publishes it (the attribute plus the
 * two vars on <html>), with no resize, so only the real shell reacts.
 */
async function forcePan(page: Page, top: number | null) {
  await page.evaluate((value) => {
    const root = document.documentElement;
    if (value === null) {
      delete root.dataset.viewportPan;
      root.style.removeProperty("--viewport-pan-top");
      root.style.removeProperty("--viewport-pan-height");
      return;
    }
    root.dataset.viewportPan = "";
    root.style.setProperty("--viewport-pan-top", `${value}px`);
    root.style.setProperty("--viewport-pan-height", `${innerHeight - value}px`);
  }, top);
  await page.evaluate(
    () =>
      new Promise<void>((done) =>
        requestAnimationFrame(() => requestAnimationFrame(() => done())),
      ),
  );
}

/** The Comments sheet starts at the room header's foot and End room stays a tap away. */
async function expectSheetUnderHeader(page: Page, label: string) {
  await expect
    .poll(
      async () => {
        const top = (await rectOf(page.locator(".bottom-sheet-root"))).top;
        const foot = (await rectOf(page.locator(".sys-room-view-header")))
          .bottom;
        return Math.abs(top - foot) <= 1
          ? "flush"
          : `sheet ${top} header ${foot}`;
      },
      { message: `${label}: sheet top meets the room header foot` },
    )
    .toBe("flush");
  expect(
    await hitsItself(page.getByRole("button", { name: "End room" })),
    `${label}: End room is what a tap reaches`,
  ).toBe(true);
}

async function expectNoDocumentScroll(page: Page) {
  const scroll = await page.evaluate(() => {
    const root = document.documentElement;
    return {
      x: root.scrollWidth - innerWidth,
      y: root.scrollHeight - innerHeight,
    };
  });
  expect(scroll.x, "no horizontal scroll").toBeLessThanOrEqual(0);
  expect(scroll.y, "no vertical scroll").toBeLessThanOrEqual(0);
}

async function expectHits(targets: Record<string, Locator>) {
  for (const [name, target] of Object.entries(targets)) {
    await expect(target, name).toBeVisible();
    expect(await hitsItself(target), `${name} is what a tap reaches`).toBe(
      true,
    );
  }
}

function controls(page: Page, phase: Phase): Record<string, Locator> {
  const all: Record<string, Locator> = {
    Mute: slot(page, "mute"),
    More: slot(page, "more"),
    "Record disc": dock(page).locator(".sys-record-btn"),
    "End room": page.getByRole("button", { name: "End room" }),
    "Comments peek": peek(page).locator(".sys-room-view-peek-label"),
  };
  if (phase !== "idle") {
    all.Comment = slot(page, "comment");
    all[phase === "live" ? "Pause" : "Stop"] = slot(
      page,
      phase === "live" ? "pause" : "stop",
    );
  }
  return all;
}

async function expectFourTiles(page: Page, rail: Rect) {
  const peekBox = await rectOf(peek(page));
  const tiles = page.locator(".sys-room-tile");
  expect(await tiles.count()).toBe(4);
  const tops = new Set<number>();
  for (let i = 0; i < 4; i += 1) {
    const tile = tiles.nth(i);
    const box = await rectOf(tile);
    tops.add(Math.round(box.top));
    expect(box.bottom - box.top, `tile ${i} height`).toBeGreaterThanOrEqual(
      MIN_TILE_HEIGHT,
    );
    expect(box.bottom, `tile ${i} stays above the peek`).toBeLessThanOrEqual(
      peekBox.top + 0.5,
    );
    expect(box.right, `tile ${i} stays left of the rail`).toBeLessThanOrEqual(
      rail.left + 0.5,
    );
    expect(
      await tile.evaluate((el) => {
        const r = el.getBoundingClientRect();
        const hit = document.elementFromPoint(
          r.left + r.width / 2,
          r.top + r.height / 2,
        );
        return hit?.closest(".sys-room-tile") === el;
      }),
      `tile ${i} is not covered`,
    ).toBe(true);
  }
  expect(tops.size, "the four tiles share one row").toBe(1);
}

/** The landscape room: folded frame, one row of tiles, a rail that nothing covers. */
async function expectLandscapeRoom(page: Page, phase: Phase) {
  const view = room(page);
  await expect(view).toHaveAttribute("data-width", "phone-landscape");
  await expect(page.locator("html")).toHaveAttribute("data-frame-short", "");
  await expect(page.locator(".stage-frame-tabs")).toBeHidden();
  await expectNoDocumentScroll(page);
  await expectHits(controls(page, phase));
  await expect(page.getByRole("button", { name: /^Comments/ })).toHaveCount(1);

  const viewport = page.viewportSize() as { width: number; height: number };
  const rail = await rectOf(dock(page));
  const frame = await rectOf(view);
  expect(
    Math.abs(rail.bottom - viewport.height),
    "the rail rests on the foot",
  ).toBeLessThanOrEqual(1);
  expect(rail.top).toBeCloseTo(frame.top, 0);
  expect(rail.right).toBeLessThanOrEqual(viewport.width + 0.5);
  const header = await rectOf(page.locator(".sys-room-view-header"));
  // With no session target chip the header is one row (the old pin). With a chip
  // the name keeps its floor and the pill and End room may wrap to a second row (#4660).
  const hasChip =
    (await page
      .locator(
        ".sys-room-view-header .sys-target-trigger, .sys-room-view-header .sys-target-chip--locked",
      )
      .count()) > 0;
  expect(
    header.bottom - header.top,
    hasChip ? "at most two header rows" : "one header row",
  ).toBeLessThanOrEqual(hasChip ? 80 : 48);
  expect(header.right, "the header stays left of the rail").toBeLessThanOrEqual(
    rail.left + 0.5,
  );

  // Tab order is row by row: Mute then Comment, Record, Pause or Stop, then More.
  const more = await rectOf(slot(page, "more"));
  const mute = await rectOf(slot(page, "mute"));
  expect(more.top).toBeGreaterThan(mute.top);
  expect(more.left).toBeGreaterThanOrEqual(rail.left);
  expect(mute.right).toBeLessThanOrEqual(rail.right);
  for (const name of ["more", "mute", "comment", "pause", "stop"]) {
    const target = slot(page, name);
    if ((await target.count()) === 0) continue;
    const box = await rectOf(target);
    expect(box.top, `${name} inside the rail`).toBeGreaterThanOrEqual(rail.top);
    expect(box.bottom, `${name} inside the rail`).toBeLessThanOrEqual(
      rail.bottom,
    );
  }
  await expectFourTiles(page, rail);
}

/** With nothing visible to say during a take, the notices strip takes no height. */
async function expectNoNoticeStrip(page: Page) {
  const strip = page.locator(".stage-host-record-notices");
  await expect.poll(async () => (await strip.boundingBox())?.height).toBe(0);
}

async function expectNoSheetState(page: Page) {
  expect(
    await page.evaluate(() => {
      const root = document.documentElement;
      return {
        mode: root.getAttribute("data-room-sheet"),
        bottom: root.style.getPropertyValue("--room-sheet-bottom"),
        end: root.style.getPropertyValue("--room-sheet-end"),
        floor: root.style.getPropertyValue("--room-sheet-floor"),
      };
    }),
  ).toEqual({ mode: null, bottom: "", end: "", floor: "" });
}

async function openPeek(page: Page) {
  await expect(peek(page)).toHaveAttribute("aria-expanded", "false");
  await peek(page).tap();
  await expect(sheet(page)).toBeVisible();
}

async function closeSheet(page: Page) {
  await sheet(page).getByRole("button", { name: "Close" }).tap();
  await expect(sheet(page)).toHaveCount(0);
}

async function expectSheetOnRail(page: Page) {
  await expect
    .poll(() =>
      page.evaluate(() =>
        document.documentElement.getAttribute("data-room-sheet"),
      ),
    )
    .toBe("end");
  const tokens = await page.evaluate(() => {
    const root = document.documentElement;
    return {
      bottom: root.style.getPropertyValue("--room-sheet-bottom"),
      floor: root.style.getPropertyValue("--room-sheet-floor"),
    };
  });
  expect(tokens.bottom, "end mode sets no bottom inset").toBe("");
  const rail = await rectOf(dock(page));
  const viewport = page.viewportSize() as { width: number; height: number };
  expect(Number.parseFloat(tokens.floor)).toBeCloseTo(
    viewport.height - rail.bottom,
    0,
  );
  // The panel rises into place, so read it once it rests.
  await expect
    .poll(
      async () => {
        const panel = await rectOf(sheet(page));
        return [
          Math.abs(panel.right - rail.left) <= 1,
          Math.abs(panel.bottom - rail.bottom) <= 1,
        ];
      },
      { message: "the panel meets the rail and rests on its foot" },
    )
    .toEqual([true, true]);
}

async function joinRoom({ host, guest, room: record, projectPath }: Room) {
  await joinAsGuest(guest, record.guest.token, "Ava");
  await expect(peek(host)).toBeVisible();
  await expect(host.locator(".sys-room-tile").first()).toBeVisible();
  return (command: string, state: string) =>
    ensureHostRecordCommand(host, projectPath, command, state);
}

for (const [width, height] of [
  [568, 320],
  [700, 320],
] as const) {
  test.describe(`${width}x${height} host phone`, () => {
    test("every phase keeps the rail, tiles and peek clear of the tab bar", async ({
      browser,
    }) => {
      test.slow();
      await inRoom(
        browser,
        { host: phoneAt(width, height), guest: LAPTOP },
        async (ctx) => {
          const { host } = ctx;
          const command = await joinRoom(ctx);
          await expectLandscapeRoom(host, "idle");
          await command("Start", "recording");
          await expect(roomPill(host)).toContainText("Take 1");
          await expectLandscapeRoom(host, "live");
          await expectNoNoticeStrip(host);
          await command("Pause", "paused");
          await expect(roomPill(host)).toContainText("Paused");
          await expectLandscapeRoom(host, "paused");
          await expectNoNoticeStrip(host);
          await command("Resume", "recording");
          await expectLandscapeRoom(host, "live");
          await command("Stop", "stopped");
          await expect(roomPill(host)).toHaveText(/Saving|Saved/);
          await expectLandscapeRoom(host, "idle");
          await expect(roomPill(host)).toHaveText("Saved");
          await expectLandscapeRoom(host, "idle");
        },
      );
    });

    test("the Comments sheet starts closed, the peek opens it on the rail and Stop asks inside the room", async ({
      browser,
    }) => {
      test.slow();
      await inRoom(
        browser,
        { host: phoneAt(width, height), guest: LAPTOP },
        async (ctx) => {
          const { host } = ctx;
          const command = await joinRoom(ctx);
          await command("Start", "recording");
          await expectLandscapeRoom(host, "live");
          await expect(peek(host)).toHaveAttribute("aria-expanded", "false");
          await expect(sheet(host)).toHaveCount(0);
          await expectNoSheetState(host);

          await openPeek(host);
          await expectSheetOnRail(host);
          // The open sheet covers the peek, which is its own door; the rail stays a tap away.
          const { "Comments peek": _peek, ...railControls } = controls(
            host,
            "live",
          );
          await expectHits(railControls);
          await closeSheet(host);
          await expectNoSheetState(host);

          const disc = dock(host).locator(".sys-record-btn");
          await disc.focus();
          await host.keyboard.press("Enter");
          const confirm = host.locator(".sys-record-confirm");
          await expect(confirm).toBeVisible();
          const box = await rectOf(confirm);
          const viewport = host.viewportSize() as {
            width: number;
            height: number;
          };
          expect(box.left).toBeGreaterThanOrEqual(0);
          expect(box.top).toBeGreaterThanOrEqual(0);
          expect(box.right).toBeLessThanOrEqual(viewport.width);
          expect(box.bottom).toBeLessThanOrEqual(viewport.height);
          await confirm.getByRole("button", { name: "Keep recording" }).tap();
          await expect(confirm).toBeHidden();
        },
      );
    });

    test("a clipped tile says how often in words, and shows the word on a wide tile", async ({
      browser,
    }) => {
      test.slow();
      await inRoom(
        browser,
        { host: phoneAt(width, height), guest: LAPTOP },
        async (ctx) => {
          const { host, guest } = ctx;
          const command = await joinRoom(ctx);
          await command("Start", "recording");
          const badge = host.locator(".sys-room-clip").first();
          await expect(badge).toBeVisible();
          const narrow = await badge.evaluate((el) => ({
            text: (el as HTMLElement).innerText.trim(),
            hidden: el.getAttribute("aria-hidden"),
            tile: el.closest(".sys-room-tile")?.getAttribute("aria-label"),
            width: el.closest(".sys-room-tile")?.getBoundingClientRect().width,
          }));
          expect(narrow.width).toBeLessThan(144);
          expect(narrow.text, "a narrow tile keeps the numeral").toMatch(
            /^\d+$/,
          );
          expect(narrow.hidden).toBe("true");
          expect(narrow.tile).toMatch(/clipped \d+ times?/);
          await expect(guest.locator(".sys-room-clip").first()).toBeVisible();
          const wide = await guest
            .locator(".sys-room-clip")
            .first()
            .evaluate((el) => (el as HTMLElement).innerText.trim());
          expect(wide, "a wide tile reads Clipped N").toMatch(/^Clipped \d+$/);
        },
      );
    });
  });
}

test.describe("667x375 host phone", () => {
  test("the frame keeps its tab bar and the rail clears it", async ({
    browser,
  }) => {
    test.slow();
    await inRoom(
      browser,
      { host: phoneAt(667, 375), guest: LAPTOP },
      async (ctx) => {
        const { host } = ctx;
        const command = await joinRoom(ctx);
        for (const phase of ["idle", "live", "paused"] as const) {
          if (phase === "live") await command("Start", "recording");
          if (phase === "paused") await command("Pause", "paused");
          await expect(room(host)).toHaveAttribute(
            "data-width",
            "phone-landscape",
          );
          await expect(host.locator("html")).not.toHaveAttribute(
            "data-frame-short",
            "",
          );
          const tabs = host.locator(".stage-frame-tabs");
          await expect(tabs).toBeVisible();
          const bar = await rectOf(tabs);
          const rail = await rectOf(dock(host));
          expect(
            rail.bottom,
            "the rail ends above the tab bar",
          ).toBeLessThanOrEqual(bar.top + 0.5);
          await expectNoDocumentScroll(host);
          await expectHits({ ...controls(host, phase), "Tab bar": tabs });
          await expectFourTiles(host, rail);
        }
      },
    );
  });
});

for (const [width, height] of [
  [667, 375],
  [568, 320],
] as const) {
  test(`${width}x${height} host phone: the Comments sheet follows a Safari pan in the real shell`, async ({
    browser,
  }) => {
    test.slow();
    await inRoom(
      browser,
      { host: phoneAt(width, height), guest: LAPTOP },
      async (ctx) => {
        const { host } = ctx;
        const command = await joinRoom(ctx);
        await command("Start", "recording");
        await openPeek(host);
        await expectSheetOnRail(host);
        await expectSheetUnderHeader(host, "pan 0");
        for (const pan of [50, 83]) {
          await forcePan(host, pan);
          await expectSheetUnderHeader(host, `pan ${pan}`);
        }
        await forcePan(host, null);
        await expectSheetUnderHeader(host, "pan cleared");
        await forcePan(host, 83);
        await closeSheet(host);
        await openPeek(host);
        await expectSheetUnderHeader(host, "reopened under pan 83");
      },
    );
  });
}

test.describe("rotation", () => {
  test("568x320 to 320x568 and back keeps the take and moves the fold and the sheet tokens with it", async ({
    browser,
  }) => {
    test.slow();
    await inRoom(
      browser,
      { host: phoneAt(568, 320), guest: LAPTOP },
      async (ctx) => {
        const { host } = ctx;
        const command = await joinRoom(ctx);
        await command("Start", "recording");
        const width = () => room(host).getAttribute("data-width");
        const folded = () =>
          host.evaluate(() => "frameShort" in document.documentElement.dataset);
        await expectLandscapeRoom(host, "live");

        await host.setViewportSize({ width: 320, height: 568 });
        await expect.poll(width).toBe("phone");
        await expect.poll(folded).toBe(false);
        await expectNoSheetState(host);
        await openPeek(host);
        await expect
          .poll(() =>
            host.evaluate(() => ({
              mode: document.documentElement.getAttribute("data-room-sheet"),
              floor:
                document.documentElement.style.getPropertyValue(
                  "--room-sheet-floor",
                ),
            })),
          )
          .toEqual({ mode: "bottom", floor: "" });

        await host.setViewportSize({ width: 568, height: 320 });
        await expect.poll(width).toBe("phone-landscape");
        await expect(sheet(host)).toBeVisible();
        await expectSheetOnRail(host);
        await closeSheet(host);
        await expect.poll(folded).toBe(true);
        await expectLandscapeRoom(host, "live");
        await expect(roomPill(host)).toContainText("Take 1");
      },
    );
  });
});

for (const theme of ["light", "dark"] as const) {
  test(`568x320 ${theme}: axe clean in the saved phase`, async ({
    browser,
  }) => {
    test.slow();
    await inRoom(
      browser,
      {
        host: { ...phoneAt(568, 320), reducedMotion: "reduce" },
        guest: LAPTOP,
      },
      async (ctx) => {
        const { host } = ctx;
        const command = await joinRoom(ctx);
        await command("Start", "recording");
        await expect(roomPill(host)).toContainText(/0:0[2-9]/);
        await command("Stop", "stopped");
        await expect(roomPill(host)).toHaveText("Saved", { timeout: 45_000 });
        await setTheme(host, theme);
        await expectLandscapeRoom(host, "idle");
        await expectReadingSurfaceAxeClean(host);
      },
    );
  });
}
