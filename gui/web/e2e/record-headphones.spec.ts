import {
  type Browser,
  type BrowserContextOptions,
  devices,
  expect,
  type Page,
  test,
} from "@playwright/test";
import { deferred } from "../src/test/deferred";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import {
  createRecordRoom,
  ensureHostRecordCommand,
  fillDisplayNameField,
  hostRecordSnapshot,
  joinAsProducer,
  markSharecutE2e,
  openHostRecordRoom,
  openRecordLink,
  roomPill,
  roomTile,
} from "./recordRoom";
import { withShareableProject } from "./shareableProject";
import { openProject } from "./stageNav";
import { withBrowserPages } from "./twoBrowserPages";

/**
 * Headphones in the record room: a phone (coarse primary pointer, screen short
 * side under 600) answers wearing or not wearing, and the host's tile for that
 * guest shows it; every other device keeps the one toggle and the gate.
 */

const { defaultBrowserType: _iphoneBrowser, ...iPhone } = devices["iPhone 13"];
const { defaultBrowserType: _padBrowser, ...iPadMini } = {
  ...devices["iPad Mini"],
  screen: { width: 768, height: 1024 },
};

const LAPTOP: BrowserContextOptions = {
  viewport: { width: 1280, height: 800 },
  screen: { width: 1280, height: 800 },
};
const HOST = LAPTOP;
const NOT_WEARING = "I'm not wearing headphones";
const WEARING = "I'm wearing headphones";
const NOTE =
  "Others may hear their own echo and be heard in your recording. Keep your volume low.";
const MARKER = /not wearing headphones/;

test.use({
  launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] },
});

async function environment(page: Page) {
  return page.evaluate(() => ({
    coarse: matchMedia("(pointer: coarse)").matches,
    shortSide: Math.min(screen.width, screen.height),
  }));
}

async function holdClippingMic(page: Page): Promise<() => void> {
  const grant = deferred();
  await page.exposeFunction("waitForHeadphonesMic", () => grant.promise);
  await page.addInitScript(() => {
    const media = navigator.mediaDevices;
    const getUserMedia = media.getUserMedia.bind(media);
    media.getUserMedia = async (constraints) => {
      await (
        window as unknown as { waitForHeadphonesMic: () => Promise<void> }
      ).waitForHeadphonesMic();
      return getUserMedia(constraints);
    };
    AnalyserNode.prototype.getFloatTimeDomainData = (samples) => {
      samples.fill(1);
    };
  });
  return grant.resolve;
}

async function createRecordRoomFor(host: Page, projectPath: string) {
  await markSharecutE2e(host);
  await openProject(host, projectPath, { query: "&e2e=1" });
  await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
  return createRecordRoom(host, projectPath);
}

async function openHost(host: Page, projectPath: string) {
  const room = await createRecordRoomFor(host, projectPath);
  await openHostRecordRoom(host);
  return room;
}

async function phoneGuestAtHeadphones(
  guest: Page,
  token: string,
  name: string,
) {
  await markSharecutE2e(guest);
  await openRecordLink(guest, token);
  expect(await environment(guest)).toEqual({ coarse: true, shortSide: 390 });
  await fillDisplayNameField(guest, name);
  await guest.getByRole("button", { name: "Allow microphone" }).click();
  await expect(guest.getByRole("button", { name: NOT_WEARING })).toBeVisible();
}

async function join(guest: Page, name: string) {
  await guest.getByRole("button", { name: "Join and record" }).click();
  await expect(roomPill(guest)).toHaveText(/^Waiting for .+ to start$/);
  await expect(roomTile(guest, name)).toBeVisible();
}

