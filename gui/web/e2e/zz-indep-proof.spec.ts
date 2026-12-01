import { expect, test } from "@playwright/test";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import { ensureHostRecordCommand, joinAsGuest, roomPill } from "./recordRoom";
import { inRoom, LAPTOP, phoneAt } from "./recordRoomPages";
import { setTheme } from "./theme";

test.use({ launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS], executablePath: process.env.PW_CHROME } });
const OUT = process.env.PROOF_OUT as string;
const THEME = (process.env.PROOF_THEME ?? "dark") as "dark" | "light";
const cells: [string, number, number, boolean][] = [
  ["568x320", 568, 320, true], ["700x320", 700, 320, true], ["667x375", 667, 375, true],
  ["390x844", 390, 844, true], ["1280x800", 1280, 800, false],
];
const rect = (loc: any) => loc.evaluate((el: Element) => { const r = el.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom].map(Math.round); }).catch(() => null);
for (const [name, w, h, touch] of cells) {
  test(`${name} ${THEME}`, async ({ browser }) => {
    test.slow();
    const hostOpts = touch ? { ...phoneAt(w, h), deviceScaleFactor: 1 } : { ...LAPTOP, deviceScaleFactor: 1 };
    await inRoom(browser, { host: hostOpts, guest: LAPTOP }, async ({ host, guest, projectPath, room }) => {
      await joinAsGuest(guest, room.guest.token, "Ava");
      await expect(host.locator(".sys-room-tile").first()).toBeVisible();
      const log: string[] = [];
      const shot = async (tag: string) => {
        await host.waitForTimeout(500);
        await host.screenshot({ path: `${OUT}/${name}-${THEME}-${tag}.png` });
        const m = {
          tabs: await rect(host.locator(".stage-frame-tabs")),
          dock: await rect(host.locator(".sys-room-view-dock")),
          header: await rect(host.locator(".sys-room-view-header")),
          peek: await rect(host.locator(".sys-room-view-peek")),
          tile0: await rect(host.locator(".sys-room-tile").first()),
          tiles: await host.locator(".sys-room-tile").count(),
          scroll: await host.evaluate(() => [document.documentElement.scrollWidth - innerWidth, document.documentElement.scrollHeight - innerHeight]),
          clip: await host.locator(".sys-room-clip").first().innerText().catch(() => null),
        };
        log.push(`${name} ${THEME} ${tag} ${JSON.stringify(m)}`);
      };
      await setTheme(host, THEME);
      await shot("1-idle");
      await ensureHostRecordCommand(host, projectPath, "Start", "recording");
      await expect(roomPill(host)).toContainText("Take 1");
      await shot("2-recording");
      await host.locator(".sys-room-clip").first().waitFor({ timeout: 20000 }).catch(() => {});
      await shot("3-clipped");
      const peek = host.locator(".sys-room-view-peek");
      if (touch) await peek.tap(); else await peek.click();
      await host.getByRole("dialog", { name: /^Comments/ }).waitFor();
      await shot("4-comments");
      await host.getByRole("dialog", { name: /^Comments/ }).getByRole("button", { name: "Close" }).click();
      await ensureHostRecordCommand(host, projectPath, "Stop", "stopped");
      await shot("5-saving");
      await expect(roomPill(host)).toHaveText("Saved", { timeout: 60000 }).catch(() => {});
      await shot("6-saved");
      require("node:fs").appendFileSync(`${OUT}/measurements.log`, log.join("\n") + "\n");
    });
  });
}
