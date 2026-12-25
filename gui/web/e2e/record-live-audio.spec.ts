import { expect, test } from "@playwright/test";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import {
  expectHears,
  expectSilent,
  GUEST_HZ,
  HOST_HZ,
  meterSpeakers,
  PLAIN_LOCAL_IPS,
  type SinkWindow,
  toneMicrophone,
  watchSinks,
} from "./liveTones";
import {
  createRecordRoom,
  joinAsGuest,
  joinAsProducer,
  openHostRecordRoom,
} from "./recordRoom";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import { openProject } from "./stageNav";
import { withBrowserPages } from "./twoBrowserPages";

test.use({
  launchOptions: {
    args: [...CHROMIUM_FAKE_MEDIA_ARGS, PLAIN_LOCAL_IPS],
  },
});

const LAPTOP = { viewport: { width: 1280, height: 800 } };

test("people in a record room hear each other, and a producer hears them", async ({
  browser,
}) => {
  test.setTimeout(180_000);
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [LAPTOP, LAPTOP, LAPTOP],
      async ([hostPage, guestPage, producerPage]) => {
        const host = hostPage!;
        const guest = guestPage!;
        const producer = producerPage!;
        for (const page of [host, guest, producer]) {
          await meterSpeakers(page);
          await watchSinks(page);
        }
        await toneMicrophone(host, HOST_HZ);
        await toneMicrophone(guest, GUEST_HZ);
        await openProject(host, projectPath);
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath);
        await openHostRecordRoom(host);
        await joinAsGuest(guest, room.guest.token, "Sam");

        await expectHears(guest, HOST_HZ, "guest hears the host");
        await expectHears(host, GUEST_HZ, "host hears the guest");

        await joinAsProducer(producer, room.producer.token, "Pat");
        await expectHears(producer, HOST_HZ, "producer hears the host");
        await expectHears(producer, GUEST_HZ, "producer hears the guest");

        const muted = await guest.evaluate(() =>
          ((window as SinkWindow).liveSinks ?? []).map((el) => el.muted),
        );
        expect(muted.length).toBeGreaterThan(0);
        expect(muted.every(Boolean)).toBe(true);

        await guest.getByRole("button", { name: /^Mute/ }).click();
        await expectSilent(host, GUEST_HZ, "host stops hearing a muted guest");
        await guest.getByRole("button", { name: /^Unmute/ }).click();
        await expectHears(host, GUEST_HZ, "host hears the guest again");

        await guest.goto("about:blank");
        await joinAsGuest(guest, room.guest.token, "Sam");
        await expectHears(guest, HOST_HZ, "rejoined guest hears the host");
        await expectHears(host, GUEST_HZ, "host hears the rejoined guest");

        await producer.goto("about:blank");
        await joinAsProducer(producer, room.producer.token, "Pat");
        await expectHears(
          producer,
          HOST_HZ,
          "rejoined producer hears the host",
        );
        await expectHears(
          producer,
          GUEST_HZ,
          "rejoined producer hears the guest",
        );
      },
    );
  }, switchE2eProject);
});