test.describe("headphones in the record room", () => {
  test("a phone guest joins without headphones after a choice and the host sees it until they switch", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.slow();
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [HOST, iPhone], async ([host, guest]) => {
        const room = await openHost(host as Page, projectPath);
        const phone = guest as Page;
        await phoneGuestAtHeadphones(phone, room.guest.token, "Maya");
        const wearing = phone.getByRole("button", { name: WEARING });
        const notWearing = phone.getByRole("button", { name: NOT_WEARING });
        await expect(wearing).toHaveAttribute("aria-pressed", "false");
        await expect(notWearing).toHaveAttribute("aria-pressed", "false");
        const joinButton = phone.getByRole("button", {
          name: "Join and record",
        });
        await expect(joinButton).toBeDisabled();
        await expect(joinButton).toHaveAccessibleDescription(
          "Say if you're wearing headphones first",
        );
        await notWearing.click();
        await expect(notWearing).toHaveAttribute("aria-pressed", "true");
        await expect(phone.getByText(NOTE)).toBeVisible();
        await expect(joinButton).toBeEnabled();
        await join(phone, "Maya");

        await expect(roomTile(host as Page, "Maya")).toHaveAccessibleName(
          MARKER,
        );
        await expect(roomTile(phone, "Maya")).toHaveAccessibleName(MARKER);

        await phone.getByRole("button", { name: "Devices" }).click();
        const sheet = phone.getByRole("dialog", { name: "Devices" });
        await expect(sheet.getByText(NOTE)).toBeVisible();
        await sheet.getByRole("button", { name: WEARING }).click();
        await expect(sheet.getByText(NOTE)).toHaveCount(0);
        await expect
          .poll(async () =>
            roomTile(host as Page, "Maya").getAttribute("aria-label"),
          )
          .not.toMatch(MARKER);
      });
    });
  });

  test("a reload mid-take keeps what the guest said", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.slow();
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [HOST, iPhone, iPhone],
        async ([host, yes, no]) => {
          const room = await openHost(host as Page, projectPath);
          const saidYes = yes as Page;
          const saidNo = no as Page;
          await phoneGuestAtHeadphones(saidYes, room.guest.token, "Yara");
          await saidYes.getByRole("button", { name: WEARING }).click();
          await join(saidYes, "Yara");
          await phoneGuestAtHeadphones(saidNo, room.guest.token, "Noor");
          await saidNo.getByRole("button", { name: NOT_WEARING }).click();
          await join(saidNo, "Noor");
          await ensureHostRecordCommand(
            host as Page,
            projectPath,
            "Start",
            "recording",
          );

          await saidYes.reload();
          await saidNo.reload();
          await expect(roomTile(saidYes, "Yara")).toBeVisible();
          await expect(roomTile(saidNo, "Noor")).toBeVisible();
          await expect(roomTile(host as Page, "Noor")).toHaveAccessibleName(
            MARKER,
          );
          await expect
            .poll(async () => {
              const snapshot = await hostRecordSnapshot(
                host as Page,
                projectPath,
              );
              const yara = snapshot.participants.find(
                (person) => person.display_name === "Yara",
              );
              return yara && [yara.connected, yara.headphones_ack];
            })
            .toEqual([true, true]);
          await expect(roomTile(host as Page, "Yara")).toBeVisible();
          await expect(roomTile(host as Page, "Yara")).not.toHaveAccessibleName(
            MARKER,
          );
        },
      );
    });
  });

  test("the phone Join sheet fits 390x844 without scrolling in every state", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [HOST, { ...iPhone, viewport: { width: 390, height: 844 } }],
        async ([host, guest]) => {
          const room = await createRecordRoomFor(host as Page, projectPath);
          const phone = guest as Page;
          await phoneGuestAtHeadphones(phone, room.guest.token, "Maya");
          const overflow = () =>
            phone.evaluate(() => {
              const rows = document.querySelector(".command-palette-body");
              return rows ? rows.scrollHeight - rows.clientHeight : null;
            });
          expect(await overflow()).toBe(0);
          await phone.getByRole("button", { name: NOT_WEARING }).click();
          await expect(phone.getByText(NOTE)).toBeInViewport({ ratio: 1 });
          expect(await overflow()).toBe(0);
          await phone.getByRole("button", { name: WEARING }).click();
          expect(await overflow()).toBe(0);
        },
      );
    });
  });

  for (const size of [
    { width: 390, height: 664 },
    { width: 320, height: 568 },
  ]) {
    test(`on ${size.width}x${size.height} choosing not wearing brings the warning into view`, async ({
      browser,
    }: {
      browser: Browser;
    }) => {
      await withShareableProject(async (projectPath) => {
        await withBrowserPages(
          browser,
          [HOST, { ...iPhone, viewport: size, screen: size }],
          async ([host, guest]) => {
            const room = await createRecordRoomFor(host as Page, projectPath);
            const phone = guest as Page;
            await markSharecutE2e(phone);
            await openRecordLink(phone, room.guest.token);
            expect(await environment(phone)).toEqual({
              coarse: true,
              shortSide: size.width,
            });
            await fillDisplayNameField(phone, "Maya");
            await phone
              .getByRole("button", { name: "Allow microphone" })
              .click();
            const notWearing = phone.getByRole("button", { name: NOT_WEARING });
            await notWearing.click();
            await expect(
              phone.getByRole("button", { name: "Join and record" }),
            ).toBeEnabled();
            await expect(phone.getByText(NOTE)).toBeInViewport({ ratio: 1 });
            await expect(notWearing).toBeInViewport({ ratio: 1 });
            const box = await notWearing.boundingBox();
            expect(box?.width).toBeGreaterThan(100);
            expect(box?.height).toBeGreaterThanOrEqual(44);
            await expect(
              notWearing.getByText("Not wearing", { exact: true }),
            ).toBeVisible();
            await join(phone, "Maya");
          },
        );
      });
    });
  }

  test("the 320px phone keeps the warning in view when the microphone finishes loading", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    const size = { width: 320, height: 568 };
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [HOST, { ...iPhone, viewport: size, screen: size }],
        async ([host, guest]) => {
          const room = await createRecordRoomFor(host as Page, projectPath);
          const phone = guest as Page;
          const grantMic = await holdClippingMic(phone);
          await markSharecutE2e(phone);
          await openRecordLink(phone, room.guest.token);
          await fillDisplayNameField(phone, "Maya");
          const sheet = phone
            .getByRole("dialog")
            .filter({ has: phone.getByRole("textbox", { name: "Your name" }) });
          await sheet.getByRole("button", { name: "Allow microphone" }).click();
          // The microphone row grows a "Waiting for your browser" line once the
          // prompt starts. Measure the headphone choice only after that, or the
          // row can push it down under the measured box and the tap misses
          // (#4792).
          await expect(
            sheet.locator('[data-step="mic"] .sys-status-detail'),
          ).toHaveText(/Waiting for your browser/);
          await sheet.locator(".sys-join-dialog").evaluate((panel) => {
            panel.scrollTop = 0;
          });
          const choice = sheet.getByRole("button", { name: NOT_WEARING });
          await expect(choice).toBeInViewport({ ratio: 1 });
          const box = await choice.boundingBox();
          if (!box) throw new Error("The headphone choice did not render");
          // A locator click can scroll the sheet before dispatching the tap.
          await phone.touchscreen.tap(
            box.x + box.width / 2,
            box.y + box.height / 2,
          );
          await expect(choice).toHaveAttribute("aria-pressed", "true");
          const warning = sheet.getByText(NOTE);
          await expect(warning).toBeInViewport({ ratio: 1 });
          grantMic();
          await expect(
            sheet.getByText("Too loud. Move back a little."),
          ).toBeVisible();
          await expect(warning).toBeInViewport({ ratio: 1 });
          await expect(choice).toBeInViewport({ ratio: 1 });
          await join(phone, "Maya");
        },
      );
    });
  });

  test("a producer sees the marker and another guest does not", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.slow();
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [HOST, iPhone, iPhone, HOST],
        async ([host, maya, gus, pat]) => {
          const room = await openHost(host as Page, projectPath);
          await phoneGuestAtHeadphones(maya as Page, room.guest.token, "Maya");
          await (maya as Page)
            .getByRole("button", { name: NOT_WEARING })
            .click();
          await join(maya as Page, "Maya");
          await phoneGuestAtHeadphones(gus as Page, room.guest.token, "Gus");
          await (gus as Page).getByRole("button", { name: WEARING }).click();
          await join(gus as Page, "Gus");
          await markSharecutE2e(pat as Page);
          await joinAsProducer(pat as Page, room.producer.token, "Pat");

          await expect(roomTile(host as Page, "Maya")).toHaveAccessibleName(
            MARKER,
          );
          await expect(roomTile(pat as Page, "Maya")).toHaveAccessibleName(
            MARKER,
          );
          await expect(roomTile(gus as Page, "Maya")).toBeVisible();
          await expect(roomTile(gus as Page, "Maya")).not.toHaveAccessibleName(
            MARKER,
          );
          await expect(roomTile(gus as Page, "Gus")).not.toHaveAccessibleName(
            MARKER,
          );
        },
      );
    });
  });

  const GATED: {
    name: string;
    options: BrowserContextOptions;
    expected: { coarse: boolean; shortSide: number };
  }[] = [
    {
      name: "a laptop",
      options: HOST,
      expected: { coarse: false, shortSide: 800 },
    },
    {
      name: "a narrow laptop window on a small screen",
      options: {
        viewport: { width: 500, height: 800 },
        screen: { width: 500, height: 800 },
      },
      expected: { coarse: false, shortSide: 500 },
    },
    {
      name: "a narrow laptop window on a large screen",
      options: {
        viewport: { width: 500, height: 800 },
        screen: { width: 1440, height: 900 },
      },
      expected: { coarse: false, shortSide: 900 },
    },
    {
      name: "a touch laptop",
      options: { ...LAPTOP, hasTouch: true },
      expected: { coarse: true, shortSide: 800 },
    },
    {
      name: "a tablet",
      options: iPadMini,
      expected: { coarse: true, shortSide: 768 },
    },
  ];

  for (const { name, options, expected } of GATED) {
    test(`${name} keeps the one toggle and the gate`, async ({
      browser,
    }: {
      browser: Browser;
    }) => {
      await withShareableProject(async (projectPath) => {
        await withBrowserPages(
          browser,
          [HOST, options],
          async ([host, guest]) => {
            const room = await createRecordRoomFor(host as Page, projectPath);
            const page = guest as Page;
            await markSharecutE2e(page);
            await openRecordLink(page, room.guest.token);
            expect(await environment(page)).toEqual(expected);
            await fillDisplayNameField(page, "Lena");
            await page
              .getByRole("button", { name: "Allow microphone" })
              .click();
            await expect(
              page.getByRole("button", { name: WEARING }),
            ).toBeVisible();
            await expect(
              page.getByRole("button", { name: NOT_WEARING }),
            ).toHaveCount(0);
            await expect(
              page.getByRole("button", { name: "Join and record" }),
            ).toHaveAccessibleDescription("Put on headphones first");
          },
        );
      });
    });
  }
});
