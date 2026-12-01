import { type Browser, expect, test } from "@playwright/test";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import {
  createRecordRoom,
  hostRecordSnapshot,
  joinAsGuest,
  markSharecutE2e,
  openHostRecordRoom,
  roomPill,
  roomTile,
} from "./recordRoom";
import { withShareableProject } from "./shareableProject";
import { openProject } from "./stageNav";
import { withBrowserPages } from "./twoBrowserPages";

test.use({
  launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] },
});

const QUIET = /^Quiet please( · [123])?$/;
const LIVE_PILL = /^\d+:\d{2} · Take \d+$/;

type PreRollSnapshot = Awaited<ReturnType<typeof hostRecordSnapshot>> & {
  pre_roll?: { requested_wall_ms: number } | null;
  takes?: Array<{ session_start_wall_ms: number }>;
};

test.describe("Quiet please", () => {
  test("the first Record counts down in every room, then a second tap skips it", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [{}, {}], async ([host, guest]) => {
        await markSharecutE2e(host);
        await openProject(host, projectPath, { query: "&e2e=1" });
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath);
        const roomDlg = await openHostRecordRoom(host);
        await markSharecutE2e(guest);
        await joinAsGuest(guest, room.guest.token, "Ava");
        const record = roomDlg.getByRole("button", {
          name: "Record",
          exact: true,
        });
        await expect(record).toBeEnabled();

        const tileBefore = await roomTile(host, "Ava").boundingBox();
        await record.click();
        await expect(roomPill(guest)).toHaveText(QUIET);
        await expect(roomPill(host)).toHaveText(QUIET);
        // The count does not move the room: the tiles stay where they were.
        const tileDuring = await roomTile(host, "Ava").boundingBox();
        expect(tileDuring?.y).toBe(tileBefore?.y);
        // The numeral covers the avatar only, so the name keeps full contrast.
        await expect(host.locator(".sys-room-numeral").first()).toBeVisible();
        // The guest's pill and numeral read the same countdown the host runs.
        await expect(guest.locator(".sys-room-numeral").first()).toBeVisible();
        const startNow = roomDlg.getByRole("button", {
          name: /^Start now(, [123])?$/,
        });
        await expect(startNow).toBeVisible();
        // The second tap lands past the double-click guard, once the count reads 2.
        await expect(roomPill(host)).toHaveText(/^Quiet please · [21]$/);
        await startNow.click();
        await expect(roomPill(guest)).toHaveText(LIVE_PILL);

        const snap = (await hostRecordSnapshot(
          host,
          projectPath,
        )) as PreRollSnapshot;
        expect(snap.state).toBe("recording");
        expect(snap.takes).toHaveLength(1);
        expect(snap.pre_roll ?? null).toBeNull();
      });
    });
  });

  test("with nobody skipping, the take starts when the count ends", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [{}, {}], async ([host, guest]) => {
        await markSharecutE2e(host);
        await openProject(host, projectPath, { query: "&e2e=1" });
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath);
        const roomDlg = await openHostRecordRoom(host);
        await markSharecutE2e(guest);
        await joinAsGuest(guest, room.guest.token, "Ava");
        const record = roomDlg.getByRole("button", {
          name: "Record",
          exact: true,
        });
        await expect(record).toBeEnabled();
        await record.click();
        await expect(roomPill(guest)).toHaveText(QUIET);
        await expect(roomPill(guest)).toHaveText(LIVE_PILL, {
          timeout: 10_000,
        });
        const snap = (await hostRecordSnapshot(
          host,
          projectPath,
        )) as PreRollSnapshot;
        expect(snap.state).toBe("recording");
        expect(snap.takes).toHaveLength(1);
      });
    });
  });
});
