import { expect, type Page, test } from "@playwright/test";
import { LAPTOP } from "../e2e/recordLiveTake";
import {
  createRecordRoom,
  joinAsGuest,
  markSharecutE2e,
  openHostMore,
  openHostRecordRoom,
  startHostTake,
  stopHostTake,
  waitForSegmentsAcked,
} from "../e2e/recordRoom";
import {
  switchE2eProject,
  withShareableProject,
} from "../e2e/shareableProject";
import { goToStage, openProject, reloadProject } from "../e2e/stageNav";
import { withBrowserPages } from "../e2e/twoBrowserPages";

// The host's own camera (#6042): written into the project on this computer as
// it is recorded, with nothing of it in the browser, and never to the bucket
// this suite runs beside.

const ROTATE_SEC = 6;
const HOST = "p_host";
const RECORDED = "Your camera is recorded into the project in each take.";
const CAMERA_OFF =
  "Your camera isn't recorded in this take any more. Turn it on to record it again.";
const ON_TIMELINE = "Your video is on the timeline.";

type Status = { waiting: number; on_timeline: number; failed: number };

async function hostVideo(
  host: Page,
  projectPath: string,
  sessionId: string,
): Promise<Status> {
  const res = await host.request.get(
    `/api/record/sessions/${sessionId}/host-video`,
    { params: { path: projectPath } },
  );
  expect(res.ok()).toBe(true);
  return (await res.json()) as Status;
}

/** Whether this browser holds camera video of the session. */
async function browserHoldsVideo(host: Page, sessionId: string) {
  return host.evaluate(
    async (parts) => {
      try {
        let dir = await navigator.storage.getDirectory();
        for (const part of parts) dir = await dir.getDirectoryHandle(part);
        for await (const name of (
          dir as unknown as { keys(): AsyncIterable<string> }
        ).keys()) {
          if (name.startsWith("video-")) return true;
        }
      } catch {
        // No folder: nothing was written.
      }
      return false;
    },
    ["Sharecut Recordings", sessionId, "0", HOST],
  );
}

async function turnOnCamera(host: Page) {
  await host.getByRole("button", { name: "Enable camera" }).click();
  await expect(host.getByText("Camera ready")).toBeVisible();
  await expect(host.getByText(RECORDED)).toBeVisible();
}

async function hostWithCamera(host: Page, guest: Page, projectPath: string) {
  await markSharecutE2e(host);
  await host.addInitScript((rotateSec) => {
    (
      window as unknown as { __SHARECUT_E2E_VIDEO_ROTATE_SEC?: number }
    ).__SHARECUT_E2E_VIDEO_ROTATE_SEC = rotateSec;
  }, ROTATE_SEC);
  await openProject(host, projectPath, { query: "&e2e=1" });
  await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
  const room = await createRecordRoom(host, projectPath, undefined, {
    withVideo: true,
  });
  const roomDlg = await openHostRecordRoom(host);
  await markSharecutE2e(guest);
  await joinAsGuest(guest, room.guest.token, "Ava");
  await turnOnCamera(host);
  return { room, roomDlg };
}

test("the host's camera is recorded, also from another stage, and lands", async ({
  browser,
}) => {
  test.setTimeout(420_000);
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [LAPTOP, LAPTOP], async (pages) => {
      const [host, guest] = pages as [Page, Page];
      const { room, roomDlg } = await hostWithCamera(host, guest, projectPath);
      const status = () => hostVideo(host, projectPath, room.session_id);

      await startHostTake(host, roomDlg, projectPath);
      await expect
        .poll(async () => (await status()).waiting, { timeout: 60_000 })
        .toBeGreaterThanOrEqual(1);
      const before = (await status()).waiting;
      await goToStage(host, "edit");
      await expect(
        host.getByRole("tab", { name: /Record.*camera on/ }),
      ).toBeVisible();
      await expect
        .poll(async () => (await status()).waiting, { timeout: 60_000 })
        .toBeGreaterThan(before);
      await goToStage(host, "record");
      await expect(host.getByText(RECORDED)).toBeVisible();
      await stopHostTake(host, roomDlg, projectPath);
      await waitForSegmentsAcked(host, projectPath, [HOST], {
        timeout: 90_000,
      });

      await expect(host.getByText(ON_TIMELINE)).toBeVisible({
        timeout: 180_000,
      });
      const landed = await status();
      expect(landed.on_timeline).toBeGreaterThan(before);
      expect(landed).toMatchObject({ waiting: 0, failed: 0 });
      expect(await browserHoldsVideo(host, room.session_id)).toBe(false);
    });
  }, switchE2eProject);
});

