import {
  type Browser,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import { PCM_WAV_HEADER_BYTES } from "../src/audio/wavHeader";
import { RECORD_UPLOAD_PART_PCM_BYTES } from "../src/record/upload/chunker";
import { ONE_SECOND_KEEPER_WAV_BYTES, recordingWavs } from "./keeperOpfs";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import {
  ensureHostRecordCommand,
  fillDisplayNameField,
  joinAsGuest,
  joinAsProducer,
  openRecordLink,
  roomPill,
  roomTile,
} from "./recordRoom";
import { inRoom, LAPTOP, phoneAt } from "./recordRoomPages";

/**
 * The laptop and the host studio on a phone must keep their old header, grid
 * and dock, so every phone rule is checked next to what it must not change.
 */

const LONG_TITLE = "Aligned dialogue and the long road";
// 2.75rem is 44 px; a laid-out box can read a few millionths short in float.
const TOUCH_MIN = 43.99;

test.use({
  launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] },
});

async function box(locator: Locator) {
  const found = await locator.boundingBox();
  expect(found).not.toBeNull();
  return found as NonNullable<typeof found>;
}

const header = (page: Page) => page.locator(".sys-room-view-header");
const title = (page: Page) => page.getByRole("heading", { level: 1 });
const dockButtons = (page: Page) =>
  page.getByRole("group", { name: "Recording controls" }).getByRole("button");

async function expectTitleWhole(page: Page, text: string) {
  await expect(title(page)).toHaveText(text);
  const fit = await title(page).evaluate((h1) => ({
    clipped: h1.scrollHeight > h1.clientHeight + 1,
    width: h1.getBoundingClientRect().width,
  }));
  expect(fit.clipped, "title text is cut").toBe(false);
  expect(fit.width).toBeGreaterThanOrEqual(80);
  expect((await box(header(page))).height).toBeCloseTo(44, 0);
}

async function expectBrandSymbol(page: Page) {
  await expect(page.locator(".sys-room-view-symbol")).toBeVisible();
  await expect(page.locator(".sys-room-view-wordmark")).toBeHidden();
  const name = page.locator(".brand-lockup-name");
  await expect(name).toHaveText("ShareCut");
  expect(
    await name.evaluate((node) => {
      const style = getComputedStyle(node);
      return style.display !== "none" && style.visibility !== "hidden";
    }),
    "the name stays in the accessibility tree",
  ).toBe(true);
}

async function expectLabelledDock(page: Page) {
  const buttons = dockButtons(page);
  const count = await buttons.count();
  expect(count).toBeGreaterThanOrEqual(1);
  const names: string[] = [];
  for (let i = 0; i < count; i += 1) {
    const button = buttons.nth(i);
    const target = await box(button);
    expect(target.width).toBeGreaterThanOrEqual(TOUCH_MIN);
    expect(target.height).toBeGreaterThanOrEqual(TOUCH_MIN);
    const name = (await button.getAttribute("aria-label")) ?? "";
    names.push(name || (await button.innerText()));
    expect(name).not.toMatch(/^Comments/);
    if (!(await button.evaluate((b) => b.matches(".sys-dock-done")))) {
      await expect(button.locator(".sys-dock-label")).toBeVisible();
    }
  }
  expect(new Set(names).size).toBe(names.length);
  await expect(page.getByRole("button", { name: /^Comments/ })).toHaveCount(1);
  await expect(page.locator(".sys-room-view-peek")).toBeVisible();
  if (
    (await page
      .locator(".sys-dock-status, .sys-dock-hint[data-shown]")
      .count()) === 0
  ) {
    // 1 border + 8 padding + 64 disc + 4 gap + 16 word + 8 padding.
    expect((await box(page.locator(".sys-dock"))).height).toBeCloseTo(101, 0);
  }
}

