import {
  type Browser,
  type BrowserContextOptions,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import { hostList } from "./guestLink";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import { LAPTOP, PHONE, withLiveTake } from "./recordLiveTake";
import {
  createRecordRoom,
  joinAsGuest,
  markSharecutE2e,
  recordParticipantId,
} from "./recordRoom";
import { withShareableProject } from "./shareableProject";
import { goToStage, openProject, openProjectDialog } from "./stageNav";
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

async function openInvite(page: Page): Promise<Locator> {
  await openProjectDialog(page, "share");
  const sheet = page.getByRole("dialog", { name: "Invite" });
  await expect(sheet).toBeVisible();
  await expect(sheet.getByText("Looking for your links…")).toBeHidden();
  return sheet;
}

async function tapOrClick(target: Locator, touch: boolean) {
  if (touch) await target.tap();
  else await target.click();
}

async function expectTouchTarget(target: Locator) {
  const box = await target.boundingBox();
  expect(box).not.toBeNull();
  expect(box!.height).toBeGreaterThanOrEqual(TOUCH_MIN);
  expect(box!.width).toBeGreaterThanOrEqual(TOUCH_MIN);
}

function idleEnd(
  label: string,
  hostOptions: BrowserContextOptions,
  touch: boolean,
) {
  test(`${label}: ending an idle room clears the Record stage with no reload, and Undo brings it back`, async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [hostOptions], async ([host]) => {
        await markSharecutE2e(host!);
        await openProject(host!, projectPath, { query: "&e2e=1" });
        const room = await createRecordRoom(host!, projectPath);
        await goToStage(host!, "record");
        await expect(
          host!.getByRole("button", { name: "Record", exact: true }),
        ).toBeVisible();

        const sheet = await openInvite(host!);
        const end = sheet.getByRole("button", { name: "End room" });
        await expect(end).toBeEnabled();
        if (touch) await expectTouchTarget(end);
        await tapOrClick(end, touch);
        await expect(toast(host!)).toContainText("Room ended.");
        expect(await liveRooms(host!, projectPath)).toEqual([]);
        await sheet.getByRole("button", { name: "Close", exact: true }).click();
        await expect(host!.getByText("No record room yet")).toBeVisible();
        await expect(
          host!.getByRole("button", { name: "Record", exact: true }),
        ).toHaveCount(0);

        await tapOrClick(
          toast(host!).getByRole("button", { name: "Undo" }),
          touch,
        );
        await expect(toast(host!)).toContainText("Room restored.");
        expect(await liveRooms(host!, projectPath)).toContain(room.session_id);
        await expect(host!.getByText("No record room yet")).toBeHidden();
        await expect(
          host!.getByRole("button", { name: "Record", exact: true }),
        ).toBeVisible();
      });
    });
  });
}

function lobbyGuest(
  label: string,
  hostOptions: BrowserContextOptions,
  touch: boolean,
) {
  test(`${label}: a guest in the lobby makes End room ask, Keep keeps, Escape keeps`, async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [hostOptions, LAPTOP],
        async ([host, guest]) => {
          await markSharecutE2e(host!);
          await openProject(host!, projectPath, { query: "&e2e=1" });
          const room = await createRecordRoom(host!, projectPath);
          await goToStage(host!, "record");
          await markSharecutE2e(guest!);
          await joinAsGuest(guest!, room.guest.token, "Ava");
          await recordParticipantId(host!, projectPath, "Ava");

          const sheet = await openInvite(host!);
          const end = sheet.getByRole("button", { name: "End room" });
          const prompt = sheet.getByText("End the room? Ava is sent out.");

          await tapOrClick(end, touch);
          await expect(prompt).toBeVisible();
          const keep = sheet.getByRole("button", { name: "Keep room" });
          await expect(keep).toBeFocused();
          if (touch) {
            await expectTouchTarget(keep);
            await expectTouchTarget(
              sheet.getByRole("button", { name: "End room" }),
            );
          }
          await tapOrClick(keep, touch);
          await expect(prompt).toBeHidden();
          await expect(end).toBeFocused();
          expect(await liveRooms(host!, projectPath)).toContain(
            room.session_id,
          );

          await tapOrClick(end, touch);
          await expect(prompt).toBeVisible();
          await host!.keyboard.press("Escape");
          await expect(prompt).toBeHidden();
          await expect(sheet).toBeVisible();
          expect(await liveRooms(host!, projectPath)).toContain(
            room.session_id,
          );

          await tapOrClick(end, touch);
          await tapOrClick(
            sheet.getByRole("button", { name: "End room" }),
            touch,
          );
          await expect(toast(host!)).toContainText("Room ended.");
          expect(await liveRooms(host!, projectPath)).toEqual([]);
        },
      );
    });
  });
}

test.describe("End room from Invite", () => {
  idleEnd("laptop", LAPTOP, false);
  idleEnd("iPhone touch", PHONE, true);
  lobbyGuest("laptop", LAPTOP, false);
  lobbyGuest("iPhone touch", PHONE, true);

  test("during a live take End room is disabled and says why", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withLiveTake(browser, LAPTOP, async ({ host, projectPath, room }) => {
      const sheet = await openInvite(host);
      const end = sheet.getByRole("button", { name: "End room" });
      await expect(end).toBeDisabled();
      await expect(sheet.getByText("Stop the take first.")).toBeVisible();
      await expect(end).toHaveAccessibleDescription("Stop the take first.");
      expect(await liveRooms(host, projectPath)).toContain(room.session_id);
    });
  });
});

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
          const end = headerEnd(host!);
          await expect(end).toBeVisible();
          const box = (await end.boundingBox())!;
          expect(box.height).toBeGreaterThanOrEqual(TOUCH_MIN);
          expect(box.x).toBeGreaterThanOrEqual(0);
          expect(box.x + box.width).toBeLessThanOrEqual(size.width);
          const overflow = await host!.evaluate(
            () =>
              document.documentElement.scrollWidth -
              document.documentElement.clientWidth,
          );
          expect(overflow).toBeLessThanOrEqual(0);
          for (const sibling of [
            ".sys-room-view-session",
            ".sys-room-view-header--embedded .sys-pill",
          ]) {
            const other = await host!.locator(sibling).first().boundingBox();
            if (!other) continue;
            const apart =
              box.y >= other.y + other.height ||
              other.y >= box.y + box.height ||
              box.x >= other.x + other.width ||
              other.x >= box.x + box.width;
            expect(apart, `${sibling} overlaps End room`).toBe(true);
          }
        });
      });
    });
  }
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

  test("closing the Comments sheet on a short phone returns End room", async ({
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
        await host!.setViewportSize({ width: 667, height: 375 });
        await expect(headerEnd(host!)).toBeVisible();
        await expect.poll(() => hitsEndRoom(host!)).toBe(true);
        await host!.locator(".sys-room-view-peek").click();
        const sheet = host!.getByRole("dialog", { name: "Comments and takes" });
        await expect(sheet).toBeVisible();
        await expect.poll(() => hitsEndRoom(host!)).toBe(false);
        await sheet.getByRole("button", { name: "Close" }).click();
        await expect(sheet).toHaveCount(0);
        await expect.poll(() => hitsEndRoom(host!)).toBe(true);
      });
    });
  });
});
