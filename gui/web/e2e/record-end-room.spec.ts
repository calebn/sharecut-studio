import {
  type Browser,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import { hostList } from "./guestLink";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import { LAPTOP, LIVE_PILL, withLiveTake } from "./recordLiveTake";
import {
  createRecordRoom,
  ensureHostRecordCommand,
  joinAsGuest,
  joinAsProducer,
  markSharecutE2e,
  recordParticipantId,
  roomPill,
  roomTile,
  stopHostTake,
  waitForTakeLanded,
} from "./recordRoom";
import { inRoom, phoneAt } from "./recordRoomPages";
import { withShareableProject } from "./shareableProject";
import { settleSheet } from "./sheetSettle";
import { goToStage, openProject, openProjectDialog } from "./stageNav";
import { withAppearance } from "./theme";
import { withBrowserPages } from "./twoBrowserPages";

test.use({
  launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] },
});

const TOUCH_MIN = 43.99;
const toast = (page: Page) => page.locator(".ui-toast-region--app .ui-toast");

async function liveRooms(page: Page, projectPath: string) {
  return (await hostList(page, projectPath))
    .filter((row) => row.usable)
    .map((row) => row.session_id);
}

/** One entry per live room: a room has a guest and a producer link. */
async function distinctRooms(page: Page, projectPath: string) {
  return [...new Set(await liveRooms(page, projectPath))];
}

function headerEnd(host: Page): Locator {
  return host
    .locator(".sys-room-view-header--embedded")
    .getByRole("button", { name: "End room", exact: true });
}

async function answerEnd(host: Page, title: string) {
  const dialog = host.getByRole("dialog", { name: title });
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText("Recording stops and saves.");
  await dialog.getByRole("button", { name: "End room", exact: true }).click();
}

/** The take's rows on the host's upload status, as the server reports them now. */
async function takeRows(host: Page, projectPath: string) {
  const res = await host.request.get("/api/record/upload", {
    params: { path: projectPath },
  });
  const body = (await res.json()) as {
    segments?: Array<{ take_index?: number; landed?: boolean }>;
  };
  return (body.segments ?? []).filter((row) => row.take_index === 0);
}