async function expectTilesUnderHeader(page: Page) {
  const top = (await box(page.locator(".sys-room-tile").first())).y;
  const bottom = (await box(header(page))).y + (await box(header(page))).height;
  expect(top - bottom).toBeLessThanOrEqual(25);
}

/** The level ring grows to 8 px past the avatar when the guest speaks. */
const RING_PX = 8;

async function expectCueClearsAvatar(page: Page) {
  const cue = page.locator(".sys-room-devices");
  if ((await cue.count()) === 0 || !(await cue.isVisible())) return;
  const cueBox = await box(cue);
  const face = await box(roomTile(page, "Ava").locator(".sys-room-face"));
  expect(
    face.y - (cueBox.y + cueBox.height),
    "the Devices cue clears the avatar and its level ring",
  ).toBeGreaterThanOrEqual(RING_PX);
}

async function expectOwnTile(page: Page, name: string) {
  const tile = roomTile(page, name);
  await expect(tile).toHaveAccessibleName(new RegExp(`^${name}, you`));
  await expect(tile.getByText("(you)")).toBeVisible();
  await expect(tile.getByText("Devices")).toBeVisible();
}

async function expectPhoneRoom(page: Page, titleText: string, width: number) {
  expect(await page.evaluate(() => innerWidth)).toBe(width);
  await expectTitleWhole(page, titleText);
  await expectBrandSymbol(page);
  await expectLabelledDock(page);
  await expectTilesUnderHeader(page);
  await expectCueClearsAvatar(page);
}

async function expectSaveLabelClearsRing(
  page: Page,
  name: string,
  label: string,
) {
  const tile = roomTile(page, name);
  await expect(tile.locator(".sys-room-status")).toHaveText(label);
  const gap = await tile.evaluate((node) => {
    const track = node.querySelector<SVGCircleElement>(
      ".sys-room-saving-track",
    );
    const status = node.querySelector(".sys-room-status");
    const matrix = track?.getScreenCTM();
    if (!track || !status || !matrix)
      throw new Error("Missing save ring or label");
    const stroke = Number.parseFloat(getComputedStyle(track).strokeWidth);
    const bottom = new DOMPoint(
      track.cx.baseVal.value,
      track.cy.baseVal.value + track.r.baseVal.value + stroke / 2,
    ).matrixTransform(matrix).y;
    return status.getBoundingClientRect().top - bottom;
  });
  expect(gap).toBeGreaterThan(0);
}