test("a reload and a full disk in a take leave what was recorded before", async ({
  browser,
}) => {
  test.setTimeout(420_000);
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [LAPTOP, LAPTOP], async (pages) => {
      const [host, guest] = pages as [Page, Page];
      const { room, roomDlg } = await hostWithCamera(host, guest, projectPath);
      const status = () => hostVideo(host, projectPath, room.session_id);

      await startHostTake(host, roomDlg, projectPath);
      await expect
        .poll(async () => (await status()).waiting, { timeout: 60_000 })
        .toBeGreaterThanOrEqual(2);
      await reloadProject(host);
      const reloaded = await openHostRecordRoom(host);
      const before = (await status()).waiting;
      const off = host.getByText(CAMERA_OFF);
      await expect(off).toBeVisible();
      await turnOnCamera(host);
      await expect(off).toBeHidden();
      // The second one after the reload: the first is whole then.
      await expect
        .poll(async () => (await status()).waiting, { timeout: 60_000 })
        .toBeGreaterThan(before + 1);

      await host.route("**/host-video/**", (route) =>
        route.fulfill({
          status: 507,
          headers: { "x-sharecut-error-code": "disk_full" },
          contentType: "application/json",
          body: "{}",
        }),
      );
      await expect(
        host.getByText(
          /^Your video stopped recording, because this computer is almost out of space\./,
        ),
      ).toBeVisible({ timeout: 60_000 });
      await host.unroute("**/host-video/**");
      await stopHostTake(host, reloaded, projectPath);
      // The audio from before the reload waits for the host's word.
      const more = await openHostMore(reloaded);
      await more.getByRole("button", { name: "Recover partial take" }).click();
      await expect(
        more.getByText(/^Recovered 1 partial segment/),
      ).toBeVisible();
      await host.keyboard.press("Escape");
      await waitForSegmentsAcked(host, projectPath, [HOST], {
        timeout: 90_000,
      });
      // What nobody finished is finished by the server, some time after the take.
      await expect(host.getByText(ON_TIMELINE)).toBeVisible({
        timeout: 180_000,
      });
      const landed = await status();
      // The one that the reload broke off may hold no whole fragment yet.
      expect(landed.on_timeline).toBeGreaterThanOrEqual(before);
      expect(landed).toMatchObject({ waiting: 0, failed: 0 });
    });
  }, switchE2eProject);
});

test("on a phone the Video studio opens from More, and covers no dock control", async ({
  browser,
}) => {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [LAPTOP], async (pages) => {
      const [host] = pages as [Page];
      await markSharecutE2e(host);
      await openProject(host, projectPath, { query: "&e2e=1" });
      await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
      await createRecordRoom(host, projectPath);
      const roomDlg = await openHostRecordRoom(host);
      const floating = host.getByRole("button", { name: "Video", exact: true });
      await expect(floating).toBeVisible();
      for (const [width, height] of [
        [667, 375],
        [390, 844],
      ] as const) {
        await host.setViewportSize({ width, height });
        await expect(floating).toBeHidden();
        const more = await openHostMore(roomDlg);
        await more.getByRole("button", { name: "Video studio…" }).click();
        const studio = host.getByRole("dialog", { name: "Video studio" });
        await expect(studio).toBeVisible();
        await host.keyboard.press("Escape");
        await expect(studio).toBeHidden();
      }
    });
  });
});