test.describe("End room from the Record header", () => {
  test("an idle empty room ends on one tap, and Undo brings it back", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [LAPTOP], async ([host]) => {
        await markSharecutE2e(host!);
        await openProject(host!, projectPath, { query: "&e2e=1" });
        const room = await createRecordRoom(host!, projectPath);
        await goToStage(host!, "record");
        await headerEnd(host!).click();
        await expect(toast(host!)).toContainText("Room ended.");
        expect(await liveRooms(host!, projectPath)).toEqual([]);
        await expect(host!.getByText("No record room yet")).toBeVisible();
        await toast(host!).getByRole("button", { name: "Undo" }).click();
        await expect(toast(host!)).toContainText("Room restored.");
        expect(await liveRooms(host!, projectPath)).toContain(room.session_id);
        await expect(headerEnd(host!)).toBeEnabled();
        await headerEnd(host!).click();
        await expect(toast(host!)).toContainText("Room ended.");
        expect(await liveRooms(host!, projectPath)).toEqual([]);
      });
    });
  });

  test("a guest in the lobby makes End room ask, Keep keeps, Escape keeps", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [LAPTOP, LAPTOP],
        async ([host, guest]) => {
          await markSharecutE2e(host!);
          await openProject(host!, projectPath, { query: "&e2e=1" });
          const room = await createRecordRoom(host!, projectPath);
          await goToStage(host!, "record");
          await markSharecutE2e(guest!);
          await joinAsGuest(guest!, room.guest.token, "Ava");
          await recordParticipantId(host!, projectPath, "Ava");

          const dialog = host!.getByRole("dialog", {
            name: "End room for 1 guest?",
          });
          await headerEnd(host!).click();
          await expect(dialog).toBeVisible();
          await expect(dialog).toContainText("Everyone in it is sent out.");
          await dialog.getByRole("button", { name: "Keep room" }).click();
          await expect(dialog).toBeHidden();
          await expect(headerEnd(host!)).toBeEnabled();
          expect(await liveRooms(host!, projectPath)).toContain(
            room.session_id,
          );

          await headerEnd(host!).click();
          await expect(dialog).toBeVisible();
          await host!.keyboard.press("Escape");
          await expect(dialog).toBeHidden();
          expect(await liveRooms(host!, projectPath)).toContain(
            room.session_id,
          );

          await headerEnd(host!).click();
          await dialog
            .getByRole("button", { name: "End room", exact: true })
            .click();
          await expect(toast(host!)).toContainText("Room ended.");
          expect(await liveRooms(host!, projectPath)).toEqual([]);
        },
      );
    });
  });

  for (const { cell, theme, reducedMotion } of withAppearance([
    { name: "phone", peer: phoneAt(360, 740) },
    { name: "laptop", peer: LAPTOP },
  ])) {
    test(`a connected producer sees the ended cover on ${cell.name}`, async ({
      browser,
    }, info) => {
      await withShareableProject(async (projectPath) => {
        await withBrowserPages(
          browser,
          [
            LAPTOP,
            {
              ...cell.peer,
              colorScheme: theme,
              reducedMotion: reducedMotion ? "reduce" : "no-preference",
            },
          ],
          async ([host, producer]) => {
            await markSharecutE2e(host!);
            await openProject(host!, projectPath, { query: "&e2e=1" });
            const room = await createRecordRoom(host!, projectPath);
            await goToStage(host!, "record");
            await joinAsProducer(producer!, room.producer.token, "Ari");
            await recordParticipantId(host!, projectPath, "Ari");

            await headerEnd(host!).click();
            const dialog = host!.getByRole("dialog", {
              name: "End room?",
              exact: true,
            });
            await dialog
              .getByRole("button", { name: "End room", exact: true })
              .click();
            await expect(toast(host!)).toContainText("Room ended.");

            await expect(
              producer!.getByRole("heading", {
                level: 1,
                name: "This session has ended",
              }),
            ).toBeVisible();
            await expect(
              producer!.getByRole("button", { name: "Save my recording" }),
            ).toHaveCount(0);
            await producer!.screenshot({
              path: info.outputPath("producer-ended-cover.png"),
            });
          },
        );
      });
    });
  }

  test("a live take is stopped and landed before the room is revoked, and a failed revoke retries in one tap", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withLiveTake(browser, LAPTOP, async ({ host, projectPath, room }) => {
      const landedAtRevoke: boolean[][] = [];
      let failNext = true;
      await host.route("**/api/shares/rooms/*/revoke", async (route) => {
        const rows = await takeRows(host, projectPath);
        landedAtRevoke.push(rows.map((row) => row.landed === true));
        if (failNext) {
          failNext = false;
          await route.fulfill({
            status: 500,
            contentType: "application/json",
            body: JSON.stringify({ detail: "Server unavailable" }),
          });
          return;
        }
        await route.continue();
      });
      await headerEnd(host).click();
      await answerEnd(host, "End room for 1 guest?");
      await expect(host.getByText("Couldn't end the room.")).toBeVisible();
      expect(await liveRooms(host, projectPath)).toContain(room.session_id);
      expect(landedAtRevoke).toHaveLength(1);
      expect(landedAtRevoke[0]!.length).toBeGreaterThan(0);
      expect(landedAtRevoke[0]!.every(Boolean)).toBe(true);

      // One tap: no dialog, no second stop.
      await headerEnd(host).click();
      await expect(toast(host)).toContainText("Room ended.");
      expect(await liveRooms(host, projectPath)).toEqual([]);
      expect(landedAtRevoke).toHaveLength(2);
      expect(landedAtRevoke[1]!.every(Boolean)).toBe(true);
    });
  });

  test("End room describes missing audio and possible recovery after a guest leaves", async ({
    browser,
  }) => {
    test.setTimeout(180_000);
    await withLiveTake(
      browser,
      LAPTOP,
      async ({ host, guest, projectPath, room }) => {
        await guest.route(
          new RegExp(`/api/rec/${room.guest.token}/upload`),
          (route) => route.abort("failed"),
        );
        await ensureHostRecordCommand(host, projectPath, "Stop", "stopped");
        await guest.close();
        // A closed page is held as Reconnecting… for 30 s; only Leave reads Left at once.
        await expect(roomTile(host, "Ava")).toContainText(/Reconnecting/);
        await expect(roomTile(host, "Ava")).toHaveAttribute(
          "data-presence",
          "lost",
        );
        await expect(roomTile(host, "Ava")).toContainText(/Left/, {
          timeout: 45_000,
        });

        await headerEnd(host).click();
        const dialog = host.getByRole("dialog", {
          name: "End room with Ava's audio still missing?",
        });
        await expect(dialog).toBeVisible({ timeout: 60_000 });
        await expect(dialog).toContainText(
          "Studio hasn't received all of Ava's audio yet. They may still have a local copy to send later using a recovery link.",
        );
        await expect(
          dialog.getByRole("button", {
            name: "End room with audio still missing",
            exact: true,
          }),
        ).toBeVisible();
        await dialog.getByRole("button", { name: "Keep room" }).click();
        await expect(dialog).toBeHidden();
        expect(await distinctRooms(host, projectPath)).toEqual([
          room.session_id,
        ]);
      },
    );
  });

  test("Create record links is held while a take is live with a guest, then creates after the guest leaves and the take has saved, which revokes the old room", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withLiveTake(
      browser,
      LAPTOP,
      async ({ host, guest, projectPath, room, roomDlg }) => {
        let created = 0;
        await host.route("**/api/shares/record", async (route) => {
          if (route.request().method() === "POST") created += 1;
          await route.continue();
        });
        await openProjectDialog(host, "share");
        const sheet = host.getByRole("dialog", { name: "Invite" });
        await expect(sheet).toBeVisible();
        const create = sheet.getByRole("button", {
          name: "Create record links",
        });
        await expect(create).toBeDisabled();
        await expect(sheet).toContainText(
          "A take is running. Stop it, then use End room in the Record header before creating new links.",
        );
        // The disabled attribute stops this click before any handler runs; it
        // proves the attribute only. The click-time guard is in the unit tests.
        await create.click({ force: true });
        await expect(create).toBeDisabled();
        expect(created).toBe(0);
        expect(await distinctRooms(host, projectPath)).toEqual([
          room.session_id,
        ]);
        await expect(roomPill(guest)).toHaveText(LIVE_PILL);
        await host.keyboard.press("Escape");
        await expect(sheet).toBeHidden();

        await stopHostTake(host, roomDlg, projectPath);
        await waitForTakeLanded(host, projectPath);
        const rows = await takeRows(host, projectPath);
        expect(rows.length).toBeGreaterThan(0);
        expect(rows.every((row) => row.landed === true)).toBe(true);

        // A guest is still in the room, so it is still held.
        await openProjectDialog(host, "share");
        await expect(sheet).toBeVisible();
        await expect(create).toBeDisabled();
        await expect(sheet).toContainText("Someone is in this room.");
        expect(created).toBe(0);
        await host.keyboard.press("Escape");
        await expect(sheet).toBeHidden();

        // The guest leaves. The button opens as soon as nobody is in the room,
        // but a click checks the server's room afresh and holds (saying why in
        // the sheet) while anything is still saving, so click until the real
        // condition, the room saved with nobody in it, lets the POST through.
        await guest.close();
        await openProjectDialog(host, "share");
        await expect(sheet).toBeVisible();
        await expect
          .poll(
            async () => {
              if (created === 0 && (await create.isEnabled())) {
                await create.click();
              }
              return created;
            },
            { timeout: 60_000, intervals: [1_000, 2_000] },
          )
          .toBe(1);
        await expect
          .poll(async () => (await distinctRooms(host, projectPath)).length)
          .toBe(1);
        expect(await distinctRooms(host, projectPath)).not.toContain(
          room.session_id,
        );
        expect((await takeRows(host, projectPath)).every((r) => r.landed)).toBe(
          true,
        );
      },
    );
  });

  test("a refused stop keeps the room and the take, says why, and ends nothing", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withLiveTake(browser, LAPTOP, async ({ host, projectPath, room }) => {
      let revoked = false;
      await host.route("**/api/shares/rooms/*/revoke", async (route) => {
        revoked = true;
        await route.continue();
      });
      await host.route("**/api/record/command", async (route) => {
        const sent = route.request().postData() ?? "";
        if (sent.includes('"command_type":"Stop"')) {
          await route.fulfill({
            status: 500,
            contentType: "application/json",
            body: JSON.stringify({ detail: "Stop failed" }),
          });
          return;
        }
        await route.continue();
      });
      await headerEnd(host).click();
      await answerEnd(host, "End room for 1 guest?");
      await expect(
        host.getByText(/Couldn't stop the take\. The room is still open\./),
      ).toBeVisible();
      await expect(headerEnd(host)).toBeEnabled();
      expect(revoked).toBe(false);
      expect(await liveRooms(host, projectPath)).toContain(room.session_id);
      await expect(
        host.getByRole("button", { name: "Stop take", exact: true }),
      ).toBeVisible();
    });
  });

  for (const size of [
    { width: 320, height: 568 },
    { width: 360, height: 640 },
  ]) {
    test(`at ${size.width} px End room has its own 44 px row and nothing overflows`, async ({
      browser,
    }: {
      browser: Browser;
    }) => {
      await withShareableProject(async (projectPath) => {
        await withBrowserPages(browser, [LAPTOP], async ([host]) => {
          await markSharecutE2e(host!);
          await openProject(host!, projectPath, { query: "&e2e=1" });
          await createRecordRoom(host!, projectPath);
          await goToStage(host!, "record");
          await host!.setViewportSize(size);
          // The header lays End room out by the room's data-width, which follows
          // the viewport one render after the resize (#4851). Measure only once
          // the phone layout is in, or End room's box is the desktop one.
          await expect(
            host!.locator(".sys-room-view[data-embedded]"),
          ).toHaveAttribute("data-width", "phone");
          const end = headerEnd(host!);
          await expect(end).toBeVisible();
          // Measure End room and its header siblings in one synchronous browser
          // layout read inside expect.poll so a React reflow at 360 px cannot
          // split pre-reflow and post-reflow boxes (#5440).
          const measureLayout = () =>
            end.evaluate(
              (button, { width, minTouch }) => {
                const box = button.getBoundingClientRect();
                const overlaps = [
                  ".sys-room-view-session",
                  ".sys-room-view-header--embedded .sys-pill",
                ].filter((selector) => {
                  const el = document.querySelector(selector);
                  if (!el) return false;
                  const other = el.getBoundingClientRect();
                  const apart =
                    box.top >= other.bottom ||
                    other.top >= box.bottom ||
                    box.left >= other.right ||
                    other.left >= box.right;
                  return !apart;
                });
                const overflow =
                  document.documentElement.scrollWidth -
                  document.documentElement.clientWidth;
                return {
                  heightOk: box.height >= minTouch,
                  withinWidth: box.left >= 0 && box.right <= width,
                  overflowOk: overflow <= 0,
                  overlaps,
                  height: box.height,
                  left: box.left,
                  right: box.right,
                  overflow,
                };
              },
              { width: size.width, minTouch: TOUCH_MIN },
            );
          await expect.poll(measureLayout).toMatchObject({
            heightOk: true,
            withinWidth: true,
            overflowOk: true,
            overlaps: [],
          });
        });
      });
    });
  }
  const hitsSelf = (target: Locator) =>
    target.evaluate((button) => {
      const r = button.getBoundingClientRect();
      const hit = document.elementFromPoint(
        r.left + r.width / 2,
        r.top + r.height / 2,
      );
      return hit !== null && button.contains(hit);
    });
  const hitsEndRoom = (host: Page) =>
    headerEnd(host).evaluate((button) => {
      const r = button.getBoundingClientRect();
      const hit = document.elementFromPoint(
        r.left + r.width / 2,
        r.top + r.height / 2,
      );
      return hit !== null && button.contains(hit);
    });

  for (const size of [
    { width: 667, height: 375 },
    { width: 568, height: 320 },
    { width: 700, height: 320 },
    { width: 375, height: 667 },
    { width: 360, height: 640 },
    { width: 320, height: 568 },
    { width: 844, height: 390 },
  ]) {
    test(`End room is reachable at ${size.width}x${size.height}${size.width >= 800 ? " (tablet control)" : ""} with an idle room`, async ({
      browser,
    }: {
      browser: Browser;
    }) => {
      await withShareableProject(async (projectPath) => {
        await withBrowserPages(browser, [LAPTOP], async ([host]) => {
          await markSharecutE2e(host!);
          await openProject(host!, projectPath, { query: "&e2e=1" });
          await createRecordRoom(host!, projectPath);
          await goToStage(host!, "record");
          await host!.setViewportSize(size);
          await expect(headerEnd(host!)).toBeVisible();
          await expect.poll(() => hitsEndRoom(host!)).toBe(true);
        });
      });
    });
  }

  // End room is the way out of the room, so it stays a tap away with the sheet
  // open: on a landscape phone the sheet rests on the rail column beside it, on a
  // short portrait phone it opens below the header.
  for (const size of [
    { width: 667, height: 375 },
    { width: 360, height: 480 },
  ]) {
    test(`${size.width}x${size.height}: End room stays tappable with the Comments sheet open`, async ({
      browser,
    }: {
      browser: Browser;
    }) => {
      await withShareableProject(async (projectPath) => {
        await withBrowserPages(browser, [LAPTOP], async ([host]) => {
          await markSharecutE2e(host!);
          await openProject(host!, projectPath, { query: "&e2e=1" });
          await createRecordRoom(host!, projectPath);
          await goToStage(host!, "record");
          await host!.setViewportSize(size);
          await expect(headerEnd(host!)).toBeVisible();
          await expect.poll(() => hitsEndRoom(host!)).toBe(true);
          await host!.locator(".sys-room-view-peek").click();
          const sheet = host!.getByRole("dialog", {
            name: "Comments and takes",
          });
          await expect(sheet).toBeVisible();
          await expect.poll(() => hitsEndRoom(host!)).toBe(true);
          // At the full detent the sheet fills its slot, which starts under the room's header.
          await sheet
            .getByRole("button", { name: /^Expand to full height/i })
            .click();
          await expect(
            sheet.getByRole("button", { name: /^Collapse to / }),
          ).toBeVisible();
          await expect.poll(() => hitsEndRoom(host!)).toBe(true);
          await sheet.getByRole("button", { name: "Close" }).click();
          await expect(sheet).toHaveCount(0);
          await expect.poll(() => hitsEndRoom(host!)).toBe(true);
        });
      });
    });
  }
  /** Edges of the room and of every control in the open Comments sheet. */
  const sheetEdges = (host: Page) =>
    host.evaluate(() => {
      const box = (element: Element | null) => {
        const r = element!.getBoundingClientRect();
        return { top: r.top, bottom: r.bottom };
      };
      const panel = document.querySelector(".bottom-sheet.sys-room-comments")!;
      const button = (label: string) =>
        [...panel.querySelectorAll("button")].find(
          (b) => b.getAttribute("aria-label") === label,
        ) ?? null;
      return {
        headerFoot: box(document.querySelector(".sys-room-view-header")).bottom,
        dockTop: box(document.querySelector(".sys-room-view-dock")).top,
        topVar:
          document.documentElement.style.getPropertyValue("--room-sheet-top"),
        panel: box(panel),
        panelX: {
          left: panel.getBoundingClientRect().left,
          right: panel.getBoundingClientRect().right,
        },
        dockLeft: document
          .querySelector(".sys-room-view-dock")!
          .getBoundingClientRect().left,
        header: box(panel.querySelector(".bottom-sheet-header")),
        close: box(button("Close")),
        body: box(panel.querySelector(".bottom-sheet-body")),
        firstTab: box(panel.querySelector(".sys-room-view-tabs button")),
      };
    });

  /** The host's live phase at a phone size with the Comments sheet open. */
  async function inLiveSheet(
    browser: Browser,
    size: readonly [number, number],
    percent: number,
    run: (ctx: { host: Page; sheet: Locator }) => Promise<void>,
  ) {
    await inRoom(
      browser,
      { host: phoneAt(...size), guest: LAPTOP },
      async ({ host, guest, projectPath, room }) => {
        await joinAsGuest(guest, room.guest.token, "Ava");
        await expect(host.locator(".sys-room-view-peek")).toBeVisible();
        await ensureHostRecordCommand(host, projectPath, "Start", "recording");
        await expect(headerEnd(host)).toBeVisible();
        await host.evaluate((value) => {
          document.documentElement.style.fontSize = `${value}%`;
        }, percent);
        await host.locator(".sys-room-view-peek").click();
        const sheet = host.getByRole("dialog", {
          name: "Comments and takes",
        });
        await expect(sheet).toBeVisible();
        // The panel rises in over --motion-panel (translateY 12% to 0): measured
        // mid-rise it sits up to ~13 px low, so let it land before any edge is read.
        await settleSheet(sheet);
        // The room is taller than some of these screens, and the tap that opens
        // the sheet can leave it scrolled two ways, which moves the dock under
        // the sheet. Measure from the room's resting scroll.
        await scrollRoomToTop(host);
        await settleSheet(sheet);
        await run({ host, sheet });
      },
    );
  }

  /**
   * The detents this slot offers a way to reach: all three, or only the one the
   * sheet was given (half) where it is one strip and has no control to change
   * it. Each size says which it is, so a change of either is deliberate.
   */
  async function reachableDetents(sheet: Locator, oneStrip: boolean) {
    if (oneStrip) {
      await expectOneStrip(sheet);
      return [[1, "half"] as const];
    }
    await expect(sheet.locator(".bottom-sheet-detent")).toHaveCount(1);
    return [...DETENTS.entries()];
  }

  async function atDetent(sheet: Locator, index: number, detent: string) {
    const slider = sheet.locator(".bottom-sheet-detent");
    // A one-strip sheet (see reachableDetents) has no slider and stays at half.
    if ((await slider.count()) > 0) await slider.fill(String(index));
    await expect(sheet).toHaveClass(new RegExp(`bottom-sheet--${detent}`));
    await settleSheet(sheet);
  }

  const DETENTS = ["peek", "half", "full"];

  /**
   * A slot where every detent measures the same height (#4660): the sheet drops
   * the Expand and Collapse buttons, the sheet-height slider and the grabber,
   * keeps the detent it was given, and its panel fills the slot.
   */
  async function expectOneStrip(sheet: Locator) {
    await expect(sheet.locator(".bottom-sheet-resize-action")).toHaveCount(0);
    await expect(sheet.locator(".bottom-sheet-detent")).toHaveCount(0);
    await expect(sheet.locator(".bottom-sheet-grabber")).toHaveCount(0);
    await expect(sheet.getByRole("slider")).toHaveCount(0);
    await expect(sheet.getByRole("button", { name: "Close" })).toBeVisible();
    await expect(sheet).toHaveClass(/bottom-sheet--half/);
    const slotAndPanel = await sheet.evaluate((panel) => ({
      slot: panel.parentElement!.getBoundingClientRect().height,
      panel: panel.getBoundingClientRect().height,
    }));
    expect(
      Math.abs(slotAndPanel.slot - slotAndPanel.panel),
      `the panel (${slotAndPanel.panel}) fills the slot (${slotAndPanel.slot})`,
    ).toBeLessThanOrEqual(1);
  }

  test("360x480 live phase at 100% text: the Comments sheet is one strip and keeps to the slot under the header", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.slow();
    await inLiveSheet(browser, [360, 480], 100, async ({ host, sheet }) => {
      await expectOneStrip(sheet);
      const e = await sheetEdges(host);
      const within = (name: string, edge: { top: number; bottom: number }) => {
        expect(
          edge.top,
          `${name} is below the header foot`,
        ).toBeGreaterThanOrEqual(e.headerFoot - 1);
        expect(edge.bottom, `${name} is above the dock`).toBeLessThanOrEqual(
          e.dockTop + 1,
        );
      };
      expect(e.topVar, "the sheet's top is published").not.toBe("");
      within("the sheet", e.panel);
      within("the sheet header", e.header);
      within("Close", e.close);
      within("the body", e.body);
      // The body is a strip this short: the tab row starts inside it and is
      // only partly visible (the body scrolls). Enough shows to see and tap it: at
      // least 16 px, over a third of its 44 px target, with margin under the
      // measured ~30 px at this size.
      expect(
        e.firstTab.top,
        "the first tab starts inside the body",
      ).toBeGreaterThanOrEqual(e.body.top - 1);
      expect(
        Math.min(e.firstTab.bottom, e.body.bottom) - e.firstTab.top,
        "at least 16 px of the first tab shows",
      ).toBeGreaterThanOrEqual(16);
      const endRoom = await headerEnd(host).boundingBox();
      expect(
        endRoom!.y + endRoom!.height,
        "End room is above the sheet",
      ).toBeLessThanOrEqual(e.panel.top + 1);
      await expect.poll(() => hitsEndRoom(host)).toBe(true);
      expect(
        await hitsSelf(sheet.getByRole("button", { name: "Close" })),
        "Close is what a tap reaches",
      ).toBe(true);
      // The header drags nothing: a swipe up over it leaves the panel where it is.
      const grip = (await sheet.locator(".bottom-sheet-chrome").boundingBox())!;
      await host.mouse.move(grip.x + grip.width / 2, grip.y + 8);
      await host.mouse.down();
      await host.mouse.move(grip.x + grip.width / 2, grip.y - 120, {
        steps: 6,
      });
      await host.mouse.up();
      await expect(sheet).not.toHaveAttribute("data-drawer-motion", /.*/);
      const after = (await sheetEdges(host)).panel;
      // 1.5 px absorbs fractional-px layout rounding; a drag or rubber-band moves
      // the panel by far more.
      expect(Math.abs(after.top - e.panel.top)).toBeLessThanOrEqual(1.5);
      expect(Math.abs(after.bottom - e.panel.bottom)).toBeLessThanOrEqual(1.5);
      // Tab reaches Close with no resize control before it.
      await sheet.getByRole("heading", { name: "Comments and takes" }).focus();
      await host.keyboard.press("Tab");
      await expect(sheet.getByRole("button", { name: "Close" })).toBeFocused();
      await sheet.getByRole("button", { name: "Close" }).click();
      await expect(sheet).toHaveCount(0);
      await expect.poll(() => hitsEndRoom(host)).toBe(true);
    });
  });

  /** Puts every scrolled ancestor of End room (and the page) back at the top. */
  async function scrollRoomToTop(host: Page) {
    await headerEnd(host).evaluate((b) => {
      for (let n: Element | null = b; n; n = n.parentElement) {
        n.scrollTop = 0;
      }
      window.scrollTo(0, 0);
    });
  }

  /** End room scrolled into view, with whether the sheet sits over it. */
  async function endRoomState(host: Page, sheetTop: number) {
    await headerEnd(host).evaluate((b) =>
      b.scrollIntoView({ block: "center" }),
    );
    const box = (await headerEnd(host).boundingBox())!;
    return {
      overlaps: box.y + box.height > sheetTop,
      covered: !(await hitsEndRoom(host)),
    };
  }

  // Documented limit (pinned so a change to it is deliberate): at 150% and 200%
  // the stacked header leaves a slot under 4 rem (66 px and 88 px), so the sheet
  // keeps its usual slot, starts above the header's foot and covers End room.
  // The sheet's own header and Close still stay above the dock.
  for (const percent of [150, 200]) {
    test(`360x480 live phase at ${percent}% text: the sheet keeps its usual slot and covers End room`, async ({
      browser,
    }: {
      browser: Browser;
    }) => {
      test.slow();
      await inLiveSheet(
        browser,
        [360, 480],
        percent,
        async ({ host, sheet }) => {
          // #5810's compact header leaves this slot room for all three
          // detents at both text sizes.
          for (const [index, detent] of await reachableDetents(sheet, false)) {
            // Each detent is measured from the room's resting scroll, so the
            // End room scroll of the previous one cannot move the header foot.
            await scrollRoomToTop(host);
            await atDetent(sheet, index, detent);
            await expect
              .poll(async () => (await sheetEdges(host)).topVar)
              .toBe("");
            const e = await sheetEdges(host);
            const rem = await host.evaluate(() =>
              Number.parseFloat(
                getComputedStyle(document.documentElement).fontSize,
              ),
            );
            expect(
              e.dockTop - e.headerFoot,
              `${detent}: the slot is under a peek's own 4 rem`,
            ).toBeLessThan(4 * rem);
            expect(
              e.panel.top,
              `${detent}: the panel top is above the header foot`,
            ).toBeLessThan(e.headerFoot);
            for (const [name, edge] of [
              ["the sheet", e.panel],
              ["the sheet header", e.header],
              ["Close", e.close],
            ] as const) {
              expect(
                edge.bottom,
                `${detent}: ${name} is above the dock`,
              ).toBeLessThanOrEqual(e.dockTop + 1);
            }
            expect(
              await hitsSelf(sheet.getByRole("button", { name: "Close" })),
              `${detent}: Close is what a tap reaches`,
            ).toBe(true);
            const state = await endRoomState(
              host,
              (await sheetEdges(host)).panel.top,
            );
            expect(state, `${detent}: the sheet covers End room`).toEqual({
              overlaps: true,
              covered: true,
            });
          }
          await sheet.getByRole("button", { name: "Close" }).click();
          await expect(sheet).toHaveCount(0);
          await expect.poll(() => hitsEndRoom(host)).toBe(true);
        },
      );
    });
  }

  test("360x385 live phase at 200% text: every offered Comments height moves the sheet", async ({
    browser,
  }) => {
    test.slow();
    await inLiveSheet(browser, [360, 385], 200, async ({ host, sheet }) => {
      const close = sheet.getByRole("button", { name: "Close" });
      const collapse = sheet.getByRole("button", { name: "Collapse to strip" });
      const expand = sheet.getByRole("button", {
        name: "Expand to full height",
      });
      const height = async () => (await sheet.boundingBox())!.height;
      const slider = sheet.getByLabel("Sheet height");

      await expect(expand).toHaveCount(0);
      await expect(slider).toHaveAttribute("max", "1");
      await expect(slider).toHaveAttribute("aria-valuetext", "Full height");
      const full = await height();

      await collapse.focus();
      await host.keyboard.press("Enter");
      await settleSheet(sheet);
      await expect(close).toBeFocused();
      await expect(slider).toHaveAttribute("aria-valuetext", "Strip");
      // Leave room for CSS subpixel rounding when the two heights differ.
      await expect.poll(height).toBeLessThan(full - 1);

      await expand.focus();
      await host.keyboard.press("Enter");
      await settleSheet(sheet);
      await expect(close).toBeFocused();
      await expect(slider).toHaveAttribute("aria-valuetext", "Full height");
      await expect.poll(height).toBeGreaterThanOrEqual(full - 1);
      await expect(expand).toHaveCount(0);

      await close.tap();
      await expect(sheet).toHaveCount(0);
      await expect(host.locator(".sys-room-view-peek")).toBeFocused();
    });
  });

  // The half detent at large text (#4660): the sheet's header wraps to two rows
  // (title, then its 44 px-per-rem actions), so a half panel shorter than that
  // header lets it and Close spill under the dock. Every size that keeps the
  // usual slot must hold the whole header, Close included, above the dock.
  for (const [width, height, percent] of [
    [375, 667, 150],
    [375, 667, 200],
    [360, 385, 200],
    [320, 568, 150],
    [320, 568, 200],
    [360, 480, 150],
    [360, 480, 200],
  ] as const) {
    test(`${width}x${height} live phase at ${percent}% text: the sheet holds its whole header and Close above the dock`, async ({
      browser,
    }: {
      browser: Browser;
    }) => {
      test.slow();
      await inLiveSheet(
        browser,
        [width, height],
        percent,
        async ({ host, sheet }) => {
          await settleSheet(sheet);
          await expect(sheet).toHaveClass(
            height === 385 ? /bottom-sheet--full/ : /bottom-sheet--half/,
          );
          const e = await sheetEdges(host);
          const chrome = await sheet
            .locator(".bottom-sheet-chrome")
            .evaluate((el) => ({
              height: el.getBoundingClientRect().height,
              fits: el.scrollHeight <= el.clientHeight + 1,
            }));
          expect(
            e.panel.bottom - e.panel.top,
            "the panel is at least as tall as the sheet's header",
          ).toBeGreaterThanOrEqual(chrome.height - 1);
          for (const [name, edge] of [
            ["the sheet", e.panel],
            ["the sheet header", e.header],
            ["Close", e.close],
          ] as const) {
            expect(
              edge.bottom,
              `${name} is above the dock`,
            ).toBeLessThanOrEqual(e.dockTop + 1);
          }
          expect(
            e.header.bottom,
            "the sheet header ends inside the panel",
          ).toBeLessThanOrEqual(e.panel.bottom + 1);
          expect(chrome.fits, "the header's content fits its box").toBe(true);
          expect(
            await hitsSelf(sheet.getByRole("button", { name: "Close" })),
            "Close is what a tap reaches, whole",
          ).toBe(true);
          const lower = await sheet
            .getByRole("button", { name: "Close" })
            .evaluate((button) => {
              const r = button.getBoundingClientRect();
              const hit = document.elementFromPoint(
                r.left + r.width / 2,
                r.bottom - 2,
              );
              return hit !== null && button.contains(hit);
            });
          expect(lower, "Close's lower edge is not under the dock").toBe(true);
        },
      );
    });
  }

  test("320x568 live phase at 100% text: the sheet is one strip and keeps to the slot under the header", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.slow();
    await inLiveSheet(browser, [320, 568], 100, async ({ host, sheet }) => {
      await expectOneStrip(sheet);
      const e = await sheetEdges(host);
      expect(e.topVar, "the sheet's top is published").not.toBe("");
      for (const [name, edge] of [
        ["the sheet", e.panel],
        ["the sheet header", e.header],
        ["Close", e.close],
      ] as const) {
        expect(
          edge.top,
          `${name} is below the header foot`,
        ).toBeGreaterThanOrEqual(e.headerFoot - 1);
        expect(edge.bottom, `${name} is above the dock`).toBeLessThanOrEqual(
          e.dockTop + 1,
        );
      }
      await expect.poll(() => hitsEndRoom(host)).toBe(true);
      expect(
        await hitsSelf(sheet.getByRole("button", { name: "Close" })),
        "Close is what a tap reaches",
      ).toBe(true);
    });
  });

  test("568x320 landscape live phase at 150% text: the sheet keeps to the slot beside the rail", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.slow();
    await inLiveSheet(browser, [568, 320], 150, async ({ host, sheet }) => {
      for (const [index, detent] of await reachableDetents(sheet, true)) {
        await atDetent(sheet, index, detent);
        const e = await sheetEdges(host);
        expect(e.topVar, `${detent}: the sheet's top is published`).not.toBe(
          "",
        );
        for (const [name, edge] of [
          ["the sheet", e.panel],
          ["the sheet header", e.header],
          ["Close", e.close],
        ] as const) {
          expect(
            edge.top,
            `${detent}: ${name} is below the header foot`,
          ).toBeGreaterThanOrEqual(e.headerFoot - 1);
        }
        expect(
          e.panelX.right,
          `${detent}: the sheet is left of the rail`,
        ).toBeLessThanOrEqual(e.dockLeft + 1);
        await expect.poll(() => hitsEndRoom(host)).toBe(true);
        expect(
          await hitsSelf(sheet.getByRole("button", { name: "Close" })),
          `${detent}: Close is what a tap reaches`,
        ).toBe(true);
      }
    });
  });
});