for (const [width, height] of [
  [320, 568],
  [360, 640],
] as const) {
  test(`waiting status stays readable at 200% text on a ${width}px phone`, async ({
    browser,
  }) => {
    await inRoom(
      browser,
      { guest: phoneAt(width, height), title: LONG_TITLE },
      async ({ guest, room, host, projectPath }) => {
        await joinAsGuest(guest, room.guest.token, "Ava");
        const status = roomPill(guest);
        const expectReadable = async (text: RegExp) => {
          await expect(status).toHaveText(text);
          await expect(status).toBeInViewport({ ratio: 1 });
          const layout = await status.evaluate((node) => {
            const label = node.getBoundingClientRect();
            const pill = node.closest(".sys-pill")?.getBoundingClientRect();
            const header = node
              .closest(".sys-room-view-header")
              ?.getBoundingClientRect();
            const glyph = node.previousElementSibling?.getBoundingClientRect();
            const range = document.createRange();
            range.selectNodeContents(node);
            return {
              inlineOverflow: node.scrollWidth - node.clientWidth,
              blockOverflow: node.scrollHeight - node.clientHeight,
              within: Boolean(
                pill &&
                  header &&
                  glyph &&
                  Array.from(range.getClientRects()).every(
                    (r) =>
                      r.left >=
                        Math.max(
                          label.left,
                          pill.left,
                          header.left,
                          glyph.right,
                        ) -
                          1 &&
                      r.right <=
                        Math.min(label.right, pill.right, header.right) + 1 &&
                      r.top >= Math.max(label.top, pill.top, header.top) - 1 &&
                      r.bottom <=
                        Math.min(label.bottom, pill.bottom, header.bottom) + 1,
                  ),
              ),
            };
          });
          expect(layout.inlineOverflow).toBeLessThanOrEqual(1);
          expect(layout.blockOverflow).toBeLessThanOrEqual(1);
          expect(layout.within).toBe(true);
          const top = (await box(guest.locator(".sys-room-tile").first())).y;
          const headerBox = await box(header(guest));
          expect(top).toBeGreaterThanOrEqual(
            headerBox.y + headerBox.height - 1,
          );
          expect(
            await guest
              .locator(".sys-room-view")
              .evaluate((node) => node.scrollWidth - node.clientWidth),
          ).toBeLessThanOrEqual(1);
        };
        const heading = guest.getByRole("heading", { level: 1 });
        await expect(heading).toHaveAccessibleName(LONG_TITLE);
        await expect(heading).toHaveCSS("-webkit-line-clamp", "2");
        await expectReadable(/^Waiting for Host to start$/);
        const defaultTitle = await box(heading);
        const defaultPill = await box(status.locator(".."));
        expect(defaultPill.y).toBeLessThan(
          defaultTitle.y + defaultTitle.height,
        );
        await guest.evaluate(() => {
          document.documentElement.style.fontSize = "32px";
        });
        await expect(heading).toHaveAccessibleName(LONG_TITLE);
        await expect(heading).toHaveCSS("-webkit-line-clamp", "2");
        await expectReadable(/^Waiting for Host to start$/);
        const largeTitle = await box(heading);
        const largePill = await box(status.locator(".."));
        expect(largePill.y).toBeGreaterThanOrEqual(
          largeTitle.y + largeTitle.height - 1,
        );
        const devices = guest.getByRole("button", {
          name: "Devices",
          exact: true,
        });
        await devices.tap();
        const deviceDialog = guest.getByRole("dialog", { name: "Devices" });
        await expect(deviceDialog).toBeVisible();
        await guest.keyboard.press("Escape");
        await expect(deviceDialog).toHaveCount(0);
        await status.scrollIntoViewIfNeeded();
        await ensureHostRecordCommand(host, projectPath, "Start", "recording");
        await expectReadable(/^\d+:\d{2} · Take 1$/);
        await ensureHostRecordCommand(host, projectPath, "Pause", "paused");
        await expectReadable(/^Paused · \d+:\d{2}$/);
      },
    );
  });
}

test("the live and paused status stays readable at 200% text on a narrow phone", async ({
  browser,
}) => {
  await inRoom(
    browser,
    { guest: phoneAt(320, 640), crowd: ["Ava"], title: LONG_TITLE },
    async ({ host, guest: producer, projectPath, room }) => {
      await joinAsProducer(producer, room.producer.token, "Pat");
      await producer.evaluate(() => {
        document.documentElement.style.fontSize = "32px";
      });

      const status = roomPill(producer);
      const expectReadableStatus = async (text: RegExp) => {
        await expect(status).toHaveText(text);
        expect(
          await status.evaluate((node) => node.scrollWidth - node.clientWidth),
        ).toBeLessThanOrEqual(1);
        await expect(status).toBeInViewport({ ratio: 1 });
      };

      await ensureHostRecordCommand(host, projectPath, "Start", "recording");
      await expectReadableStatus(/^\d+:\d{2} · Take 1$/);
      await ensureHostRecordCommand(host, projectPath, "Pause", "paused");
      await expectReadableStatus(/^Paused · \d+:\d{2}$/);
    },
  );
});

