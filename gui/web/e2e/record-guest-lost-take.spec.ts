import { type Browser, expect, type Page, test } from "@playwright/test";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import { LAPTOP, type LiveTake, withLiveTake } from "./recordLiveTake";
import {
  ensureHostRecordCommand,
  HOST_PARTICIPANT_ID,
  hostRecordSnapshot,
  waitForSegmentsAcked,
} from "./recordRoom";

test.use({
  launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] },
});

type MicProbe = { tracks: MediaStreamTrack[]; deny: boolean };
type ProbedWindow = Window & {
  __micProbe: MicProbe;
  __SHARECUT_MIC_LOG?: readonly { event: string }[];
};

async function probeMic(page: Page) {
  await page.addInitScript(() => {
    const probe: MicProbe = { tracks: [], deny: false };
    (window as unknown as ProbedWindow).__micProbe = probe;
    const media = navigator.mediaDevices;
    const original = media.getUserMedia.bind(media);
    media.getUserMedia = async (constraints) => {
      if (probe.deny) {
        throw new DOMException("denied", "NotAllowedError");
      }
      const stream = await original(constraints);
      probe.tracks.push(...stream.getAudioTracks());
      return stream;
    };
  });
}

async function endMic(page: Page) {
  await page.evaluate(() => {
    const probe = (window as unknown as ProbedWindow).__micProbe;
    probe.deny = true;
    for (const track of probe.tracks) {
      track.dispatchEvent(new Event("ended"));
    }
  });
  await expect
    .poll(() =>
      page.evaluate(() =>
        (window as unknown as ProbedWindow).__SHARECUT_MIC_LOG?.some(
          (entry) => entry.event === "reacquire-failed",
        ),
      ),
    )
    .toBe(true);
}

async function allowMic(page: Page) {
  await page.evaluate(() => {
    (window as unknown as ProbedWindow).__micProbe.deny = false;
  });
}

async function hostName({ host, projectPath }: LiveTake) {
  const snapshot = await hostRecordSnapshot(host, projectPath);
  const found = snapshot.participants.find(
    (person) => person.participant_id === HOST_PARTICIPANT_ID,
  );
  expect(found?.display_name).toBeTruthy();
  return found?.display_name as string;
}

async function stopAndSave(take: LiveTake, takeIndex: number) {
  const { host, projectPath, guestId } = take;
  await ensureHostRecordCommand(host, projectPath, "Stop", "stopped");
  await waitForSegmentsAcked(host, projectPath, [guestId], {
    takeIndex,
    timeout: 90_000,
  });
}

async function startTakeTwo({ host, projectPath }: LiveTake) {
  await ensureHostRecordCommand(host, projectPath, "Start", "recording");
  await expect
    .poll(async () => (await hostRecordSnapshot(host, projectPath)).take_index)
    .toBe(1);
}

test.describe("a guest whose mic ended is never told a lost take was saved", () => {
  test("laptop: take 2 with no audio reads not recorded, not Saved to project", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.setTimeout(240_000);
    await withLiveTake(
      browser,
      LAPTOP,
      async (take) => {
        const { guest, host, projectPath } = take;
        const name = await hostName(take);
        await stopAndSave(take, 0);
        await expect(guest.getByText(/Saved to project/).first()).toBeVisible({
          timeout: 60_000,
        });

        await endMic(guest);
        await startTakeTwo(take);
        await guest.waitForTimeout(4_000);
        await ensureHostRecordCommand(host, projectPath, "Stop", "stopped");

        await expect(
          guest.getByText(
            `Take 2 wasn't recorded on this device. Let ${name} know.`,
          ),
        ).toBeVisible({ timeout: 60_000 });
        const dock = guest.locator(".sys-dock");
        await expect(dock).not.toContainText("Saved to project");
        await expect(dock).not.toContainText("You can close this page");
        await expect(guest).not.toHaveTitle(/Saved to project/);
      },
      { prepareGuest: probeMic },
    );
  });

  test("laptop: a mic that returns after a gap reads part of the take missing, not Saved to project", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.setTimeout(240_000);
    await withLiveTake(
      browser,
      LAPTOP,
      async (take) => {
        const { guest, guestId, host, projectPath } = take;
        const name = await hostName(take);
        await guest.waitForTimeout(3_000);
        await endMic(guest);
        await guest.waitForTimeout(6_000);
        await allowMic(guest);
        await guest.getByRole("button", { name: "Reconnect mic" }).click();
        await guest.waitForTimeout(4_000);
        await ensureHostRecordCommand(host, projectPath, "Stop", "stopped");
        await waitForSegmentsAcked(host, projectPath, [guestId], {
          timeout: 90_000,
        });

        await expect(
          guest.getByText(
            new RegExp(
              `^Part of take 1 is missing\\. .+ is saved to the project\\. Let ${name} know\\.$`,
            ),
          ),
        ).toBeVisible({ timeout: 60_000 });
        const dock = guest.locator(".sys-dock");
        await expect(dock).not.toContainText("Saved to project");
        await expect(dock).not.toContainText("You can close this page");
        await expect(guest).not.toHaveTitle(/Saved to project/);
      },
      { prepareGuest: probeMic },
    );
  });
});
