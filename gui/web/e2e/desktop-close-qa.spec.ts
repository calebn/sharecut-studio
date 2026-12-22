import { type Browser, expect, test } from "@playwright/test";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import {
  createRecordRoom,
  expectNoGuestJoining,
  joinAsGuest,
  markSharecutE2e,
  openHostRecordRoom,
  stopHostTake,
} from "./recordRoom";
import { withShareableProject } from "./shareableProject";
import { openProject } from "./stageNav";

test.use({
  launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] },
});

test("host publishes close risk across recording and pause, then clears after stop", async ({
  browser,
}: {
  browser: Browser;
}) => {
  await withShareableProject(async (projectPath) => {
    const hostContext = await browser.newContext();
    const guestContext = await browser.newContext();
    const host = await hostContext.newPage();
    const guest = await guestContext.newPage();
    try {
      await host.addInitScript(() => {
        const target = window as unknown as Record<string, unknown>;
        target.isTauri = true;
        target.__SHARECUT_E2E = true;
      });
      await openProject(host, projectPath, { query: "&e2e=1" });
      await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
      const room = await createRecordRoom(host, projectPath);
      const dialog = await openHostRecordRoom(host);

      await markSharecutE2e(guest);
      await joinAsGuest(guest, room.guest.token, "Ava");
      await expect(
        dialog.getByRole("button", { name: "Record", exact: true }),
      ).toBeEnabled();
      await expectNoGuestJoining(dialog);
      await dialog.getByRole("button", { name: "Record", exact: true }).click();
      await expect(
        dialog.getByText("Recording in full quality on this device."),
      ).toBeVisible();
      await expect
        .poll(() => new URL(host.url()).searchParams.get("sc_close_guard"))
        .toBe("host");

      await dialog
        .getByRole("button", { name: "Pause take", exact: true })
        .click();
      await expect(dialog.getByText(/^Paused · /)).toBeVisible();
      expect(new URL(host.url()).searchParams.get("sc_close_guard")).toBe(
        "host",
      );

      await dialog
        .getByRole("button", { name: "Resume recording", exact: true })
        .click();
      await expect(dialog.getByText(/^\d+:\d{2} · Take \d+$/)).toBeVisible();
      await stopHostTake(host, dialog, projectPath);
      await expect
        .poll(() => new URL(host.url()).searchParams.has("sc_close_guard"))
        .toBe(false);
      expect(new URL(host.url()).searchParams.get("project")).toBe(projectPath);
    } finally {
      await guestContext.close();
      await hostContext.close();
    }
  });
});
