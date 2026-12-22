import { type Browser, expect, type Page, test } from "@playwright/test";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import {
  LAPTOP,
  LIVE_PILL,
  type LiveTake,
  PHONE,
  withLiveTake,
} from "./recordLiveTake";
import {
  ensureHostRecordCommand,
  expectNoRoomAlert,
  expectRoomAlert,
  roomAlertSlot,
  roomPill,
} from "./recordRoom";

const CONNECTION_LOST =
  "Lost connection to the room. You're still recording on this device.";
const CONNECTION_KEPT =
  "Lost connection to the room. Your recording is kept on this device.";
const SAVING_STOPPED = "Saving stopped.";
const TICKS = 5;
const TICK_MS = 2_000;

test.use({
  launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] },
});

async function sampleAbsent(seen: () => Promise<number>) {
  let samples = 0;
  let bad = 0;
  await expect
    .poll(
      async () => {
        bad += await seen();
        samples += 1;
        return samples;
      },
      { intervals: [TICK_MS], timeout: TICKS * TICK_MS + 30_000 },
    )
    .toBeGreaterThanOrEqual(TICKS);
  expect(bad).toBe(0);
}

async function expectOnlyConnectionAlert(page: Page) {
  await expectRoomAlert(page, CONNECTION_LOST);
  await sampleAbsent(
    async () =>
      (await roomAlertSlot(page).getByText(SAVING_STOPPED).count()) +
      (await roomAlertSlot(page)
        .getByRole("button", { name: /^\d+ more alerts?$/ })
        .count()),
  );
}

async function failUploads(page: Page) {
  const state = { failing: false };
  await page.route(/\/api\/rec\/[^/]+\/upload/, (route) =>
    state.failing ? route.abort("failed") : route.fallback(),
  );
  return state;
}

for (const [name, options] of [
  ["laptop", LAPTOP],
  ["phone", PHONE],
] as const) {
  test(`${name}: a short upload outage stays calm, a long one reads Saving stopped, and recovery clears it`, async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.setTimeout(240_000);
    await withLiveTake(browser, options, async ({ guest }) => {
      const uploads = await failUploads(guest);
      uploads.failing = true;
      await expectRoomAlert(guest, CONNECTION_LOST);
      await expect(roomPill(guest)).toHaveText(/Reconnecting/);
      await expect(roomAlertSlot(guest).getByText(SAVING_STOPPED)).toHaveCount(
        0,
      );
      await expect(roomAlertSlot(guest).getByText(SAVING_STOPPED)).toBeVisible({
        timeout: 45_000,
      });

      uploads.failing = false;
      await expect(roomAlertSlot(guest).getByText(SAVING_STOPPED)).toHaveCount(
        0,
        { timeout: 20_000 },
      );
      await expect(roomPill(guest)).toHaveText(LIVE_PILL);
      await expectNoRoomAlert(guest, CONNECTION_LOST);
    });
  });
}

test("a drop with a healthy upload shows the connection alert alone, and it clears when back", async ({
  browser,
}: {
  browser: Browser;
}) => {
  test.setTimeout(180_000);
  await withLiveTake(browser, LAPTOP, async ({ guest, guestNet }) => {
    await guestNet.drop();
    await expectOnlyConnectionAlert(guest);
    guestNet.restore();
    await expect(roomPill(guest)).toHaveText(LIVE_PILL, { timeout: 30_000 });
    await expectNoRoomAlert(guest, CONNECTION_LOST);
    await expect(roomAlertSlot(guest).getByText(SAVING_STOPPED)).toHaveCount(0);
  });
});

test("a saved guest sees no alert when the connection drops", async ({
  browser,
}: {
  browser: Browser;
}) => {
  test.setTimeout(240_000);
  await withLiveTake(browser, LAPTOP, async (take: LiveTake) => {
    const { guest, host, projectPath, guestNet } = take;
    await ensureHostRecordCommand(host, projectPath, "Stop", "stopped");
    await expect(roomPill(guest)).toHaveText("Saved", { timeout: 60_000 });
    await guestNet.drop();
    await sampleAbsent(() =>
      roomAlertSlot(guest).getByText(SAVING_STOPPED).count(),
    );
    await expect(roomPill(guest)).toHaveText("Saved");
  });
});

test("a paused take stays calm through a drop and never says it is still recording", async ({
  browser,
}: {
  browser: Browser;
}) => {
  test.setTimeout(240_000);
  await withLiveTake(browser, LAPTOP, async (take: LiveTake) => {
    const { guest, host, projectPath, guestNet } = take;
    await ensureHostRecordCommand(host, projectPath, "Pause", "paused");
    await expect(roomPill(guest)).toContainText(/Paused/);
    await guestNet.drop();
    await expectRoomAlert(guest, CONNECTION_KEPT);
    await expect(roomPill(guest)).toContainText(/Reconnecting/);
    await sampleAbsent(
      async () =>
        (await roomAlertSlot(guest).getByText(SAVING_STOPPED).count()) +
        (await roomAlertSlot(guest).getByText(CONNECTION_LOST).count()),
    );
    guestNet.restore();
    await expectNoRoomAlert(guest, CONNECTION_KEPT);
    await expect(roomAlertSlot(guest).getByText(SAVING_STOPPED)).toHaveCount(0);
  });
});
