import { expect, type Page, test } from "@playwright/test";
import {
  keeperSegmentWavBytes,
  ONE_SECOND_KEEPER_PCM_BYTES,
} from "../e2e/keeperOpfs";
import { LAPTOP } from "../e2e/recordLiveTake";
import {
  createRecordRoom,
  E2E_AUDIO_RESERVE_BYTES,
  joinAsGuest,
  markSharecutE2e,
  openHostRecordRoom,
  recordParticipantId,
  startHostTake,
  stopHostTake,
  waitForSegmentsAcked,
  waitForTakeLanded,
} from "../e2e/recordRoom";
import {
  switchE2eProject,
  withShareableProject,
} from "../e2e/shareableProject";
import { openProject } from "../e2e/stageNav";
import { withBrowserPages } from "../e2e/twoBrowserPages";
import { KEEPER_OPFS_ROOT } from "../src/record/keeper/opfsPath";

// A guest's device fills up in a take (#6894). The browser's own quota stands
// in for the disk: it is enforced on every write, as a full disk is.

const ROTATE_SEC = 6;
/** Room for a few more seconds of video once the quota is cut. */
const ROOM_LEFT_BYTES = 1024 * 1024;
const VIDEO_STOPPED =
  /^Stopped video to protect your audio recording, because this device is almost out of space\. Free some space before the next take to record video again\.$/;

/** Sizes of the files that hold room for audio. */
async function reserveSizes(guest: Page): Promise<number[]> {
  return guest.evaluate(async (rootName) => {
    const root = await navigator.storage.getDirectory();
    const sizes: number[] = [];
    try {
      const dir = await root.getDirectoryHandle(rootName);
      for await (const [name, handle] of dir.entries()) {
        if (!name.startsWith(".audio-reserve-")) continue;
        const file = await (handle as FileSystemFileHandle).getFile();
        sizes.push(file.size);
      }
    } catch {
      // No recordings yet, or the file went while it was read.
    }
    return sizes;
  }, KEEPER_OPFS_ROOT);
}

async function videoFileCount(
  guest: Page,
  parts: readonly string[],
): Promise<number> {
  return guest.evaluate(async (path) => {
    let count = 0;
    try {
      let dir = await navigator.storage.getDirectory();
      for (const part of path) dir = await dir.getDirectoryHandle(part);
      for await (const name of dir.keys()) {
        if (/^video-\d+\.mp4$/.test(name)) count += 1;
      }
    } catch {
      // No take yet.
    }
    return count;
  }, parts);
}

async function cutQuota(guest: Page): Promise<void> {
  const { origin, usage } = await guest.evaluate(async () => ({
    origin: location.origin,
    usage: (await navigator.storage.estimate()).usage ?? 0,
  }));
  const cdp = await guest.context().newCDPSession(guest);
  await cdp.send("Storage.overrideQuotaForOrigin", {
    origin,
    quotaSize: usage + ROOM_LEFT_BYTES,
  });
}

test("a disk that fills up in a take stops the guest's video, not their audio", async ({
  browser,
}) => {
  test.setTimeout(420_000);
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [LAPTOP, LAPTOP], async (pages) => {
      const [host, guest] = pages as [Page, Page];
      await markSharecutE2e(host);
      await openProject(host, projectPath, { query: "&e2e=1" });
      await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
      const room = await createRecordRoom(host, projectPath, undefined, {
        withVideo: true,
      });
      const roomDlg = await openHostRecordRoom(host);

      await markSharecutE2e(guest);
      await guest.addInitScript((rotateSec) => {
        Object.assign(window, { __SHARECUT_E2E_VIDEO_ROTATE_SEC: rotateSec });
      }, ROTATE_SEC);
      await joinAsGuest(guest, room.guest.token, "Ava");
      const guestId = await recordParticipantId(host, projectPath, "Ava");
      const keeper = {
        sessionId: room.session_id,
        takeIndex: 0,
        participantId: guestId,
      };
      const audioBytes = () => keeperSegmentWavBytes(guest, keeper, 0);

      expect(await reserveSizes(guest)).toEqual([]);
      await guest.getByRole("button", { name: "Enable camera" }).click();
      await expect
        .poll(() => reserveSizes(guest), { timeout: 30_000 })
        .toEqual([E2E_AUDIO_RESERVE_BYTES]);

      await startHostTake(host, roomDlg, projectPath);
      const folder = [KEEPER_OPFS_ROOT, room.session_id, "0", guestId];
      await expect
        .poll(() => videoFileCount(guest, folder), { timeout: 60_000 })
        .toBeGreaterThanOrEqual(2);
      await cutQuota(guest);

      await expect(guest.getByText(VIDEO_STOPPED)).toBeVisible({
        timeout: 90_000,
      });
      // Audio needs more room than is left, so it takes what was kept for it.
      await expect
        .poll(() => reserveSizes(guest), { timeout: 90_000 })
        .toEqual([]);
      let before = 0;
      await expect
        .poll(async () => (before = await audioBytes()), { timeout: 30_000 })
        .toBeGreaterThan(0);
      await expect
        .poll(audioBytes, { timeout: 60_000 })
        .toBeGreaterThan(before + 3 * ONE_SECOND_KEEPER_PCM_BYTES);
      await expect(guest.getByText(VIDEO_STOPPED)).toBeVisible();

      await stopHostTake(host, roomDlg, projectPath);
      await waitForSegmentsAcked(host, projectPath, [guestId], {
        timeout: 90_000,
      });
      await waitForTakeLanded(host, projectPath);
    });
  }, switchE2eProject);
});