test.describe("record room on a phone", () => {
  for (const [width, titleText] of [
    [390, LONG_TITLE],
    [320, "aligned dialogue"],
  ] as const) {
    test(`${width}: every state keeps the title, the labelled dock, top tiles and the own tile`, async ({
      browser,
    }: {
      browser: Browser;
    }) => {
      test.slow();
      await inRoom(
        browser,
        {
          guest: phoneAt(width, width === 320 ? 640 : 844),
          title: width === 390 ? LONG_TITLE : undefined,
        },
        async ({ host, guest, projectPath, room }) => {
          let releasePrefix: () => void = () => {};
          let releaseTail: () => void = () => {};
          const prefixGate = new Promise<void>((resolve) => {
            releasePrefix = resolve;
          });
          const tailGate = new Promise<void>((resolve) => {
            releaseTail = resolve;
          });
          const ownPosts = new Map<number, Set<number>>();
          const postSizes = (segment: number) =>
            [...(ownPosts.get(segment) ?? [])].sort((a, b) => a - b);
          const ownAcked = new Set<number>();
          await guest.route(
            (url) => url.pathname.endsWith("/upload"),
            async (r) => {
              if (r.request().method() === "POST") {
                const query = new URL(r.request().url()).searchParams;
                const segment = Number(query.get("segment_index"));
                if (
                  query.get("take_index") === "0" &&
                  (segment === 0 || segment === 1)
                ) {
                  const sizes = ownPosts.get(segment) ?? new Set<number>();
                  sizes.add(r.request().postDataBuffer()?.length ?? 0);
                  ownPosts.set(segment, sizes);
                  await (segment === 0 ? prefixGate : tailGate);
                }
              }
              await r.continue();
            },
          );
          guest.on("response", async (response) => {
            if (
              response.request().method() !== "POST" ||
              !new URL(response.url()).pathname.endsWith("/upload") ||
              !response.ok()
            )
              return;
            const ack = (await response.json().catch(() => null)) as {
              take_index: number;
              segment_index: number;
              file_ack?: boolean;
            } | null;
            if (ack?.take_index === 0 && ack.file_ack)
              ownAcked.add(ack.segment_index);
          });
          const ownWavs = async () => (await recordingWavs(guest)) ?? [];
          const hasAudio = async (segment: number) =>
            (await ownWavs()).some(
              (wav) =>
                wav.path.endsWith(`/${segment}.wav`) &&
                wav.size > ONE_SECOND_KEEPER_WAV_BYTES,
            );
          // Layout does not change with the theme; this walk runs in the dark one.
          await guest.emulateMedia({ colorScheme: "dark" });
          await joinAsGuest(guest, room.guest.token, "Ava");

          await expectPhoneRoom(guest, titleText, width);
          await expectOwnTile(guest, "Ava");
          const pillWaiting = await box(roomPill(guest));
          expect(pillWaiting.x + pillWaiting.width).toBeLessThanOrEqual(width);

          await ensureHostRecordCommand(
            host,
            projectPath,
            "Start",
            "recording",
          );
          await expect(roomPill(guest)).toHaveText(/^\d+:\d{2} · Take \d+$/);
          await expectPhoneRoom(guest, titleText, width);
          await expectOwnTile(guest, "Ava");
          await roomTile(guest, "Ava").getByRole("button").tap();
          await expect(
            guest.getByRole("dialog", { name: "Devices" }),
          ).toBeVisible();
          await guest.keyboard.press("Escape");
          await expect(
            guest.getByRole("dialog", { name: "Devices" }),
          ).toBeHidden();

          const leave = guest.getByRole("button", { name: "Leave room" });
          await expect(leave).toHaveAttribute("aria-disabled", "true");
          await expect(leave.locator(".sys-dock-label")).toBeVisible();
          // Playwright treats aria-disabled as not enabled; a held Leave stays pressable on purpose.
          await leave.tap({ force: true });
          await expect(
            guest.locator(".sys-dock-hint", {
              hasText: "You can leave after this take.",
            }),
          ).toBeVisible();

          await expect.poll(() => hasAudio(0)).toBe(true);
          await ensureHostRecordCommand(host, projectPath, "Pause", "paused");
          await expect(roomPill(guest)).toContainText(/Paused/);
          await expectPhoneRoom(guest, titleText, width);

          await ensureHostRecordCommand(
            host,
            projectPath,
            "Resume",
            "recording",
          );
          await expect.poll(() => hasAudio(1)).toBe(true);
          await ensureHostRecordCommand(host, projectPath, "Stop", "stopped");
          try {
            await expect
              .poll(async () =>
                (await ownWavs())
                  .filter(
                    (wav) =>
                      wav.size > PCM_WAV_HEADER_BYTES &&
                      new DataView(
                        Uint8Array.from(wav.header).buffer,
                      ).getUint32(4, true) ===
                        wav.size - 8,
                  )
                  .map((wav) => wav.path.split("/").at(-1) ?? "")
                  .sort((a, b) => a.localeCompare(b)),
              )
              .toEqual(["0.wav", "1.wav"]);
            const wavs = await ownWavs();
            const prefix = wavs.find((wav) => wav.path.endsWith("/0.wav"));
            const tail = wavs.find((wav) => wav.path.endsWith("/1.wav"));
            if (!prefix || !tail) throw new Error("Missing finalized own WAVs");
            const pcmLengths = [
              prefix.size - PCM_WAV_HEADER_BYTES,
              tail.size - PCM_WAV_HEADER_BYTES,
            ];
            for (const pcm of pcmLengths)
              expect(pcm).toBeLessThanOrEqual(RECORD_UPLOAD_PART_PCM_BYTES);
            await expect
              .poll(() => postSizes(0))
              .toEqual([prefix.size - PCM_WAV_HEADER_BYTES]);
            expect(postSizes(1)).toEqual([]);
            expect([...ownAcked]).toEqual([]);
            await expect(roomPill(guest)).toHaveText("Saving · 0 of 1");
            await expectPhoneRoom(guest, titleText, width);
            const ownTile = roomTile(guest, "Ava");
            await expect(ownTile.locator(".sys-room-status")).toHaveText(
              "Saving",
            );
            await expect(ownTile.locator(".sys-room-saving")).toHaveCount(0);

            releasePrefix();
            await expect.poll(() => [...ownAcked]).toEqual([0]);
            await expect
              .poll(() => postSizes(1))
              .toEqual([tail.size - PCM_WAV_HEADER_BYTES]);
            expect(postSizes(0)).toEqual([prefix.size - PCM_WAV_HEADER_BYTES]);
            await expect(roomPill(guest)).toHaveText("Saving · 50%");
            await expectPhoneRoom(guest, titleText, width);
            await expectSaveLabelClearsRing(guest, "Ava", "Saving 50%");
          } finally {
            releasePrefix();
            releaseTail();
          }
          await expect
            .poll(() => [...ownAcked], { timeout: 60_000 })
            .toEqual([0, 1]);
          await expect(roomPill(guest)).toHaveText("Saved", {
            timeout: 60_000,
          });
          await expectTitleWhole(guest, titleText);
          await expectBrandSymbol(guest);
          await expectTilesUnderHeader(guest);
          await expectCueClearsAvatar(guest);
          await expectSaveLabelClearsRing(guest, "Ava", "Saved");
          const done = guest.getByRole("button", { name: "Done" });
          expect((await box(done)).height).toBeGreaterThanOrEqual(TOUCH_MIN);
          await expect(
            guest.getByRole("button", { name: /^Comments/ }),
          ).toHaveCount(1);
        },
      );
    });
  }

  for (const [width, height] of [
    [320, 640],
    [390, 844],
    [667, 375],
    [568, 320],
  ] as const) {
    test(`${width}x${height} with four people: the Devices cue never meets the avatar`, async ({
      browser,
    }: {
      browser: Browser;
    }) => {
      test.slow();
      await inRoom(
        browser,
        { guest: phoneAt(width, height), crowd: ["Bo", "Cy"] },
        async ({ host, guest, projectPath, room }) => {
          await joinAsGuest(guest, room.guest.token, "Ava");
          expect(await guest.locator(".sys-room-tile").count()).toBe(4);
          const landscape = width > height;
          await expect(guest.locator(".sys-room-view")).toHaveAttribute(
            "data-width",
            landscape ? "phone-landscape" : "phone",
          );
          for (const phase of ["waiting", "live"]) {
            if (phase === "live") {
              await ensureHostRecordCommand(
                host,
                projectPath,
                "Start",
                "recording",
              );
              await expect(roomPill(guest)).toHaveText(
                /^\d+:\d{2} · Take \d+$/,
              );
            }
            await expect(
              roomTile(guest, "Ava").getByText("(you)"),
            ).toBeVisible();
            if (landscape) {
              // The tiles are too small for a cue beside the avatar.
              await expect(guest.locator(".sys-room-devices")).toBeHidden();
            } else {
              await expect(guest.locator(".sys-room-devices")).toBeVisible();
            }
            await expectCueClearsAvatar(guest);
          }
        },
      );
    });
  }

  test("a producer's phone dock is Comment and Leave, labelled, with the peek as the door", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.slow();
    await inRoom(
      browser,
      { guest: phoneAt(390) },
      async ({ host, guest, projectPath, room }) => {
        await joinAsProducer(guest, room.producer.token, "Pat");
        // Only Leave shows while waiting; the dock must not jump when the take starts.
        await expectLabelledDock(guest);
        await expect(dockButtons(guest)).toHaveText(["Leave"]);
        await ensureHostRecordCommand(host, projectPath, "Start", "recording");
        await expect(roomPill(guest)).toHaveText(/^\d+:\d{2} · Take \d+$/);
        await expectBrandSymbol(guest);
        await expectLabelledDock(guest);
        await expect(dockButtons(guest)).toHaveText(["Comment", "Leave"]);
      },
    );
  });

  for (const width of [360, 320]) {
    test(`${width}: the host studio on a phone keeps its own header and centred tiles, and words its dock`, async ({
      browser,
    }: {
      browser: Browser;
    }) => {
      await inRoom(
        browser,
        { host: phoneAt(width) },
        async ({ host, guest, room }) => {
          await joinAsGuest(guest, room.guest.token, "Ava");
          const view = host.locator(".sys-room-view[data-embedded]");
          await expect(view).toBeVisible();
          await expect(view.locator(".sys-room-view-symbol")).toHaveCount(0);
          await expect(view.locator(".sys-room-devices")).toHaveCount(0);
          const gap = await view
            .locator(".sys-room-view-grid")
            .evaluate((grid) =>
              Number.parseFloat(getComputedStyle(grid).marginTop),
            );
          expect(
            gap,
            "the host grid keeps its vertical centring",
          ).toBeGreaterThan(0);

          const labels = view.locator(".sys-dock .sys-dock-label");
          await expect(labels.first()).toBeVisible();
          await expect(labels).toContainText(["Mute", "More"]);
          const hint = view.locator(".sys-dock .sys-record-hint");
          await expect(hint).toHaveText("Record");

          const overflow = await host.evaluate(
            () => document.documentElement.scrollWidth - innerWidth,
          );
          expect(overflow, "no horizontal page overflow").toBeLessThanOrEqual(
            0,
          );
          const boxes = [];
          const count = await labels.count();
          for (let i = 0; i < count; i += 1) {
            boxes.push(await box(labels.nth(i)));
          }
          boxes.push(await box(hint));
          for (const [i, item] of boxes.entries()) {
            expect(
              item.x,
              `word ${i} starts inside the viewport`,
            ).toBeGreaterThanOrEqual(0);
            expect(
              item.x + item.width,
              `word ${i} ends inside the viewport`,
            ).toBeLessThanOrEqual(width);
            for (const other of boxes.slice(i + 1)) {
              const apart =
                item.x + item.width <= other.x + 0.5 ||
                other.x + other.width <= item.x + 0.5 ||
                item.y + item.height <= other.y + 0.5 ||
                other.y + other.height <= item.y + 0.5;
              expect(apart, "dock words do not overlap").toBe(true);
            }
          }
          const disc = await box(view.getByRole("button", { name: "Record" }));
          const mute = await box(view.getByRole("button", { name: "Mute" }));
          const word = await box(hint);
          expect(
            word.y,
            "the Record word sits under its disc",
          ).toBeGreaterThanOrEqual(disc.y + disc.height - 1);
          expect(
            Math.abs(disc.y + disc.height - (mute.y + mute.height)),
            "the Record disc and Mute share the first row",
          ).toBeLessThanOrEqual(1);
        },
      );
    });
  }

  for (const [width, height, name] of [
    [360, 844, "Ava"],
    [667, 375, "Ava"],
    [667, 375, "Alexandria Bartholomew-Featherstonehaugh"],
    [812, 375, "Ava"],
    [812, 375, "Alexandria Bartholomew-Featherstonehaugh"],
  ] as const) {
    test(`${width}x${height}: Record's start confirm for ${name.length > 10 ? "a long name" : "a short name"} names them and leaves every control reachable`, async ({
      browser,
    }: {
      browser: Browser;
    }) => {
      await inRoom(
        browser,
        { host: phoneAt(width, height) },
        async ({ host, guest, room }) => {
          await openRecordLink(guest, room.guest.token);
          await fillDisplayNameField(guest, name);
          await guest.getByRole("button", { name: "Allow microphone" }).click();
          const view = host.locator(".sys-room-view[data-embedded]");
          // A phone takes the row dock upright and the right-edge rail sideways; from 768 px it is the desktop one.
          await expect(view).toHaveAttribute(
            "data-width",
            width < 768
              ? width > height
                ? "phone-landscape"
                : "phone"
              : "desktop",
          );
          const record = view.getByRole("button", { name: "Record" });
          await expect(record).toHaveAccessibleDescription(
            `${name} hasn't joined and won't be recorded.`,
          );
          await expect(record).toBeEnabled();
          const expectInViewport = async (targets: Locator[]) => {
            for (const target of targets) {
              const found = await box(target);
              expect(found.x).toBeGreaterThanOrEqual(0);
              expect(found.y).toBeGreaterThanOrEqual(0);
              expect(found.x + found.width).toBeLessThanOrEqual(width);
              expect(found.y + found.height).toBeLessThanOrEqual(height);
            }
          };
          await expectInViewport([
            record,
            view.getByRole("button", { name: "Mute" }),
            view.getByRole("button", { name: "More" }),
          ]);
          await record.click();
          const prompt = view.getByRole("group", {
            name: `${name} hasn't joined and won't be recorded.`,
          });
          const wait = prompt.getByRole("button", { name: "Wait" });
          const start = prompt.getByRole("button", {
            name: `Start without ${name}`,
          });
          await expect(wait).toBeFocused();
          await expectInViewport([prompt, wait, start]);
          for (const button of [wait, start]) {
            await button.click({ trial: true });
          }
          await wait.click();
          await expect(prompt).toHaveCount(0);
          await expect(record).toBeFocused();
        },
      );
    });
  }

  test("1280: the guest keeps the wordmark and the Comments toggle, tiles stay centred, own tile reads you", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await inRoom(browser, { guest: LAPTOP }, async ({ guest, room }) => {
      await joinAsGuest(guest, room.guest.token, "Ava");
      await expect(page(guest).wordmark).toBeVisible();
      await expect(page(guest).symbol).toBeHidden();
      const toggle = guest.getByRole("button", {
        name: /^Comments(, \d+ unread)?$/,
      });
      await expect(toggle).toBeVisible();
      await expect(guest.locator(".sys-dock-label")).toHaveCount(0);
      const tileTop = (await box(guest.locator(".sys-room-tile").first())).y;
      const headerBottom =
        (await box(header(guest))).y + (await box(header(guest))).height;
      expect(tileTop - headerBottom).toBeGreaterThan(100);
      await expectOwnTile(guest, "Ava");
      await expect(toggle).toHaveAttribute("aria-pressed", "false");
      await toggle.click();
      await expect(
        guest.getByRole("complementary", { name: "Comments", exact: true }),
      ).toBeVisible();
      await expect(toggle).toHaveAttribute("aria-pressed", "true");
    });
  });

  test("390x844 phone join receives no-store ice_servers and leaks zero ICE/TURN credentials to DOM, storage, or console", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await inRoom(
      browser,
      { guest: phoneAt(390, 844) },
      async ({ guest, room }) => {
        const consoleLines: string[] = [];
        guest.on("console", (msg) => consoleLines.push(msg.text()));

        let bootCacheControl: string | null = null;
        let bootIceServers: Array<{
          urls?: string | string[];
          username?: string;
          credential?: string;
        }> | null = null;

        const bootResponsePromise = guest.waitForResponse(
          (res) =>
            res.url().includes(`/api/rec/${room.guest.token}/bootstrap`) &&
            res.status() === 200,
        );

        await joinAsGuest(guest, room.guest.token, "Ava");
        const bootResponse = await bootResponsePromise;
        bootCacheControl = bootResponse.headers()["cache-control"] ?? null;
        const bootBody = (await bootResponse.json()) as {
          ice_servers?: Array<{
            urls?: string | string[];
            username?: string;
            credential?: string;
          }>;
        };
        bootIceServers = bootBody.ice_servers ?? null;

        expect(bootCacheControl).toBe("no-store");
        expect(Array.isArray(bootIceServers)).toBe(true);
        expect(bootIceServers?.length ?? 0).toBeGreaterThan(0);

        const refreshRes = await guest.request.get(
          `/api/rec/${encodeURIComponent(room.guest.token)}/ice-servers`,
        );
        expect(refreshRes.status()).toBe(200);
        expect(refreshRes.headers()["cache-control"]).toBe("no-store");
        const refreshBody = (await refreshRes.json()) as {
          ice_servers?: unknown[];
        };
        expect(Array.isArray(refreshBody.ice_servers)).toBe(true);
        expect(refreshBody.ice_servers?.length ?? 0).toBeGreaterThan(0);

        await expectOwnTile(guest, "Ava");

        const leakSurface = await guest.evaluate(() => ({
          domText: document.body.innerText,
          localStorageDump: JSON.stringify(Object.entries(localStorage)),
          sessionStorageDump: JSON.stringify(Object.entries(sessionStorage)),
        }));
        const allText = [
          leakSurface.domText,
          leakSurface.localStorageDump,
          leakSurface.sessionStorageDump,
          consoleLines.join("\n"),
        ].join("\n");

        for (const entry of bootIceServers ?? []) {
          const urls = Array.isArray(entry.urls)
            ? entry.urls
            : entry.urls
              ? [entry.urls]
              : [];
          for (const url of urls) {
            expect(allText).not.toContain(url);
          }
          if (entry.username) {
            expect(allText).not.toContain(entry.username);
          }
          if (entry.credential) {
            expect(allText).not.toContain(entry.credential);
          }
        }
        expect(leakSurface.localStorageDump).not.toContain("ice_servers");
        expect(leakSurface.sessionStorageDump).not.toContain("ice_servers");
      },
    );
  });
});

function page(p: Page) {
  return {
    wordmark: p.locator(".sys-room-view-wordmark"),
    symbol: p.locator(".sys-room-view-symbol"),
  };
}
