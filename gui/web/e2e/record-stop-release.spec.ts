import { type Browser, expect, type Page, test } from "@playwright/test";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import {
  ensureHostRecordCommand,
  hostRecordState,
  joinAsGuest,
  roomPill,
} from "./recordRoom";
import { inRoom, LAPTOP, phoneAt } from "./recordRoomPages";

test.use({ launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] } });

function startRequests(page: Page) {
  const starts: string[] = [];
  page.on("request", (request) => {
    const body = request.postData() ?? "";
    if (
      /record\/command/.test(request.url()) &&
      body.includes('"command_type":"Start"')
    ) {
      starts.push(body);
    }
  });
  return starts;
}

for (const [width, height] of [
  [568, 320],
  [390, 844],
] as const) {
  test(`${width}x${height}: lifting the finger after a held stop starts no take`, async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.slow();
    await inRoom(
      browser,
      { host: phoneAt(width, height), guest: LAPTOP },
      async ({ host, guest, projectPath, room }) => {
        await joinAsGuest(guest, room.guest.token, "Ava");
        await ensureHostRecordCommand(host, projectPath, "Start", "recording");
        const disc = host.locator(".sys-record");
        const stop = disc.getByRole("button", { name: "Stop take" });
        const record = disc.getByRole("button", { name: "Record" });
        await expect(stop).toBeVisible();
        const box = (await stop.boundingBox())!;
        const starts = startRequests(host);
        const touch = await host.context().newCDPSession(host);

        await touch.send("Input.dispatchTouchEvent", {
          type: "touchStart",
          touchPoints: [
            { x: box.x + box.width / 2, y: box.y + box.height / 2 },
          ],
        });
        await expect(roomPill(host)).toContainText("Saved");
        await touch.send("Input.dispatchTouchEvent", {
          type: "touchEnd",
          touchPoints: [],
        });

        const more = host.locator('.sys-dock [data-slot="more"]');
        const sheet = host.getByRole("dialog", { name: "More", exact: true });
        await more.tap();
        await expect(sheet).toBeVisible();
        expect(starts, "the lift sends no Start").toEqual([]);
        await host.keyboard.press("Escape");
        await expect(sheet).toBeHidden();

        await record.tap();
        await expect
          .poll(() => hostRecordState(host, projectPath))
          .toBe("recording");
        expect(starts, "only the deliberate tap starts a take").toHaveLength(1);
      },
    );
  });
}
