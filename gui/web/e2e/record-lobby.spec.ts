import { access, readFile } from "node:fs/promises";
import path from "node:path";
import {
  type Browser,
  type BrowserContextOptions,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import { PCM_WAV_HEADER_BYTES } from "../src/audio/wavHeader";
import { KEEPER_OPFS_ROOT } from "../src/record/keeper/opfsPath";
import type { SegmentAckRow } from "../src/record/saveStatus";
import { deferred } from "../src/test/deferred";
import { expectSurfaceAxeClean } from "./axe";
import {
  keeperWavBytes,
  ONE_SECOND_KEEPER_PCM_BYTES,
  ONE_SECOND_KEEPER_WAV_BYTES,
  recordingWavs,
} from "./keeperOpfs";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import { LAPTOP, PHONE } from "./recordLiveTake";
import {
  clickHostTransport,
  createRecordRoom,
  ensureHostRecordCommand,
  expectNoGuestJoining,
  fillDisplayNameField,
  HOST_PARTICIPANT_ID,
  hostRecordSnapshot,
  joinAsGuest,
  joinAsProducer,
  joinNameField,
  markSharecutE2e,
  openHostDevices,
  openHostMore,
  openHostRecordRoom,
  openRecordLink,
  openRoomComments,
  readSavedProject,
  recordLinkPath,
  recordParticipantId,
  roomAlertSlot,
  roomLinkFragment,
  roomPill,
  roomTile,
  startHostTake,
  stopHostTake,
  waitForSegmentsAcked,
  waitForTakeLanded,
} from "./recordRoom";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import { settleSheet } from "./sheetSettle";
import {
  collapsePlayer,
  expandPlayer,
  goToStage,
  openPanel,
  openProject,
  openProjectMenu,
  phone,
  stageTab,
} from "./stageNav";
import { trackHeaderButton } from "./trackHeader";
import { withBrowserPages } from "./twoBrowserPages";

const LIVE_PILL = /^\d+:\d{2} · Take \d+$/;
const SAVING_OR_SAVED_PILL = /^(Saving · |Saved$)/;

async function enableRoomTonePcmHarness(page: Page): Promise<void> {
  await page.addInitScript(() => {
    (
      window as unknown as { __SHARECUT_E2E_ROOM_TONE_PCM?: boolean }
    ).__SHARECUT_E2E_ROOM_TONE_PCM = true;
  });
}

async function roomToneUploads(host: Page, projectPath: string) {
  const response = await host.request.get("/api/record/upload", {
    params: { path: projectPath },
  });
  expect(response.ok(), await response.text()).toBeTruthy();
  const result = (await response.json()) as {
    room_tone_status: Array<{
      participant_id: string;
      file_ack: boolean;
      file_sha256: string | null;
      landed: boolean;
    }>;
  };
  return result.room_tone_status;
}

async function keepTabOpen(page: Page): Promise<void> {
  await page.evaluate(() => {
    window.close = () => {};
  });
}

async function beforeUnloadIsBlocked(page: Page): Promise<boolean> {
  return page.evaluate(() => {
    const event = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  });
}

async function roomToneWav(page: Page): Promise<{
  header: number[];
  size: number;
}> {
  const wav = (await recordingWavs(page))?.find((w) =>
    w.path.includes("/room-tone/"),
  );
  if (!wav) {
    throw new Error("room-tone WAV was not saved in OPFS");
  }
  return { header: wav.header, size: wav.size };
}

async function seedSparseRecoveryKeepers(
  page: Page,
  sessionId: string,
  takeIndex: number,
  participantId: string,
): Promise<void> {
  await page.evaluate(
    async ({ rootName, sessionId, takeIndex, participantId }) => {
      let dir = await navigator.storage.getDirectory();
      for (const part of [
        rootName,
        sessionId,
        String(takeIndex),
        participantId,
      ]) {
        dir = await dir.getDirectoryHandle(part, { create: true });
      }
      // Interleave with the recorded segment 0, which may already have
      // landed and been reclaimed (only its completion .json remains). Index 2
      // is left genuinely missing so the error counts only lost audio.
      const exists = async (name: string): Promise<boolean> => {
        try {
          await dir.getFileHandle(name);
          return true;
        } catch {
          return false;
        }
      };
      // Start→Stop can race the first segment write, leaving segment 0 with
      // neither a WAV nor a completion marker; seed it so only 2 is missing.
      const segment0Recorded =
        (await exists("0.wav")) || (await exists("0.json"));
      // Seeded WAVs have no completion metadata: they model segments cut off
      // mid-write, which upload leaves alone once capture has settled and
      // recovery exports with a `-partial` label.
      for (const index of segment0Recorded ? [1, 3] : [0, 1, 3]) {
        const handle = await dir.getFileHandle(`${index}.wav`, {
          create: true,
        });
        const writer = await handle.createWritable();
        await writer.write(new Uint8Array(52));
        await writer.close();
      }
    },
    { rootName: KEEPER_OPFS_ROOT, sessionId, takeIndex, participantId },
  );
}

/**
 * Click `trigger` and check the zip it downloads. `revealNotice` opens the
 * place the "Downloaded N …; 1 missing segment" line lands: the host's More
 * sheet already shows it, the guest's room keeps it behind the alert chip.
 */
async function expectRecoveryDownloads(
  page: Page,
  trigger: Locator,
  revealNotice?: () => Promise<void>,
): Promise<void> {
  const downloads: Array<{ name: string; path: Promise<string> }> = [];
  page.on("download", (download) =>
    downloads.push({
      name: download.suggestedFilename(),
      path: download.path(),
    }),
  );
  await trigger.click();
  await expect.poll(() => downloads.length).toBe(1);
  expect(downloads[0]?.name).toMatch(/^full-quality-recordings-p_.*\.zip$/);
  const archive = await readFile(await downloads[0]!.path);
  expect(archive.readUInt32LE(0)).toBe(0x0403_4b50);
  expect(
    archive.includes(Buffer.from("full-quality-take-1-segment-2-partial.wav")),
  ).toBe(true);
  expect(
    archive.includes(Buffer.from("full-quality-take-1-segment-4-partial.wav")),
  ).toBe(true);
  // Segment 0 is exported if still local or skipped if reclaimed after
  // landing; either way only the never-written segment 2 is missing.
  await revealNotice?.();
  await expect(
    page.getByText(
      /Downloaded [23] full-quality recordings; 1 missing segment /,
    ),
  ).toBeVisible();
}

test.use({
  launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] },
});

test.describe("record lobby", () => {
  test("host and guest can download surviving full-quality recordings in Chromium", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      const hostCtx = await browser.newContext({ acceptDownloads: true });
      const guestCtx = await browser.newContext({ acceptDownloads: true });
      const host = await hostCtx.newPage();
      const guest = await guestCtx.newPage();
      try {
        await markSharecutE2e(host);
        await openProject(host, projectPath, { query: "&e2e=1" });
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath);
        await markSharecutE2e(guest);
        await joinAsGuest(guest, room.guest.token, "Ava");
        await ensureHostRecordCommand(host, projectPath, "Start", "recording");
        await ensureHostRecordCommand(host, projectPath, "Stop", "stopped");
        await expect(roomPill(guest)).toHaveText(/^Saving|^Saved/);

        const state = await hostRecordSnapshot(host, projectPath);
        const guestId = await recordParticipantId(host, projectPath, "Ava");
        await seedSparseRecoveryKeepers(
          guest,
          state.session_id,
          state.take_index,
          guestId,
        );
        await seedSparseRecoveryKeepers(
          host,
          state.session_id,
          state.take_index,
          "p_host",
        );
        await guest.reload();
        await openHostMore(await openHostRecordRoom(host));
        // The seeded partial segments leave the guest on "Saving stopped",
        // whose second action saves a copy.
        await expect(roomPill(guest)).toHaveText("Saving stopped");
        await expectRecoveryDownloads(
          guest,
          guest.getByRole("button", { name: "Save a copy" }),
          async () => {
            await guest.getByRole("button", { name: "1 more alert" }).click();
          },
        );
        await expectRecoveryDownloads(
          host,
          host.getByRole("button", { name: "Download full-quality recording" }),
        );
      } finally {
        await hostCtx.close();
        await guestCtx.close();
      }
    });
  });

  test("guest consent unlocks host Start; producer is not recorded", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [{}, {}, {}],
        async ([host, guest, producer]) => {
          const project = encodeURIComponent(projectPath);
          await markSharecutE2e(host);
          await host.goto(`/?project=${project}&e2e=1`);
          await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
          const room = await createRecordRoom(host, projectPath);

          const roomDlg = await openHostRecordRoom(host);
          await expect(
            roomDlg.getByRole("button", { name: "Record", exact: true }),
          ).toBeVisible();
          await expect(
            roomDlg.getByText(/No guest has joined yet/),
          ).toHaveCount(0);
          await expect(
            roomDlg.getByRole("button", { name: "Copy guest link" }),
          ).toHaveCount(0);

          await markSharecutE2e(guest);
          const heldRoomFrames: Array<string | Buffer> = [];
          let roomFramesReleased = false;
          let releaseRoomFrames: () => void = () => {};
          await guest.routeWebSocket(/\/api\/rec\/[^/]+\/ws/, (socket) => {
            const server = socket.connectToServer();
            socket.onMessage((message) => server.send(message));
            server.onMessage((message) => {
              if (roomFramesReleased) {
                socket.send(message);
              } else {
                heldRoomFrames.push(message);
              }
            });
            releaseRoomFrames = () => {
              roomFramesReleased = true;
              for (const message of heldRoomFrames) socket.send(message);
              heldRoomFrames.length = 0;
            };
          });
          await guest.addInitScript(() => {
            Object.defineProperty(window, "__gumCalled", {
              value: false,
              writable: true,
            });
            const md = navigator.mediaDevices;
            if (md) {
              const orig = md.getUserMedia.bind(md);
              md.getUserMedia = async (constraints) => {
                (window as unknown as { __gumCalled: boolean }).__gumCalled =
                  true;
                return orig(constraints);
              };
            }
          });
          await guest.setViewportSize({ width: 360, height: 740 });
          await openRecordLink(guest, room.guest.token);
          // The sheet opens before the room's first frames arrive; a name typed
          // now must survive them.
          const allow = guest.getByRole("button", { name: "Allow microphone" });
          await expect(allow).toBeVisible();
          await fillDisplayNameField(guest, "Ava");
          releaseRoomFrames();
          await expect(joinNameField(guest)).toHaveValue("Ava");
          const sheetControls = await guest
            .locator(".sys-join-dialog .ui-control")
            .evaluateAll((elements) =>
              elements.map((element) => element.getBoundingClientRect().height),
            );
          expect(sheetControls.length).toBeGreaterThan(0);
          for (const height of sheetControls)
            expect(height).toBeGreaterThanOrEqual(TOUCH_MIN);
          const join = guest.getByRole("button", { name: "Join and record" });
          await expect(
            roomDlg.getByText("Ava", { exact: true }).first(),
          ).toBeVisible();
          const record = roomDlg.getByRole("button", {
            name: "Record",
            exact: true,
          });
          await expect(record).toBeEnabled();
          await record.click();
          const prompt = roomDlg
            .locator(".ui-inline-confirm-prompt")
            .getByText("Ava hasn't joined and won't be recorded.");
          await expect(prompt).toBeVisible();
          await roomDlg
            .getByRole("button", { name: "Wait", exact: true })
            .click();
          await expect(prompt).toBeHidden();
          await expect(join).toBeDisabled();
          expect(
            await guest.evaluate(
              () =>
                (window as unknown as { __gumCalled?: boolean }).__gumCalled,
            ),
          ).toBe(false);
          await allow.click();
          await expect(guest.locator(".sys-join-meter")).toBeAttached();
          await expect(join).toBeDisabled();
          const headphones = guest.getByRole("button", {
            name: "I'm wearing headphones",
          });
          await headphones.click();
          await expect(headphones).toHaveAttribute("aria-pressed", "true");
          await expect(join).toBeEnabled();
          await join.click();
          await expect(join).toBeHidden();
          await expect(roomPill(guest)).toHaveText(/^Waiting for .+ to start$/);
          await expect(roomTile(guest, "Ava")).toBeVisible();
          await expect(
            roomDlg.getByRole("button", { name: "Record", exact: true }),
          ).toBeEnabled();

          await markSharecutE2e(producer);
          await producer.addInitScript(() => {
            Object.defineProperty(window, "__gumCalled", {
              value: false,
              writable: true,
            });
            const md = navigator.mediaDevices;
            if (md) {
              const orig = md.getUserMedia.bind(md);
              md.getUserMedia = async (constraints) => {
                (window as unknown as { __gumCalled: boolean }).__gumCalled =
                  true;
                return orig(constraints);
              };
            }
          });
          await openRecordLink(producer, room.producer.token);
          await expect(
            producer.getByRole("button", { name: "Join to listen" }),
          ).toBeVisible();
          await expect(
            producer.getByRole("button", { name: "Allow microphone" }),
          ).toHaveCount(0);
          await fillDisplayNameField(producer, "Pat");
          await producer
            .getByRole("button", { name: "Join to listen" })
            .click();
          await expect(roomPill(producer)).toHaveText(
            /^Waiting for .+ to start$/,
          );
          await expect(
            host.getByRole("list", { name: "Listening" }).getByText("Pat"),
          ).toBeVisible();
          const gumCalled = await producer.evaluate(
            () => (window as unknown as { __gumCalled?: boolean }).__gumCalled,
          );
          expect(gumCalled).toBe(false);
          await expect(
            roomDlg.getByRole("button", { name: "Record", exact: true }),
          ).toBeEnabled();
          await expect(guest.getByText("Hearing the room.")).toBeVisible({
            timeout: 15_000,
          });
          await expect
            .poll(async () =>
              guest.evaluate(
                () =>
                  (window as unknown as { __recordSignalCount?: number })
                    .__recordSignalCount ?? 0,
              ),
            )
            .toBeGreaterThan(0);
          await expect(producer.getByText("Hearing the room.")).toBeVisible({
            timeout: 30_000,
          });
          await expect(roomDlg.getByText("Hearing the room.")).toBeVisible({
            timeout: 15_000,
          });

          await startHostTake(host, roomDlg, projectPath);
          await expect(
            roomDlg.getByText(/^\d+:\d{2} · Take \d+$/),
          ).toBeVisible();
          await expect(roomPill(guest)).toHaveText(LIVE_PILL);
          await expect(roomPill(producer)).toHaveText(LIVE_PILL);
          await expect(
            guest.getByText("Recording in full quality on this device."),
          ).toBeVisible();
          await expect(guest.getByText("Hearing the room.")).toBeVisible();
          await expect(producer.getByText("Hearing the room.")).toBeVisible();
          await expect(roomDlg.getByText("Hearing the room.")).toBeVisible();
          await expect(
            roomDlg.getByText("Recording in full quality on this device."),
          ).toBeVisible();
          for (const page of [host, guest]) {
            expect(await beforeUnloadIsBlocked(page)).toBe(true);
          }
          const guestUrl = guest.url();
          const unloadDialog = guest.waitForEvent("dialog");
          const reload = guest
            .evaluate(() => window.location.reload())
            .catch(() => {});
          const dialog = await unloadDialog;
          expect(dialog.type()).toBe("beforeunload");
          await dialog.dismiss();
          await reload;
          expect(guest.url()).toBe(guestUrl);
          await expect(roomPill(guest)).toHaveText(LIVE_PILL);
          await expect(
            guest.getByText("Recording in full quality on this device."),
          ).toBeVisible();
          await expect(
            producer.getByText("Recording in full quality on this device."),
          ).toHaveCount(0);
          await expect
            .poll(async () => roomPill(guest).innerText(), {
              timeout: 8_000,
            })
            .not.toBe("0:00 · Take 1");

          await clickHostTransport(
            host,
            roomDlg.getByRole("button", { name: "Pause take", exact: true }),
            projectPath,
            "Pause",
            "paused",
          );
          await expect(roomPill(guest)).toHaveText(/^Paused · \d+:\d{2}$/);
          await expect.poll(() => beforeUnloadIsBlocked(guest)).toBe(false);
          await expect(guest.getByText("Hearing the room.")).toBeVisible();
          await expect
            .poll(async () => keeperWavBytes(guest), { timeout: 8_000 })
            .toBeGreaterThanOrEqual(44);
          await clickHostTransport(
            host,
            roomDlg.getByRole("button", {
              name: "Resume recording",
              exact: true,
            }),
            projectPath,
            "Resume",
            "recording",
          );
          await expect(roomPill(guest)).toHaveText(LIVE_PILL);
          await expect(guest.getByText("Hearing the room.")).toBeVisible();
          await stopHostTake(host, roomDlg, projectPath);
          await expect(roomPill(guest)).toHaveText(SAVING_OR_SAVED_PILL);

          await expect.poll(() => beforeUnloadIsBlocked(guest)).toBe(false);
          const unexpectedUnloadDialog = guest
            .waitForEvent("dialog", { timeout: 1_000 })
            .then(() => true)
            .catch(() => false);
          await guest.reload();
          expect(await unexpectedUnloadDialog).toBe(false);
          // Consent lives in the room, so a guest back after Stop sees the
          // saved take, not the Join sheet.
          await expect(roomPill(guest)).toHaveText("Saved", {
            timeout: 30_000,
          });
          await expect(
            guest.getByRole("button", { name: "Join and record" }),
          ).toHaveCount(0);
          await expectSurfaceAxeClean(guest, "body");
          await expectSurfaceAxeClean(producer, "body");
        },
      );
    });
  });

  test("guest cannot join after mic loss and can reconnect", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      const hostCtx = await browser.newContext();
      const guestCtx = await browser.newContext();
      const host = await hostCtx.newPage();
      const guest = await guestCtx.newPage();
      try {
        await markSharecutE2e(host);
        await openProject(host, projectPath, { query: "&e2e=1" });
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath);
        await markSharecutE2e(guest);
        await guest.addInitScript(() => {
          const devices = navigator.mediaDevices;
          const original = devices.getUserMedia.bind(devices);
          devices.getUserMedia = async (constraints) => {
            const stream = await original(constraints);
            if ((window as unknown as { __denyMic?: boolean }).__denyMic) {
              for (const track of stream.getAudioTracks()) track.stop();
              return stream;
            }
            (
              window as unknown as { __testMicTrack?: MediaStreamTrack }
            ).__testMicTrack = stream.getAudioTracks()[0];
            return stream;
          };
        });
        await openRecordLink(guest, room.guest.token);
        await fillDisplayNameField(guest, "Ava");
        await guest.getByRole("button", { name: "Allow microphone" }).click();
        await guest
          .getByRole("button", { name: "I'm wearing headphones" })
          .click();
        const join = guest.getByRole("button", { name: "Join and record" });
        await expect(join).toBeEnabled();

        await guest.evaluate(() => {
          (window as unknown as { __denyMic?: boolean }).__denyMic = true;
          const track = (
            window as unknown as { __testMicTrack?: MediaStreamTrack }
          ).__testMicTrack;
          if (!track) {
            throw new Error("microphone track was not captured");
          }
          track.stop();
          // Browser stop() is intentional and does not itself emit ended.
          track.dispatchEvent(new Event("ended"));
        });
        await expect(
          guest.getByText("Your microphone isn't available.", { exact: true }),
        ).toBeVisible();
        await expect(
          guest.getByText("Microphone disconnected.", { exact: true }),
        ).toBeVisible();
        await expect(join).toBeDisabled();
        await guest.evaluate(() => {
          (window as unknown as { __denyMic?: boolean }).__denyMic = false;
        });
        await guest.getByRole("button", { name: "Retry microphone" }).click();
        await expect(join).toBeEnabled();
      } finally {
        await hostCtx.close();
        await guestCtx.close();
      }
    });
  });

  test("host sees mic loss after closing the active record room", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [{}, {}], async ([host, guest]) => {
        await markSharecutE2e(host);
        await host.addInitScript(() => {
          const original = navigator.mediaDevices.getUserMedia.bind(
            navigator.mediaDevices,
          );
          navigator.mediaDevices.getUserMedia = async (constraints) => {
            const denies = window as unknown as { __denyHostRetry?: number };
            if ((denies.__denyHostRetry ?? 0) > 0) {
              denies.__denyHostRetry = (denies.__denyHostRetry ?? 0) - 1;
              throw new DOMException("Permission denied", "NotAllowedError");
            }
            const stream = await original(constraints);
            (
              window as unknown as { __testHostMicTrack?: MediaStreamTrack }
            ).__testHostMicTrack = stream.getAudioTracks()[0];
            return stream;
          };
        });
        await openProject(host, projectPath, { query: "&e2e=1" });
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath);
        const roomDlg = await openHostRecordRoom(host);

        await markSharecutE2e(guest);
        await joinAsGuest(guest, room.guest.token, "Ava");
        await expect(
          roomDlg.getByRole("button", { name: "Record", exact: true }),
        ).toBeEnabled();
        await startHostTake(host, roomDlg, projectPath);
        await expect(
          roomDlg.getByText("Recording in full quality on this device."),
        ).toBeVisible();
        await goToStage(host, "edit");
        await expect(roomDlg).toBeHidden();
        // The Stage bar's Record tab carries the live pill while a take is on.
        const recTab = stageTab(host, "record");
        await expect(recTab).toHaveAccessibleName(/^Record Live\b/);
        await expect(recTab.locator(".sys-stage-badge--pill")).toBeVisible();
        await host.setViewportSize({ width: 390, height: 844 });
        await phone.showTimeline(host);
        const header = host.locator(".stage-frame-header");
        const player = host.getByRole("group", { name: "Player", exact: true });
        const audition = player.getByRole("group", { name: "Audition" });
        const tabs = host
          .getByRole("tablist", { name: "Stages" })
          .getByRole("tab");
        const invite = header.getByRole("button", {
          name: "Invite",
          exact: true,
        });
        const palette = header.getByRole("button", {
          name: "Commands and shortcuts",
          exact: true,
        });
        for (const width of [390, 320]) {
          await host.setViewportSize({ width, height: 844 });
          await expect(recTab).toHaveAccessibleName(/^Record Live\b/);
          await expect(recTab.locator(".sys-stage-badge--pill")).toBeVisible();
          await expect(tabs).toHaveCount(5);
          await expect(
            player.getByRole("button", { name: "Play", exact: true }),
          ).toBeInViewport({ ratio: 1 });
          await expect(
            player.getByRole("button", { name: /Expand player$/ }),
          ).toBeInViewport({ ratio: 1 });

          // A phone host header never renders its right side (b3a2b897c):
          // Invite and Commands and shortcuts live in the Project menu.
          await expect(invite).toBeHidden();
          await expect(palette).toBeHidden();
          const projectMenu = await openProjectMenu(host);
          await expect(
            projectMenu.getByRole("menuitem", { name: "Invite", exact: true }),
          ).toBeInViewport({ ratio: 1 });
          await host.keyboard.press("Escape");
          await expect(projectMenu).toBeHidden();
          if (width === 390) {
            await expect(audition).toBeVisible();
          } else {
            // Since 12f4dc987, A/B stays visible below 22rem whenever measured fit < 8.
            await expect(audition).toBeVisible();
            const hearA = audition.getByRole("button", {
              name: /^(A )?Original$/,
            });
            const hearB = audition.getByRole("button", {
              name: /^(B )?Edited$/,
            });
            await expect(hearB).toHaveAttribute("aria-pressed", "true");
            await hearA.click();
            await expect(hearA).toHaveAttribute("aria-pressed", "true");
            await expect(hearB).toHaveAttribute("aria-pressed", "false");
            await hearB.click();
            await expect(hearB).toHaveAttribute("aria-pressed", "true");
            await expect(hearA).toHaveAttribute("aria-pressed", "false");
          }

          // Hear options is a 1 px clipped control at the narrowest fit
          // levels (system.css .sys-player-hear-more); the A/B pair carries it.
          const controls = header
            .getByRole("button")
            .or(player.getByRole("button"))
            .or(tabs)
            .and(host.locator(":not(.sys-player-hear-more)"));
          for (const control of await controls.all()) {
            await expect(control, `phone width ${width}px`).toBeInViewport({
              ratio: 1,
            });
          }
        }
        const expanded = await expandPlayer(host);
        for (const name of [
          "Back 15 seconds",
          "Forward 15 seconds",
          "Comment",
        ]) {
          await expect(
            expanded.getByRole("button", { name, exact: true }),
          ).toBeInViewport({ ratio: 1 });
        }
        await collapsePlayer(host);

        await host.evaluate(() => {
          // Two refusals: the silent re-acquire after the track ends (1e56104b9)
          // spends the first; the Reconnect mic press meets the second.
          (window as unknown as { __denyHostRetry?: number }).__denyHostRetry =
            2;
          const track = (
            window as unknown as { __testHostMicTrack?: MediaStreamTrack }
          ).__testHostMicTrack;
          if (!track) {
            throw new Error("host microphone track was not captured");
          }
          track.stop();
          track.dispatchEvent(new Event("ended"));
        });
        await expect(recTab.locator(".sys-stage-badge")).toBeVisible();
        await goToStage(host, "record");
        // Record's alerts show in the frame alert slot, above the stage.
        const alert = roomAlertSlot(host);
        await expect(alert.getByText("Your mic stopped.")).toBeVisible();
        await alert.getByRole("button", { name: "Reconnect mic" }).click();
        await expect(
          host.getByText(/Microphone is blocked for this site/),
        ).toBeVisible();
        await alert.getByRole("button", { name: "Reconnect mic" }).click();
        await expect(alert.getByText("Your mic stopped.")).toBeHidden();
        await expect(
          host.getByText(/Microphone is blocked for this site/),
        ).toBeHidden();
      });
    });
  });

  test("guest room reflects mic loss, retry, recovery, and Stop", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [{}, {}], async ([host, guest]) => {
        await markSharecutE2e(host);
        await openProject(host, projectPath, { query: "&e2e=1" });
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath);
        const roomDlg = await openHostRecordRoom(host);

        await markSharecutE2e(guest);
        await guest.addInitScript(() => {
          const original = navigator.mediaDevices.getUserMedia.bind(
            navigator.mediaDevices,
          );
          navigator.mediaDevices.getUserMedia = async (constraints) => {
            const state = window as unknown as {
              __denyGuestRetry?: boolean;
              __releaseGuestRetry?: () => void;
              __testGuestMicTrack?: MediaStreamTrack;
            };
            if (state.__denyGuestRetry) {
              state.__denyGuestRetry = false;
              return new Promise<MediaStream>((_resolve, reject) => {
                state.__releaseGuestRetry = () =>
                  reject(
                    new DOMException("Permission denied", "NotAllowedError"),
                  );
              });
            }
            const stream = await original(constraints);
            state.__testGuestMicTrack = stream.getAudioTracks()[0];
            return stream;
          };
        });
        await joinAsGuest(guest, room.guest.token, "Ava");
        await expect(
          roomDlg.getByRole("button", { name: "Record", exact: true }),
        ).toBeEnabled();
        await startHostTake(host, roomDlg, projectPath);
        await expect(roomPill(guest)).toHaveText(LIVE_PILL);
        const micLost = guest.getByText("Your mic stopped.");
        await expect(micLost).toBeHidden();

        await guest.evaluate(() => {
          const state = window as unknown as {
            __denyGuestRetry?: boolean;
            __testGuestMicTrack?: MediaStreamTrack;
          };
          state.__denyGuestRetry = true;
          const track = state.__testGuestMicTrack;
          if (!track) {
            throw new Error("guest microphone track was not captured");
          }
          track.stop();
          track.dispatchEvent(new Event("ended"));
        });
        await expect(micLost).toBeVisible();
        const reconnect = guest.getByRole("button", { name: "Reconnect mic" });
        await reconnect.click();
        // The request is pending until the page releases it; the alert stays.
        await expect(micLost).toBeVisible();
        await guest.evaluate(() => {
          const release = (
            window as unknown as { __releaseGuestRetry?: () => void }
          ).__releaseGuestRetry;
          if (!release) {
            throw new Error("guest retry did not request the microphone");
          }
          release();
        });
        await expect(micLost).toBeVisible();
        await reconnect.click();
        await expect(micLost).toBeHidden({ timeout: 5_000 });
        await expect(roomPill(guest)).toHaveText(LIVE_PILL);

        await stopHostTake(host, roomDlg, projectPath);
        await expect(roomPill(guest)).toHaveText(SAVING_OR_SAVED_PILL);
      });
    });
  });

  test("guest keeper survives a closed tab and offers Recover partial take", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [{}, {}], async ([host, guest]) => {
        await markSharecutE2e(host);
        await openProject(host, projectPath, { query: "&e2e=1" });
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath);
        const roomDlg = await openHostRecordRoom(host);

        await markSharecutE2e(guest);
        await joinAsGuest(guest, room.guest.token, "Ava");
        await expect(
          roomDlg.getByRole("button", { name: "Record", exact: true }),
        ).toBeEnabled();
        await startHostTake(host, roomDlg, projectPath);
        await expect(roomPill(guest)).toHaveText(LIVE_PILL);
        // Wait for about 1.5 s of PCM written in place before killing the tab;
        // this clears the 1 s post-kill check without waiting on a later flush.
        await expect
          .poll(async () => keeperWavBytes(guest), { timeout: 15_000 })
          .toBeGreaterThan(
            PCM_WAV_HEADER_BYTES + 1.5 * ONE_SECOND_KEEPER_PCM_BYTES,
          );

        // Tear the page and its writer worker down with no keeper close.
        const ctx = guest.context();
        await guest.close({ runBeforeUnload: false });

        await stopHostTake(host, roomDlg, projectPath);

        const reopened = await ctx.newPage();
        await markSharecutE2e(reopened);
        await openRecordLink(reopened, room.guest.token);
        // More than 1 s of committed PCM; on main the swap file is discarded.
        await expect
          .poll(async () => keeperWavBytes(reopened), { timeout: 15_000 })
          .toBeGreaterThan(ONE_SECOND_KEEPER_WAV_BYTES);
        const recover = reopened.getByRole("button", { name: "Finish saving" });
        await expect(recover).toBeVisible({ timeout: 15_000 });
        await recover.click();
        await expect(recover).toBeHidden({ timeout: 15_000 });
        await expect(roomPill(reopened)).toHaveText("Saved", {
          timeout: 30_000,
        });
      });
    });
  });

  test("guest Retry recovers from a denied microphone", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [{}, {}], async ([host, guest]) => {
        const project = encodeURIComponent(projectPath);
        const guestToken =
          await test.step("create recording room", async () => {
            await markSharecutE2e(host);
            await host.goto(`/?project=${project}&e2e=1`);
            await expect(host.getByRole("heading", { level: 1 })).toBeVisible({
              timeout: 15_000,
            });
            const room = await createRecordRoom(host, projectPath);
            return room.guest.token;
          });
        await test.step("open guest with one denied microphone request", async () => {
          await markSharecutE2e(guest);
          await guest.addInitScript(() => {
            let deniedOnce = true;
            const md = navigator.mediaDevices;
            if (!md) {
              return;
            }
            const orig = md.getUserMedia.bind(md);
            md.getUserMedia = async (constraints) => {
              if (deniedOnce) {
                deniedOnce = false;
                throw new DOMException("Permission denied", "NotAllowedError");
              }
              return orig(constraints);
            };
          });
          await openRecordLink(guest, guestToken);
          await expect(
            guest.getByRole("button", { name: "Allow microphone" }),
          ).toBeVisible({ timeout: 15_000 });
        });
        await test.step("show the denied microphone recovery", async () => {
          await fillDisplayNameField(guest, "Ava");
          await guest
            .getByRole("button", { name: "Allow microphone" })
            .click({ timeout: 15_000 });
          await expect(
            guest.locator(".sys-status-title", {
              hasText: "Microphone blocked",
            }),
          ).toBeVisible({
            timeout: 15_000,
          });
          await expect(
            guest.getByText(/Microphone is blocked for this site/),
          ).toBeVisible({ timeout: 15_000 });
          await expect(
            guest.getByRole("button", { name: "Join and record" }),
          ).toBeDisabled();
        });
        await test.step("retry the microphone and enable joining", async () => {
          await guest
            .getByRole("button", { name: "How to allow the microphone" })
            .click({ timeout: 15_000 });
          await expect(guest.locator(".sys-join-meter")).toBeAttached({
            timeout: 15_000,
          });
          await guest
            .getByRole("button", { name: "I'm wearing headphones" })
            .click();
          await expect(
            guest.getByRole("button", { name: "Join and record" }),
          ).toBeEnabled({ timeout: 15_000 });
        });
      });
    });
  });

  test("desktop host sees operating-system recovery after microphone denial", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      const hostCtx = await browser.newContext({
        userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)",
      });
      const host = await hostCtx.newPage();
      try {
        await markSharecutE2e(host);
        await host.addInitScript(() => {
          (
            window as Window & { __TAURI_INTERNALS__?: object }
          ).__TAURI_INTERNALS__ = {};
          let deniedOnce = true;
          const md = navigator.mediaDevices;
          if (!md) {
            return;
          }
          const orig = md.getUserMedia.bind(md);
          md.getUserMedia = async (constraints) => {
            if (deniedOnce) {
              deniedOnce = false;
              throw new DOMException("Permission denied", "NotAllowedError");
            }
            return orig(constraints);
          };
        });
        await openProject(host, projectPath, { query: "&e2e=1" });
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        await createRecordRoom(host, projectPath);

        const room = await openHostRecordRoom(host);
        await expect(
          room.getByText(
            /Microphone access is blocked by your operating system/,
          ),
        ).toBeVisible();
        await room.getByRole("button", { name: "Retry" }).click();
        await expect(
          room.getByText(
            /Microphone access is blocked by your operating system/,
          ),
        ).toHaveCount(0);
        await expect(
          (await openHostDevices(room)).getByRole("button", {
            name: "Record 1 minute of room tone",
          }),
        ).toBeEnabled();
      } finally {
        await hostCtx.close();
      }
    });
  });

  test("the host and guest capture a room-tone round between takes", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [{}, {}], async ([host, guest]) => {
        await markSharecutE2e(host);
        await enableRoomTonePcmHarness(host);
        await openProject(host, projectPath, { query: "&e2e=1" });
        const room = await createRecordRoom(host, projectPath);
        const hostRoom = await openHostRecordRoom(host);
        const devices = await openHostDevices(hostRoom);
        await expect(
          devices.getByRole("button", { name: "Record 1 minute of room tone" }),
        ).toBeEnabled();
        await host.keyboard.press("Escape");

        await markSharecutE2e(guest);
        await enableRoomTonePcmHarness(guest);
        await joinAsGuest(guest, room.guest.token, "Ava");
        const guestId = await recordParticipantId(host, projectPath, "Ava");

        const more = await openHostMore(hostRoom);
        await more.getByRole("button", { name: "Room tone" }).click();
        await expect
          .poll(async () => {
            return (await roomToneUploads(host, projectPath))
              .filter((row) => row.file_ack)
              .map((row) => row.participant_id)
              .sort();
          })
          .toEqual([HOST_PARTICIPANT_ID, guestId].sort());
        for (const page of [host, guest]) {
          await expect
            .poll(() => roomToneWav(page))
            .toEqual({
              header: [82, 73, 70, 70, 36, 228, 87, 0, 87, 65, 86, 69],
              size: 5_760_044,
            });
        }
        expect(await hostRecordSnapshot(host, projectPath)).toMatchObject({
          state: "lobby",
          take_index: -1,
        });
      });
    });
  });

  test("the room-tone round keeps the host's manual bed before the first staged take", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [{}, {}], async ([host, guest]) => {
        await markSharecutE2e(host);
        await enableRoomTonePcmHarness(host);
        await openProject(host, projectPath, { query: "&e2e=1" });
        const room = await createRecordRoom(host, projectPath, {
          kind: "insert",
          at_sec: 1,
        });
        const hostRoom = await openHostRecordRoom(host);
        const devices = await openHostDevices(hostRoom);
        const recordTone = devices.getByRole("button", {
          name: "Record 1 minute of room tone",
        });
        const hostUpload = async () =>
          (await roomToneUploads(host, projectPath)).find(
            (row) => row.participant_id === HOST_PARTICIPANT_ID,
          );
        /** Records a bed and returns the host's answer to the final part. */
        const recordHostTone = async () => {
          const [response] = await Promise.all([
            host.waitForResponse((res) => {
              const url = new URL(res.url());
              return (
                url.pathname === "/api/record/upload" &&
                url.searchParams.get("kind") === "room_tone" &&
                url.searchParams.get("final") === "true" &&
                res.request().method() === "POST"
              );
            }),
            recordTone.click(),
          ]);
          return response.json();
        };
        // A bed waiting for the first staged take is not a failed save.
        expect(await recordHostTone()).toMatchObject({
          file_ack: true,
          land_failed: false,
        });
        const original = await hostUpload();
        expect(original).toMatchObject({
          file_ack: true,
          landed: false,
          land_failed: false,
        });
        const originalWav = await roomToneWav(host);
        await host.keyboard.press("Escape");

        await markSharecutE2e(guest);
        await enableRoomTonePcmHarness(guest);
        await joinAsGuest(guest, room.guest.token, "Ava");
        const guestId = await recordParticipantId(host, projectPath, "Ava");
        const hostToneWrites: string[] = [];
        host.on("request", (request) => {
          const url = new URL(request.url());
          if (
            url.pathname === "/api/record/upload" &&
            url.searchParams.get("kind") === "room_tone" &&
            request.method() !== "GET"
          ) {
            hostToneWrites.push(request.method());
          }
        });
        const more = await openHostMore(hostRoom);
        await more.getByRole("button", { name: "Room tone" }).click();
        await expect
          .poll(() => roomToneUploads(host, projectPath))
          .toEqual(
            expect.arrayContaining([
              expect.objectContaining({
                participant_id: guestId,
                file_ack: true,
              }),
            ]),
          );
        expect(hostToneWrites).toEqual([]);
        expect(await hostUpload()).toEqual(original);
        expect(await roomToneWav(host)).toEqual(originalWav);

        await openHostDevices(hostRoom);
        expect(await recordHostTone()).toMatchObject({
          file_ack: true,
          land_failed: false,
        });
        expect(hostToneWrites).toEqual(
          expect.arrayContaining(["DELETE", "POST"]),
        );
        await expect
          .poll(hostUpload)
          .toMatchObject({ file_ack: true, landed: false });
        expect(await hostRecordSnapshot(host, projectPath)).toMatchObject({
          state: "lobby",
          take_index: -1,
        });
      });
    });
  });

  test("records a remote interview end to end (US-1)", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.slow();
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [{}, {}, {}],
        async ([host, guest, producer]) => {
          const project = encodeURIComponent(projectPath);
          await markSharecutE2e(host);
          await host.goto(`/?project=${project}&e2e=1`);
          await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
          const room = await createRecordRoom(host, projectPath);
          const roomDlg = await openHostRecordRoom(host);

          await markSharecutE2e(guest);
          await joinAsGuest(guest, room.guest.token, "Ava");

          await markSharecutE2e(producer);
          await joinAsProducer(producer, room.producer.token, "Pat");

          await startHostTake(host, roomDlg, projectPath);
          await expect(roomPill(guest)).toHaveText(LIVE_PILL);
          await expect(
            guest.getByText("Recording in full quality on this device."),
          ).toBeVisible();
          await expect(producer.getByText("Hearing the room.")).toBeVisible({
            timeout: 15_000,
          });

          // The Comments rail's list, not the live region that also reads new comments out.
          const notesOf = (scope: Page) =>
            scope
              .getByRole("region", { name: "Comments", exact: true })
              .getByRole("listitem");
          const noteWith = (scope: Page, text: string) =>
            notesOf(scope).filter({ hasText: text });
          const addNote = async (scope: Page, text: string) => {
            await scope
              .getByRole("textbox", { name: "Add a comment" })
              .fill(text);
            await scope.getByRole("button", { name: "Post" }).click();
          };
          await openRoomComments(guest);
          await guest.evaluate(() => {
            (document.activeElement as HTMLElement | null)?.blur();
          });
          await expect
            .poll(() =>
              guest.evaluate(() => document.activeElement === document.body),
            )
            .toBe(true);
          const markerFrom = (await hostRecordSnapshot(host, projectPath))
            .recording_ms;
          await guest.keyboard.press("m");
          await expect(noteWith(guest, "Marker")).toBeVisible();
          const markerTo = (await hostRecordSnapshot(host, projectPath))
            .recording_ms;
          const noteFrom = (await hostRecordSnapshot(host, projectPath))
            .recording_ms;
          await addNote(guest, "Great answer");
          await expect(noteWith(guest, "Great answer")).toBeVisible();
          const noteTo = (await hostRecordSnapshot(host, projectPath))
            .recording_ms;
          await openRoomComments(producer);
          const producerFrom = (await hostRecordSnapshot(host, projectPath))
            .recording_ms;
          await addNote(producer, "Producer note");
          await expect(noteWith(producer, "Producer note")).toBeVisible();
          const producerTo = (await hostRecordSnapshot(host, projectPath))
            .recording_ms;

          const hostNote = (text: string) =>
            roomDlg
              .getByRole("region", { name: "Comments" })
              .getByRole("listitem")
              .filter({ hasText: text });
          await expect(hostNote("Marker")).toBeVisible();
          await expect(hostNote("Great answer")).toBeVisible();
          await expect(hostNote("Producer note")).toBeVisible();
          await expect(noteWith(producer, "Marker")).toBeVisible();
          await expect(notesOf(guest).getByText(/Producer note/)).toHaveCount(
            0,
          );

          await expect
            .poll(() => keeperWavBytes(guest), { timeout: 30_000 })
            .toBeGreaterThan(ONE_SECOND_KEEPER_WAV_BYTES);

          await stopHostTake(host, roomDlg, projectPath);
          await expect(roomPill(guest)).toHaveText(SAVING_OR_SAVED_PILL);
          const guestId = await recordParticipantId(host, projectPath, "Ava");
          const producerId = await recordParticipantId(
            host,
            projectPath,
            "Pat",
          );

          await waitForSegmentsAcked(host, projectPath, [
            guestId,
            HOST_PARTICIPANT_ID,
          ]);
          await expect(
            guest.getByRole("button", { name: "Done" }),
          ).toBeVisible();

          // Producers never open a local keeper, so the recordings dir never exists.
          expect(await recordingWavs(producer)).toBeNull();
          const uploads = await host.request.get("/api/record/upload", {
            params: { path: projectPath },
          });
          expect(uploads.ok(), await uploads.text()).toBeTruthy();
          const uploadRows = (await uploads.json()) as {
            segments?: Array<{ participant_id?: string }>;
            room_tone_status?: Array<{ participant_id?: string }>;
          };
          expect(
            [
              ...(uploadRows.segments ?? []),
              ...(uploadRows.room_tone_status ?? []),
            ].filter((row) => row.participant_id === producerId),
          ).toEqual([]);

          await waitForTakeLanded(host, projectPath);
          await expect(roomPill(guest)).toHaveText("Saved", {
            timeout: 30_000,
          });
          await expect(
            producer.getByText(/Saving to project|Saved to project/),
          ).toHaveCount(0);

          await expect
            .poll(
              async () =>
                ((await readSavedProject(projectPath)).review?.comments ?? [])
                  .map((comment) => comment.body)
                  .sort(),
              { timeout: 15_000 },
            )
            .toEqual(["Great answer", "Marker", "Producer note"]);
          // Host keeper source ids are rec-<session>-<take>-<participant>-<segment>.
          const hostSourcePrefix = `rec-${room.session_id}-0-${HOST_PARTICIPANT_ID}-`;
          await expect
            .poll(
              async () =>
                (await readSavedProject(projectPath)).timeline.clips.filter(
                  (c) => c.source_id?.startsWith(hostSourcePrefix) ?? false,
                ).length,
              { timeout: 15_000 },
            )
            .toBeGreaterThan(0);
          const saved = await readSavedProject(projectPath);
          const ava = saved.timeline.tracks.find((t) => t.label === "Ava");
          expect(ava, "landed track for Ava").toBeTruthy();
          const avaClips = saved.timeline.clips.filter(
            (c) => c.track_id === ava?.id,
          );
          expect(avaClips.length).toBeGreaterThanOrEqual(1);
          const hostClips = saved.timeline.clips.filter(
            (c) => c.source_id?.startsWith(hostSourcePrefix) ?? false,
          );
          expect(hostClips.length).toBeGreaterThanOrEqual(1);
          for (const clip of [...avaClips, ...hostClips]) {
            const source = saved.sources.find(
              (src) => src.id === clip.source_id,
            );
            expect(source, `source ${clip.source_id}`).toBeTruthy();
            expect(source?.path).toMatch(/^raw\//);
            await access(
              path.join(path.dirname(projectPath), source?.path ?? ""),
            );
          }
          const byBody = (body: string) =>
            (saved.review?.comments ?? []).find((c) => c.body === body);
          expect(byBody("Marker")?.author).toBe(guestId);
          expect(byBody("Great answer")?.author).toBe(guestId);
          // The window is the host recording clock read before and after the press
          // (so it already widens with the measured round trip on a loaded runner),
          // plus the ±0.25 s landing contract from docs/recording-session.md.
          const sessionPrefix = `rec-${room.session_id}-`;
          const priorEnds = saved.timeline.clips
            .filter((c) => !(c.source_id ?? "").startsWith(sessionPrefix))
            .map((c) => c.timeline_start + c.source_end - c.source_start);
          const origin = priorEnds.length ? Math.max(...priorEnds) + 2 : 0;
          const landedNear = (body: string, fromMs: number, toMs: number) => {
            const comment = byBody(body);
            expect(comment, `review comment ${body}`).toBeTruthy();
            expect(comment?.timeline_start).toBeGreaterThanOrEqual(
              origin + fromMs / 1000 - 0.25,
            );
            expect(comment?.timeline_start).toBeLessThanOrEqual(
              origin + toMs / 1000 + 0.25,
            );
          };
          landedNear("Marker", markerFrom, markerTo);
          landedNear("Great answer", noteFrom, noteTo);
          landedNear("Producer note", producerFrom, producerTo);
          expect(
            byBody("Great answer")?.timeline_start ?? -1,
          ).toBeGreaterThanOrEqual(
            byBody("Marker")?.timeline_start ?? Number.POSITIVE_INFINITY,
          );
          expect(byBody("Producer note")?.author).toBe(producerId);

          // The landed take is a track on Edit.
          await goToStage(host, "edit");
          await expect(trackHeaderButton(host, "Ava")).toBeVisible();
          await openPanel(host, "comments");
          await expect(host.getByText("Great answer").first()).toBeVisible();
          await expect(host.getByText("Producer note").first()).toBeVisible();

          await keepTabOpen(guest);
          await expect(
            guest.getByText("Saved to project. You can close this page."),
          ).toBeVisible();
          await guest.getByRole("button", { name: "Done" }).click();
          await expect(guest.getByText("You left the room")).toBeVisible();
          await expect
            .poll(
              async () =>
                (await hostRecordSnapshot(host, projectPath)).participants.find(
                  (p) => p.participant_id === guestId,
                )?.connected,
              { timeout: 15_000 },
            )
            .toBe(false);
        },
      );
    });
  });
});

// 2.75rem is 44 px; a laid-out box can read a few millionths short in float.
const TOUCH_MIN = 43.99;

const PHONE_GUEST = {
  viewport: { width: 390, height: 844 },
  hasTouch: true,
  isMobile: true,
};

type JoinState =
  "idle" | "prompting" | "denied" | "lost" | "ready" | "switching" | "storage";

const JOIN_STATES: JoinState[] = [
  "idle",
  "prompting",
  "denied",
  "lost",
  "ready",
  "switching",
  "storage",
];

type MicMode = "pass" | "hold" | "ask" | "deny";
type MicWindow = {
  __mic: {
    mode: MicMode;
    tracks: MediaStreamTrack[];
    denyAsked?: () => void;
  };
};

const joinPanel = (page: Page): Locator =>
  page.locator(".command-palette-panel.sys-join-dialog");

const micRowState = (page: Page, state: string): Locator =>
  page.locator(`[data-step="mic"] .sys-status[data-state="${state}"]`);

async function stubJoinDevices(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const w = window as unknown as MicWindow;
    w.__mic = { mode: "pass", tracks: [] };
    const devices = navigator.mediaDevices;
    const original = devices.getUserMedia.bind(devices);
    devices.getUserMedia = async (constraints) => {
      if (w.__mic.mode === "deny") {
        throw new DOMException("Permission denied", "NotAllowedError");
      }
      if (w.__mic.mode === "hold") await new Promise<never>(() => {});
      if (w.__mic.mode === "ask") {
        await new Promise<never>((_, reject) => {
          w.__mic.denyAsked = () =>
            reject(new DOMException("Permission denied", "NotAllowedError"));
        });
      }
      const stream = await original(constraints);
      w.__mic.tracks.push(...stream.getAudioTracks());
      return stream;
    };
    if (sessionStorage.getItem("e2eStorage") === "blocked") {
      navigator.storage.getDirectory = async () => {
        throw new DOMException("blocked", "SecurityError");
      };
    }
  });
}

async function setMicMode(page: Page, mode: MicMode): Promise<void> {
  await page.evaluate((next) => {
    (window as unknown as MicWindow).__mic.mode = next;
  }, mode);
}

async function reachJoinState(
  page: Page,
  token: string,
  state: JoinState,
): Promise<void> {
  await page.goto(recordLinkPath(token) + (await roomLinkFragment(token)));
  await page.evaluate((blocked) => {
    if (blocked) sessionStorage.setItem("e2eStorage", "blocked");
    else sessionStorage.removeItem("e2eStorage");
  }, state === "storage");
  await page.goto("about:blank");
  await openRecordLink(page, token);
  await fillDisplayNameField(page, "Ava");
  const allow = page.getByRole("button", { name: "Allow microphone" });
  switch (state) {
    case "idle":
      await expect(allow).toBeVisible();
      break;
    case "prompting":
      await setMicMode(page, "hold");
      await allow.click();
      await expect(micRowState(page, "running")).toBeVisible();
      await expect(allow).toHaveAttribute("aria-busy", "true");
      break;
    case "denied":
      await setMicMode(page, "deny");
      await allow.click();
      await expect(micRowState(page, "needs-you")).toBeVisible();
      break;
    case "lost":
      await allow.click();
      await expect(page.locator(".sys-join-meter")).toBeAttached();
      await setMicMode(page, "deny");
      await page.evaluate(() => {
        for (const track of (window as unknown as MicWindow).__mic.tracks) {
          track.stop();
          track.dispatchEvent(new Event("ended"));
        }
      });
      await expect(
        page.getByText("Your microphone isn't available.", { exact: true }),
      ).toBeVisible();
      break;
    case "ready":
      await allow.click();
      await expect(page.locator(".sys-join-meter")).toBeAttached();
      break;
    case "switching":
      await allow.click();
      await expect(page.locator(".sys-join-meter")).toBeAttached();
      await setMicMode(page, "hold");
      await page.getByRole("button", { name: /^Input:/ }).click();
      await page.getByRole("menuitemradio", { checked: false }).first().click();
      await expect(micRowState(page, "running")).toBeVisible();
      break;
    case "storage":
      await expect(page.locator('[data-step="storage"]')).toBeVisible();
      break;
  }
}

async function withLiveTake(
  browser: Browser,
  run: (room: {
    host: Page;
    guest: Page;
    producer: Page;
    token: string;
    projectPath: string;
  }) => Promise<void>,
  producerOptions: BrowserContextOptions = {},
): Promise<void> {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [{}, {}, producerOptions],
      async ([host, guest, producer]) => {
        await markSharecutE2e(host);
        await host.goto(`/?project=${encodeURIComponent(projectPath)}&e2e=1`);
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath);
        const roomDlg = await openHostRecordRoom(host);
        await markSharecutE2e(guest);
        await joinAsGuest(guest, room.guest.token, "Ava");
        await startHostTake(host, roomDlg, projectPath);
        await expect(roomPill(guest)).toHaveText(LIVE_PILL);
        await run({
          host,
          guest,
          producer: producer!,
          token: room.producer.token,
          projectPath,
        });
      },
    );
  });
}

async function withJoinRoom(
  browser: Browser,
  guestOptions: BrowserContextOptions,
  run: (guest: Page, token: string) => Promise<void>,
): Promise<void> {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [{}, guestOptions],
      async ([host, guest]) => {
        await markSharecutE2e(host);
        await host.goto(`/?project=${encodeURIComponent(projectPath)}&e2e=1`);
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath);
        await markSharecutE2e(guest);
        await stubJoinDevices(guest);
        await run(guest, room.guest.token);
      },
    );
  });
}

async function settledPanel(page: Page): Promise<Locator> {
  const panel = joinPanel(page);
  await expect(panel).toBeVisible();
  await settleSheet(panel);
  return panel;
}

type Box = { x: number; y: number; width: number; height: number };

async function boxOf(locator: Locator): Promise<Box> {
  const box = await locator.boundingBox();
  if (!box) throw new Error("element has no box");
  return box;
}

const LOOKING_IN = "Someone with the producer link is looking in";
const SEEN_BY_ROOM = "The room can see that someone is looking in.";

function lookingInRow(page: Page, text = LOOKING_IN): Locator {
  return page.locator(".sys-room-looking-in", { hasText: text });
}

async function watcherCount(host: Page, projectPath: string): Promise<number> {
  return (await hostRecordSnapshot(host, projectPath)).watchers ?? 0;
}

test.describe("a producer looks in before joining", () => {
  test("the room is shown the look, the producer sees the room, and joining ends the look", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.slow();
    await withLiveTake(
      browser,
      async ({ host, guest, producer, token, projectPath }) => {
        await expect(lookingInRow(host)).toHaveCount(0);
        await markSharecutE2e(producer);
        await openRecordLink(producer, token);
        await expect(roomPill(producer)).toHaveText(LIVE_PILL);
        await expect(
          producer.getByRole("dialog", { name: /Ava/ }),
        ).toBeVisible();
        await expect(
          producer.locator(".sys-join-seen", { hasText: SEEN_BY_ROOM }),
        ).toBeVisible();
        await expect(
          producer.locator('.sys-join-dialog [aria-live="polite"]', {
            hasText: SEEN_BY_ROOM,
          }),
        ).toHaveCount(1);
        await expect(
          producer.getByRole("group", { name: /, you$/ }),
        ).toHaveCount(0);
        await expect(lookingInRow(producer)).toHaveCount(0);
        await expect(lookingInRow(host)).toBeVisible();
        await expect(lookingInRow(guest)).toBeVisible();
        await expect.poll(() => watcherCount(host, projectPath)).toBe(1);
        const snapshot = await hostRecordSnapshot(host, projectPath);
        expect(snapshot.participants.map((p) => p.display_name)).not.toContain(
          "Pat",
        );
        await expectSurfaceAxeClean(producer, "body");

        await host.evaluate(() => {
          const seen = window as unknown as { __rowWithPat: boolean };
          seen.__rowWithPat = false;
          new MutationObserver(() => {
            const row = document.querySelector(".sys-room-looking-in") !== null;
            const pat = document.body.textContent?.includes("Pat") ?? false;
            if (row && pat) seen.__rowWithPat = true;
          }).observe(document, {
            childList: true,
            subtree: true,
            characterData: true,
          });
        });
        await fillDisplayNameField(producer, "Pat");
        await producer.getByRole("button", { name: "Join to listen" }).click();
        await expect(
          producer.getByRole("heading", { name: "Join the room" }),
        ).toBeHidden();
        await expect(roomPill(producer)).toHaveText(LIVE_PILL);
        await expect(lookingInRow(host)).toHaveCount(0);
        await expect(lookingInRow(guest)).toHaveCount(0);
        await expect
          .poll(
            async () =>
              (await hostRecordSnapshot(host, projectPath)).participants.filter(
                (p) => p.display_name === "Pat",
              ).length,
          )
          .toBe(1);
        expect(await watcherCount(host, projectPath)).toBe(0);
        await expect(host.getByText("Pat, listening")).toHaveCount(1);
        expect(
          await host.evaluate(
            () => (window as unknown as { __rowWithPat: boolean }).__rowWithPat,
          ),
        ).toBe(false);
      },
    );
  });

  test("the sheet keeps Join to listen, Not now and the new line in view on a small phone", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.slow();
    await withLiveTake(
      browser,
      async ({ producer, token }) => {
        await markSharecutE2e(producer);
        await openRecordLink(producer, token);
        const sentence = producer.locator(".sys-join-seen", {
          hasText: SEEN_BY_ROOM,
        });
        await expect(sentence).toBeVisible();
        const viewport = producer.viewportSize();
        if (!viewport) throw new Error("no viewport");
        for (const control of [
          producer.getByRole("button", { name: "Join to listen" }),
          producer.getByRole("button", { name: "Not now" }),
        ]) {
          const box = await boxOf(control);
          expect(box.y + box.height).toBeLessThanOrEqual(viewport.height);
          expect(box.x).toBeGreaterThanOrEqual(0);
          expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
        }
        const listen = await boxOf(
          producer.getByText(
            "You'll listen and comment. You won't be recorded.",
          ),
        );
        const seen = await boxOf(sentence);
        expect(Math.abs(seen.x - listen.x)).toBeLessThanOrEqual(1);
        expect(
          await producer.evaluate(
            () =>
              document.documentElement.scrollWidth <=
              document.documentElement.clientWidth,
          ),
        ).toBe(true);
      },
      { viewport: { width: 360, height: 640 }, hasTouch: true, isMobile: true },
    );
  });

  test("another producer page comes and goes in the room's line, and Not now ends the look", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.slow();
    await withLiveTake(
      browser,
      async ({ host, guest, producer, token, projectPath }) => {
        await markSharecutE2e(producer);
        await openRecordLink(producer, token);
        await expect(lookingInRow(host)).toBeVisible();
        const second = await browser.newContext();
        try {
          const other = await second.newPage();
          await markSharecutE2e(other);
          await openRecordLink(other, token);
          await expect(roomPill(other)).toHaveText(LIVE_PILL);
          await expect(
            lookingInRow(
              host,
              "2 people with the producer link are looking in",
            ),
          ).toBeVisible();
          await expect(lookingInRow(other)).toBeVisible();
          await expect(lookingInRow(producer)).toBeVisible();
          await other.getByRole("button", { name: "Not now" }).click();
          await expect(
            other.getByRole("region", { name: "Not in the room" }),
          ).toBeVisible();
          await expect(roomPill(other)).toHaveCount(0);
          await expect(lookingInRow(other)).toHaveCount(0);
          await expect(lookingInRow(host)).toBeVisible();
          await expect.poll(() => watcherCount(host, projectPath)).toBe(1);
        } finally {
          await second.close();
        }
        await producer.close();
        await expect(lookingInRow(host)).toHaveCount(0);
        await expect(lookingInRow(guest)).toHaveCount(0);
        await expect.poll(() => watcherCount(host, projectPath)).toBe(0);
      },
    );
  });
});

test("the desktop headphones focus stays visible when microphone inputs arrive", async ({
  browser,
}) => {
  await withJoinRoom(
    browser,
    { viewport: { width: 1280, height: 720 }, reducedMotion: "reduce" },
    async (guest, token) => {
      const devices = deferred();
      await guest.exposeFunction("waitForJoinInputs", () => devices.promise);
      await guest.addInitScript(() => {
        const media = navigator.mediaDevices;
        const enumerate = media.enumerateDevices.bind(media);
        media.enumerateDevices = async () => {
          await (
            window as unknown as { waitForJoinInputs: () => Promise<void> }
          ).waitForJoinInputs();
          return enumerate();
        };
      });
      try {
        await openRecordLink(guest, token);
        const panel = await settledPanel(guest);
        await expect(
          panel.getByRole("heading", { name: "Host is here" }),
        ).toBeVisible();
        await expect(joinNameField(guest)).toBeFocused();
        await guest.keyboard.type("Ava");
        await guest.keyboard.press("Tab");
        await expect(
          panel.getByRole("button", { name: "Allow microphone" }),
        ).toBeFocused();
        await guest.keyboard.press("Enter");
        const headphones = panel.getByRole("button", {
          name: "I'm wearing headphones",
        });
        const input = panel.getByRole("button", { name: /^Input:/ });
        await expect(headphones).toBeFocused();
        await expect(headphones).toBeInViewport({ ratio: 0.99 });
        await expect(input).toHaveCount(0);
        const footer = panel.locator(".command-palette-footer");
        const pinned = await boxOf(footer);

        devices.resolve();
        await expect(input).toBeAttached();
        await expect(headphones).toBeFocused();
        await expect(headphones).toBeInViewport({ ratio: 1 });
        // The fake mic clips, so a level warning follows the picker.
        await expect(
          panel.getByText("Too loud.", { exact: false }),
        ).toBeVisible();
        await expect(headphones).toBeInViewport({ ratio: 1 });
        expect(await boxOf(footer)).toEqual(pinned);
        await guest.keyboard.press("Enter");
        await expect(headphones).toHaveAttribute("aria-pressed", "true");
        await expect(
          panel.getByRole("button", { name: "Join and record" }),
        ).toBeEnabled();
      } finally {
        devices.resolve();
      }
    },
  );
});

test.describe("join sheet on a phone", () => {
  test("a producer who joins mid-take never sees Waiting and is listed only once they join", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.slow();
    await withLiveTake(
      browser,
      async ({ host, producer, token, projectPath }) => {
        await producer.addInitScript(() => {
          const seen: string[] = [];
          (window as unknown as { __pillTexts: string[] }).__pillTexts = seen;
          new MutationObserver(() => {
            for (const el of document.querySelectorAll(
              ".sys-room-view-header .sys-pill-text",
            )) {
              seen.push(el.textContent ?? "");
            }
          }).observe(document, { childList: true, subtree: true });
        });
        await markSharecutE2e(producer);
        await openRecordLink(producer, token);
        await fillDisplayNameField(producer, "Pat");
        await expect(
          producer.getByRole("button", { name: "Join to listen" }),
        ).toBeEnabled();
        await expect(roomPill(producer)).toHaveText(LIVE_PILL);
        expect(
          (await hostRecordSnapshot(host, projectPath)).participants.map(
            (p) => p.display_name,
          ),
        ).not.toContain("Pat");

        await producer.getByRole("button", { name: "Join to listen" }).click();
        await expect(roomPill(producer)).toHaveText(LIVE_PILL);
        await expect(
          producer.getByRole("heading", { name: "Join the room" }),
        ).toBeHidden();
        await expect(producer).toHaveTitle(/^Recording \| .+/);
        const texts = await producer.evaluate(
          () => (window as unknown as { __pillTexts: string[] }).__pillTexts,
        );
        expect(texts.filter((text) => /waiting/i.test(text))).toEqual([]);
        await expect
          .poll(
            async () =>
              (await hostRecordSnapshot(host, projectPath)).participants.filter(
                (p) => p.display_name === "Pat",
              ).length,
          )
          .toBe(1);
        await expectSurfaceAxeClean(producer, "body");
      },
    );
  });

  test("a producer who says Not now during a take is told they are not in the room and can still join", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.slow();
    await withLiveTake(
      browser,
      async ({ host, producer, token, projectPath }) => {
        await markSharecutE2e(producer);
        await openRecordLink(producer, token);
        await fillDisplayNameField(producer, "Pat");
        await expect(roomPill(producer)).toHaveText(LIVE_PILL);
        await producer.getByRole("button", { name: "Not now" }).click();
        const bar = producer.getByRole("region", { name: "Not in the room" });
        await expect(bar).toBeVisible();
        await expect(
          bar.getByText("You're not in the room yet. You won't be recorded."),
        ).toBeVisible();
        await expect(
          bar.getByRole("button", { name: "Join to listen" }),
        ).toBeEnabled();
        await expect(producer).toHaveTitle(/^Not in the room \| .+/);
        await expect(roomPill(producer)).toHaveCount(0);
        const join = await boxOf(
          bar.getByRole("button", { name: "Join to listen" }),
        );
        expect(join.height).toBeGreaterThanOrEqual(44);
        const before = (await hostRecordSnapshot(host, projectPath))
          .recording_ms;
        await expect
          .poll(
            async () =>
              (await hostRecordSnapshot(host, projectPath)).recording_ms,
          )
          .toBeGreaterThan(before);
        expect(
          (await hostRecordSnapshot(host, projectPath)).participants.map(
            (p) => p.display_name,
          ),
        ).not.toContain("Pat");
        await expectSurfaceAxeClean(producer, "body");
      },
      PHONE_GUEST,
    );
  });

  test("the name, microphone and headphones controls share one left edge", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withJoinRoom(browser, PHONE_GUEST, async (guest, token) => {
      for (const state of JOIN_STATES) {
        for (const [width, expectedWidth] of [
          [390, 334],
          [320, 264],
        ] as const) {
          await reachJoinState(guest, token, state);
          await guest.setViewportSize({ width, height: 844 });
          const panel = joinPanel(guest);
          const edges = [
            await boxOf(panel.getByRole("textbox", { name: "Your name" })),
            await boxOf(
              panel.locator('[data-step="mic"] .sys-join-control > *').first(),
            ),
            await boxOf(
              panel
                .locator('[data-step="headphones"] .sys-join-control > *')
                .first(),
            ),
          ];
          const consentText = await boxOf(panel.locator(".sys-join-line"));
          const details = await boxOf(
            panel.getByRole("button", { name: "Details" }),
          );
          expect(details.x, `${state} at ${width} details`).toBeCloseTo(
            consentText.x,
            0,
          );
          for (const edge of edges) {
            expect(edge.x, `${state} at ${width}`).toBeCloseTo(28, 0);
            expect(edge.width, `${state} at ${width}`).toBeCloseTo(
              expectedWidth,
              0,
            );
          }
        }
      }
    });
  });

  test("every control in the Join sheet is 44 px or more in every mic state", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withJoinRoom(browser, PHONE_GUEST, async (guest, token) => {
      for (const state of JOIN_STATES) {
        for (const width of [390, 320]) {
          await reachJoinState(guest, token, state);
          await guest.setViewportSize({ width, height: 844 });
          const sizes = await guest
            .locator(
              ".sys-join-dialog :is(button, input, [role=button], summary)",
            )
            .evaluateAll((elements) =>
              elements
                .map((element) => element.getBoundingClientRect())
                .filter((box) => box.width > 0 && box.height > 0)
                .map((box) => ({ width: box.width, height: box.height })),
            );
          expect(sizes.length, `${state} at ${width}`).toBeGreaterThan(0);
          for (const size of sizes) {
            expect(size.height, `${state} at ${width}`).toBeGreaterThanOrEqual(
              TOUCH_MIN,
            );
            expect(size.width, `${state} at ${width}`).toBeGreaterThanOrEqual(
              TOUCH_MIN,
            );
          }
        }
      }
    });
  });

  test("a touch phone opens on the name row and leaves the field unfocused", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withJoinRoom(browser, PHONE_GUEST, async (guest, token) => {
      await openRecordLink(guest, token);
      await expect(joinNameField(guest)).toBeVisible();
      await expect
        .poll(() =>
          guest.evaluate(
            () => (document.activeElement as HTMLElement | null)?.dataset.step,
          ),
        )
        .toBe("name");
      await expect(joinNameField(guest)).not.toBeFocused();
    });
  });

  test("a mouse opens on the name field", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withJoinRoom(
      browser,
      { viewport: { width: 390, height: 844 } },
      async (guest, token) => {
        await openRecordLink(guest, token);
        await expect(joinNameField(guest)).toBeFocused();
      },
    );
  });

  test("a return visit prefills the saved name and opens on Allow microphone", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withJoinRoom(browser, PHONE_GUEST, async (guest, token) => {
      await guest.addInitScript(() => {
        localStorage.setItem("sharecut.recordName", "Ava Okafor");
      });
      await openRecordLink(guest, token);
      await expect(joinNameField(guest)).toHaveValue("Ava Okafor");
      await expect(
        guest.getByRole("button", { name: "Allow microphone" }),
      ).toBeFocused();
    });
  });

  test("a remembered name stays off the host's lobby until the guest presses Join", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [{}, PHONE_GUEST],
        async ([host, guest]) => {
          await markSharecutE2e(host);
          await host.goto(`/?project=${encodeURIComponent(projectPath)}&e2e=1`);
          await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
          const room = await createRecordRoom(host, projectPath);
          const roomDlg = await openHostRecordRoom(host);
          await markSharecutE2e(guest);
          await stubJoinDevices(guest);
          await guest.addInitScript(() => {
            localStorage.setItem("sharecut.recordName", "Ava Okafor");
          });
          await openRecordLink(guest, room.guest.token);
          await expect(joinNameField(guest)).toHaveValue("Ava Okafor");
          await expect(roomDlg.getByText("Guest").first()).toBeVisible();
          await expect(roomDlg.getByText("Ava Okafor")).toHaveCount(0);
          await guest.getByRole("button", { name: "Allow microphone" }).click();
          await guest
            .getByRole("button", { name: "I'm wearing headphones" })
            .click();
          await expect(roomDlg.getByText("Ava Okafor")).toHaveCount(0);
          await guest.getByRole("button", { name: "Join and record" }).click();
          await expect(roomDlg.getByText("Ava Okafor").first()).toBeVisible();
        },
      );
    });
  });

  test("a denied prompt keeps focus on the mic action", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withJoinRoom(browser, {}, async (guest, token) => {
      await guest.addInitScript(() => {
        localStorage.setItem("sharecut.recordName", "Ava Okafor");
      });
      await openRecordLink(guest, token);
      const allow = guest.getByRole("button", { name: "Allow microphone" });
      await expect(allow).toBeFocused();
      await setMicMode(guest, "ask");
      await guest.keyboard.press("Enter");
      await expect(micRowState(guest, "running")).toBeVisible();
      await expect(allow).toBeFocused();
      await guest.evaluate(() =>
        (window as unknown as MicWindow).__mic.denyAsked?.(),
      );
      await expect(
        guest.getByRole("button", { name: "How to allow the microphone" }),
      ).toBeFocused();
    });
  });

  test("one Close, a press beside the sheet keeps it, Escape declines", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withJoinRoom(browser, PHONE_GUEST, async (guest, token) => {
      await openRecordLink(guest, token);
      const dialog = guest.getByRole("dialog");
      await expect(dialog.getByRole("button", { name: /^Close/ })).toHaveCount(
        1,
      );
      await expect(
        dialog.getByRole("slider", { name: "Sheet height" }),
      ).toHaveCount(0);
      await guest.mouse.click(195, 40);
      await expect(dialog).toBeVisible();
      await guest.keyboard.press("Escape");
      await expect(guest.getByText("You're not being recorded.")).toBeVisible();
    });
  });

  test("the room shows above the sheet and Join and record sits in thumb reach", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withJoinRoom(browser, PHONE_GUEST, async (guest, token) => {
      await openRecordLink(guest, token);
      await expect(roomPill(guest)).toBeVisible();
      const panel = await boxOf(await settledPanel(guest));
      const pill = await boxOf(roomPill(guest));
      expect(pill.y + pill.height).toBeLessThanOrEqual(panel.y);
      expect(panel.y).toBeGreaterThanOrEqual(100);
      expect(panel.y + panel.height).toBeCloseTo(844, 0);
      const join = await boxOf(
        guest.getByRole("button", { name: "Join and record" }),
      );
      expect(join.height).toBeCloseTo(52, 0);
      expect(join.y + join.height).toBeGreaterThanOrEqual(664);
    });
  });

  test("599 is a bottom sheet", async ({ browser }: { browser: Browser }) => {
    await withJoinRoom(
      browser,
      { viewport: { width: 599, height: 844 } },
      async (guest, token) => {
        await openRecordLink(guest, token);
        await expect(joinPanel(guest)).toBeVisible();
        const panel = await boxOf(await settledPanel(guest));
        expect(panel.width).toBeCloseTo(599, 0);
        expect(panel.x).toBeCloseTo(0, 0);
        expect(panel.y + panel.height).toBeCloseTo(844, 0);
      },
    );
  });

  test("600, 700 and 767 are a centred card over the visible room", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withJoinRoom(
      browser,
      { viewport: { width: 600, height: 844 } },
      async (guest, token) => {
        await openRecordLink(guest, token);
        for (const [width, left] of [
          [600, 100],
          [700, 150],
          [767, 183.5],
        ] as const) {
          await guest.setViewportSize({ width, height: 844 });
          const panel = await boxOf(await settledPanel(guest));
          expect(panel.width, `${width}`).toBeCloseTo(400, 0);
          expect(panel.x, `${width}`).toBeCloseTo(left, 0);
          expect(width - (panel.x + panel.width), `${width}`).toBeCloseTo(
            left,
            0,
          );
          expect(panel.y, `${width}`).toBeCloseTo(96, 0);
          await expect(roomPill(guest)).toBeVisible();
        }
      },
    );
  });

  test("no horizontal scroll at 320", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withJoinRoom(
      browser,
      { viewport: { width: 320, height: 844 } },
      async (guest, token) => {
        await openRecordLink(guest, token);
        await expect(joinPanel(guest)).toBeVisible();
        const scrollWidth = await guest.evaluate(
          () => document.documentElement.scrollWidth,
        );
        expect(scrollWidth).toBeLessThanOrEqual(320);
      },
    );
  });

  test("the form is usable on a short or narrow phone", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    for (const [width, height] of [
      [320, 568],
      [667, 375],
      [844, 390],
    ] as const) {
      await withJoinRoom(
        browser,
        { ...PHONE_GUEST, viewport: { width, height } },
        async (guest, token) => {
          const where = `${width}x${height}`;
          await openRecordLink(guest, token);
          const panel = joinPanel(guest);
          const panelBox = await boxOf(await settledPanel(guest));
          expect(panelBox.x, where).toBeGreaterThanOrEqual(0);
          expect(panelBox.y, where).toBeGreaterThanOrEqual(0);
          expect(panelBox.x + panelBox.width, where).toBeLessThanOrEqual(
            width + 0.5,
          );
          expect(panelBox.y + panelBox.height, where).toBeLessThanOrEqual(
            height + 0.5,
          );
          expect(
            await guest.evaluate(() => document.documentElement.scrollWidth),
            where,
          ).toBeLessThanOrEqual(width);
          await expect(
            panel.locator('[data-step="name"]'),
            `${where} row`,
          ).toBeFocused();
          const landing = await guest.evaluate(() => {
            const row = document.activeElement as HTMLElement;
            const style = getComputedStyle(row);
            const rowBox = row.getBoundingClientRect();
            const inputBox = row
              .querySelector("input")
              ?.getBoundingClientRect();
            return {
              isRow: row.dataset.step === "name",
              ring: [style.outlineStyle, style.boxShadow],
              rowTop: rowBox.top,
              rowBottom: rowBox.bottom,
              inputBottom: inputBox?.bottom ?? Number.NaN,
            };
          });
          expect(landing.isRow, `${where} row`).toBe(true);
          expect(landing.ring, `${where} row`).toEqual(["none", "none"]);
          expect(landing.inputBottom, `${where} row`).toBeLessThanOrEqual(
            landing.rowBottom + 0.01,
          );
          expect(landing.rowTop, `${where} row`).toBeGreaterThanOrEqual(
            panelBox.y - 0.5,
          );
          expect(landing.rowBottom, `${where} row`).toBeLessThanOrEqual(
            panelBox.y + panelBox.height + 0.5,
          );
          const body = await boxOf(panel.locator(".command-palette-body"));
          expect(body.height, `${where} body`).toBeGreaterThanOrEqual(180);
          await joinNameField(guest).tap();
          await expect(joinNameField(guest)).toBeFocused();
          const field = await boxOf(joinNameField(guest));
          const panelNow = await boxOf(panel);
          expect(field.y, where).toBeGreaterThanOrEqual(
            Math.max(0, panelNow.y) - 0.5,
          );
          expect(field.y + field.height, where).toBeLessThanOrEqual(
            Math.min(height, panelNow.y + panelNow.height) + 0.5,
          );
          for (const name of ["Join and record", "Not now"]) {
            const control = panel.getByRole("button", { name });
            await expect(async () => {
              // Scroll on every try: on a short screen the sheet scrolls as one,
              // and anything above that grows after the scroll (a row or the
              // consent line settling under load) pushes the footer back out
              // of view (#4816).
              await control.scrollIntoViewIfNeeded();
              const box = await boxOf(control);
              expect(box.y, `${where} ${name}`).toBeGreaterThanOrEqual(-0.5);
              expect(
                box.y + box.height,
                `${where} ${name}`,
              ).toBeLessThanOrEqual(height + 0.5);
              expect(box.height, `${where} ${name}`).toBeGreaterThanOrEqual(
                TOUCH_MIN,
              );
            }).toPass({ timeout: 5_000 });
          }
        },
      );
    }
  });

  for (const colorScheme of ["light", "dark"] as const) {
    test(`the short phone join sheet shades the scroll edge until the end in ${colorScheme}`, async ({
      browser,
    }) => {
      const size = { width: 360, height: 640 };
      await withJoinRoom(
        browser,
        { ...PHONE_GUEST, viewport: size, screen: size, colorScheme },
        async (guest, token) => {
          await openRecordLink(guest, token);
          await guest.evaluate(() => {
            document.documentElement.style.fontSize = "32px";
          });
          const panel = await settledPanel(guest);
          await expect(
            panel.getByRole("heading", { name: "Host is here" }),
          ).toBeVisible();
          const decline = panel.getByRole("button", { name: "Not now" });
          await expect(decline).not.toBeInViewport();

          const edgeIsShaded = async () => {
            const { x, y, width, height } = await boxOf(panel);
            const clip = {
              x: Math.floor(x + width / 2),
              y: Math.floor(y + height) - 4,
              width: 1,
              height: 1,
            };
            const edge = await guest.screenshot({ clip, scale: "css" });
            const previous = await panel.evaluate((node) => {
              const previous = node.style.backgroundImage;
              node.style.backgroundImage = "none";
              return previous;
            });
            try {
              const unshaded = await guest.screenshot({ clip, scale: "css" });
              return !edge.equals(unshaded);
            } finally {
              await panel.evaluate((node, value) => {
                node.style.backgroundImage = value;
              }, previous);
            }
          };

          expect(await edgeIsShaded()).toBe(true);
          for (
            let tab = 0;
            tab < 12 &&
            !(await decline.evaluate((el) => el === document.activeElement));
            tab += 1
          ) {
            await guest.keyboard.press("Tab");
          }
          await expect(decline).toBeFocused();
          await expect(decline).toBeInViewport({ ratio: 1 });
          const { x, y, width, height } = await boxOf(panel);
          await guest.mouse.move(x + width / 2, y + height / 2);
          await guest.mouse.wheel(0, height);
          await expect
            .poll(() =>
              panel.evaluate(
                (node) =>
                  node.scrollHeight - node.clientHeight - node.scrollTop,
              ),
            )
            .toBeLessThanOrEqual(1);
          expect(await edgeIsShaded()).toBe(false);
          await guest.keyboard.press("Enter");
          await expect(panel).toBeHidden();
        },
      );
    });
  }

  test("large text keeps both phone headphone labels inside their buttons", async ({
    browser,
  }) => {
    const size = { width: 320, height: 568 };
    await withJoinRoom(
      browser,
      { ...PHONE_GUEST, viewport: size, screen: size },
      async (guest, token) => {
        await openRecordLink(guest, token);
        await guest.evaluate(() => {
          document.documentElement.style.fontSize = "32px";
        });
        const headphones = guest.getByRole("group", {
          name: "Wearing headphones",
        });
        const buttons = headphones.getByRole("button");
        await expect(buttons).toHaveCount(2);

        const sizes = await buttons.evaluateAll((elements) =>
          elements.map((element) => {
            const button = element.getBoundingClientRect();
            const label = document.createRange();
            label.selectNodeContents(element);
            return {
              top: button.top,
              height: button.height,
              contentsFit: [...label.getClientRects()].every(
                (rect) =>
                  rect.left >= button.left &&
                  rect.right <= button.right &&
                  rect.top >= button.top &&
                  rect.bottom <= button.bottom,
              ),
            };
          }),
        );
        expect(sizes.map((item) => item.contentsFit)).toEqual([true, true]);
        expect(sizes[0].top).toBe(sizes[1].top);
        expect(sizes.every((item) => item.height >= TOUCH_MIN)).toBe(true);
      },
    );
  });

  test("the consent sentence is never clipped and Details is in view beside Join and record", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    for (const [width, height] of [
      [320, 568],
      [390, 844],
      [600, 900],
      [700, 900],
      [1280, 800],
      [667, 375],
    ] as const) {
      await withJoinRoom(
        browser,
        { ...PHONE_GUEST, viewport: { width, height } },
        async (guest, token) => {
          const where = `${width}x${height}`;
          await guest.addInitScript(() => {
            localStorage.setItem("sharecut.recordName", "Ava Okafor");
          });
          await openRecordLink(guest, token);
          const panel = await settledPanel(guest);
          const allow = panel.getByRole("button", { name: "Allow microphone" });
          const cut = await allow.evaluate((button) => {
            let scroller: HTMLElement | null = button.parentElement;
            while (
              scroller &&
              !/(auto|scroll)/.test(getComputedStyle(scroller).overflowY)
            ) {
              scroller = scroller.parentElement;
            }
            const area = (scroller ?? document.body).getBoundingClientRect();
            const box = button.getBoundingClientRect();
            return box.top < area.bottom && box.bottom > area.bottom + 0.5;
          });
          if (height >= 500) {
            expect(
              cut,
              `${where} Allow microphone is not cut at first paint`,
            ).toBe(false);
          }
          const join = panel.getByRole("button", { name: "Join and record" });
          await join.scrollIntoViewIfNeeded();
          const line = panel.locator(".sys-join-line");
          const clipped = await line.evaluate(
            (element) => element.scrollHeight - element.clientHeight,
          );
          expect(clipped, `${where} consent text clipped`).toBe(0);
          const lineBox = await boxOf(line);
          expect(lineBox.y, where).toBeGreaterThanOrEqual(-0.5);
          expect(lineBox.y + lineBox.height, where).toBeLessThanOrEqual(
            (await boxOf(join)).y + 0.5,
          );
          const detailsLink = panel.getByRole("button", { name: "Details" });
          await expect(detailsLink).toBeVisible();
          const detailsBox = await boxOf(detailsLink);
          expect(detailsBox.y + detailsBox.height, where).toBeLessThanOrEqual(
            height + 0.5,
          );
          expect(detailsBox.y, where).toBeGreaterThanOrEqual(-0.5);
          const visibleHeight = await panel.evaluate((element) => {
            const owner = element.querySelector(".command-palette-body");
            const consent = element.querySelector(".sys-join-consent");
            const body = owner?.getBoundingClientRect();
            const box = consent?.getBoundingClientRect();
            return body && box ? box.top - body.bottom : 0;
          });
          expect(
            visibleHeight,
            `${where} consent sits below the body`,
          ).toBeGreaterThanOrEqual(-0.5);
        },
      );
    }
  });

  test("the whole form is in the body's view at first paint", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    for (const [width, height, touch] of [
      [1280, 800, false],
      [600, 900, false],
      [700, 900, false],
      [767, 900, false],
      [390, 844, true],
    ] as const) {
      await withJoinRoom(
        browser,
        { ...(touch ? PHONE_GUEST : {}), viewport: { width, height } },
        async (guest, token) => {
          const where = `${width}x${height}`;
          await openRecordLink(guest, token);
          const panel = await settledPanel(guest);
          const fit = await panel.evaluate((element) => {
            const body = element.querySelector(
              ".command-palette-body",
            ) as HTMLElement;
            const toggle = element.querySelector(
              '[data-step="headphones"] button',
            ) as HTMLElement;
            const view = body.getBoundingClientRect();
            const box = toggle.getBoundingClientRect();
            return {
              needed: body.scrollHeight,
              available: body.clientHeight,
              over: box.bottom - view.bottom,
            };
          });
          expect(
            fit.over,
            `${where} headphones button past the body's view (body needs ${fit.needed}, has ${fit.available})`,
          ).toBeLessThanOrEqual(0.5);
          expect(
            fit.needed - fit.available,
            `${where} body scrolls (needs ${fit.needed}, has ${fit.available})`,
          ).toBeLessThanOrEqual(0.5);
        },
      );
    }
  });

  test("a tapped name field is in view at 390x508", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withJoinRoom(
      browser,
      { ...PHONE_GUEST, viewport: { width: 390, height: 508 } },
      async (guest, token) => {
        await openRecordLink(guest, token);
        await joinNameField(guest).tap();
        await expect(joinNameField(guest)).toBeFocused();
        const field = await boxOf(joinNameField(guest));
        expect(field.y).toBeGreaterThanOrEqual(0);
        expect(field.y + field.height).toBeLessThanOrEqual(508);
      },
    );
  });
});

test("host stays Saving until every reported segment of a take is acknowledged", async ({
  browser,
}) => {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [LAPTOP], async ([host]) => {
      if (!host) throw new Error("missing host");
      await markSharecutE2e(host);
      await openProject(host, projectPath, { query: "&e2e=1" });
      await createRecordRoom(host, projectPath);
      const view = await openHostRecordRoom(host);
      const rows = async () => {
        const res = await host.request.get("/api/record/upload", {
          params: { path: projectPath },
        });
        expect(res.ok()).toBeTruthy();
        return ((await res.json()).segments as SegmentAckRow[]).filter(
          (x) => x.take_index === 0 && x.participant_id === "p_host",
        );
      };
      const report = async () => {
        const res = await host.request.get("/api/record/state", {
          params: { path: projectPath },
        });
        expect(res.ok()).toBeTruthy();
        const snapshot = (await res.json()) as {
          takes: {
            take_index: number;
            segment_reports?: Record<string, number>;
          }[];
        };
        return snapshot.takes.find((x) => x.take_index === 0)?.segment_reports
          ?.p_host;
      };
      await startHostTake(host, view, projectPath);
      await expect
        .poll(
          async () =>
            (await hostRecordSnapshot(host, projectPath)).recording_ms,
        )
        .toBeGreaterThan(1000);
      await clickHostTransport(
        host,
        view.getByRole("button", { name: "Pause take", exact: true }),
        projectPath,
        "Pause",
        "paused",
      );
      await expect
        .poll(
          async () =>
            (await rows()).map((x) => [x.segment_index, x.file_ack, x.landed]),
          { timeout: 60_000 },
        )
        .toEqual([[0, true, true]]);
      const pausedMs = (await hostRecordSnapshot(host, projectPath))
        .recording_ms;
      const release = deferred<void>();
      let held = false;
      await host.route("**/api/record/upload?**", async (route) => {
        if (route.request().method() === "POST") {
          held = true;
          await release.promise;
        }
        await route.continue();
      });
      try {
        await clickHostTransport(
          host,
          view.getByRole("button", { name: "Resume recording", exact: true }),
          projectPath,
          "Resume",
          "recording",
        );
        await expect
          .poll(
            async () =>
              (await hostRecordSnapshot(host, projectPath)).recording_ms,
          )
          .toBeGreaterThan(pausedMs + 1000);
        await expect.poll(report).toBe(2);
        await expect(roomPill(host)).toHaveText(/^\d+:\d{2} · Take 1$/);
        await stopHostTake(host, view, projectPath);
        await expect.poll(() => held).toBe(true);
        expect(await report()).toBe(2);
        expect(
          (await rows()).map((x) => [x.segment_index, x.file_ack]),
        ).toEqual([[0, true]]);
        await expect(roomPill(host)).toHaveText("Saving · 0 of 1");
        await expect(stageTab(host, "record")).toHaveAccessibleName(
          /^Record.*Saving/,
        );
        await view.getByRole("tab", { name: "Takes" }).click();
        await view
          .getByRole("button", { name: /^Take 1/, expanded: false })
          .click();
        const tray = view.getByRole("list", { name: "Takes" });
        await expect(tray.getByText("Saving", { exact: true })).toBeVisible();
        await expect(tray.getByText(/^Saved(?: · Clipped .+)?$/)).toHaveCount(
          0,
        );
        await expect(
          tray.getByRole("button", { name: "Hear Take 1" }),
        ).toHaveCount(0);
        release.resolve();
        await expect
          .poll(
            async () =>
              (await rows()).map((x) => [
                x.segment_index,
                x.file_ack,
                x.landed,
              ]),
            { timeout: 60_000 },
          )
          .toEqual([
            [0, true, true],
            [1, true, true],
          ]);
        await expect(roomPill(host)).toHaveText("Saved");
        await expect(tray.getByText(/^Saved(?: · Clipped .+)?$/)).toBeVisible();
        await expect(
          tray.getByRole("button", { name: "Hear Take 1" }),
        ).toBeVisible();
      } finally {
        release.resolve();
      }
    });
  });
});

test("phone guest own clipped take waits for the actual final segment ACK", async ({
  browser,
}) => {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [LAPTOP, PHONE], async ([host, guest]) => {
      if (!host || !guest) throw new Error("missing fixture page");
      await markSharecutE2e(host);
      await markSharecutE2e(guest);
      await openProject(host, projectPath, { query: "&e2e=1" });
      const room = await createRecordRoom(host, projectPath);
      const view = await openHostRecordRoom(host);
      await joinAsGuest(guest, room.guest.token, "Ava");
      const ownAcked = new Set<number>();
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
      await startHostTake(host, view, projectPath);
      await expect(roomPill(guest)).toHaveText(/^\d+:\d{2} · Take 1$/);
      await expect
        .poll(
          async () =>
            (await hostRecordSnapshot(host, projectPath)).recording_ms,
        )
        .toBeGreaterThan(1500);
      await clickHostTransport(
        host,
        view.getByRole("button", { name: "Pause take", exact: true }),
        projectPath,
        "Pause",
        "paused",
      );
      await expect.poll(() => [...ownAcked], { timeout: 60_000 }).toEqual([0]);
      await guest.waitForResponse(
        (response) =>
          response.request().method() === "GET" &&
          new URL(response.url()).pathname.endsWith("/upload") &&
          response.ok(),
      );
      const pausedMs = (await hostRecordSnapshot(host, projectPath))
        .recording_ms;
      const release = deferred<void>();
      let held = false;
      await guest.route(
        (url) => url.pathname.endsWith("/upload"),
        async (route) => {
          if (route.request().method() === "GET") {
            held = true;
            await release.promise;
          }
          await route.continue();
        },
      );
      try {
        await clickHostTransport(
          host,
          view.getByRole("button", { name: "Resume recording", exact: true }),
          projectPath,
          "Resume",
          "recording",
        );
        await expect(roomPill(guest)).toHaveText(/^\d+:\d{2} · Take 1$/);
        await expect
          .poll(
            async () =>
              (await hostRecordSnapshot(host, projectPath)).recording_ms,
          )
          .toBeGreaterThan(pausedMs + 1500);
        await stopHostTake(host, view, projectPath);
        await expect.poll(() => held).toBe(true);
        expect([...ownAcked]).toEqual([0]);
        await expect(guest.getByRole("button", { name: "Done" })).toHaveCount(
          0,
        );
        await guest.locator(".sys-room-view-peek").click();
        await guest.getByRole("tab", { name: "Takes" }).click();
        await guest
          .getByRole("button", { name: /^Take 1/, expanded: false })
          .click();
        const tray = guest.getByRole("list", { name: "Takes" });
        await expect(tray.getByText("Saving", { exact: true })).toBeVisible();
        await expect(tray.getByText(/^Saved/)).toHaveCount(0);
        await expect(tray.getByRole("progressbar")).toHaveCount(0);
        await expect
          .poll(async () =>
            ((await recordingWavs(guest)) ?? [])
              .filter(
                (wav) =>
                  wav.size > PCM_WAV_HEADER_BYTES &&
                  new DataView(Uint8Array.from(wav.header).buffer).getUint32(
                    4,
                    true,
                  ) ===
                    wav.size - 8,
              )
              .map((wav) => wav.path.split("/").at(-1))
              .sort(),
          )
          .toEqual(["0.wav", "1.wav"]);
        expect([...ownAcked]).toEqual([0]);
        await expect(roomPill(guest)).toHaveText("Saving · 0 of 1");
        const tile = guest.getByRole("group", { name: /^Ava, you, Saving,/ });
        await expect(tile.getByText("Saving", { exact: true })).toBeVisible();
        await expect(tile.locator(".sys-room-saving")).toHaveCount(0);
        await expect(
          guest.getByText("Saving · 0 of 1 · keep this page open"),
        ).toBeVisible();
        release.resolve();
        await expect
          .poll(() => [...ownAcked], { timeout: 60_000 })
          .toEqual([0, 1]);
        await expect(roomPill(guest)).toHaveText("Saved");
        await expect(tray.getByText(/^Saved · Clipped/)).toBeVisible();
        await expect(tray.getByRole("button", { name: /Hear/ })).toHaveCount(0);
        await expect(guest.getByRole("button", { name: "Done" })).toBeVisible();
      } finally {
        release.resolve();
      }
    });
  });
});

test.describe("start without a guest who has not joined", () => {
  test("on a phone the start prompt is hittable although Comments opens by default", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [PHONE, {}], async ([host, guest]) => {
        await markSharecutE2e(host);
        await openProject(host, projectPath, { query: "&e2e=1" });
        const room = await createRecordRoom(host, projectPath);
        const roomDlg = await openHostRecordRoom(host);
        await openRecordLink(guest, room.guest.token);
        await fillDisplayNameField(guest, "Ben");
        const record = roomDlg.getByRole("button", {
          name: "Record",
          exact: true,
        });
        const comments = host.getByRole("region", {
          name: "Comments",
          exact: true,
        });
        const wait = host.getByRole("button", { name: "Wait", exact: true });
        const start = host.getByRole("button", {
          name: "Start without Ben",
          exact: true,
        });
        for (const [width, height] of [
          [390, 844],
          [375, 667],
          [320, 568],
        ] as const) {
          await host.setViewportSize({ width, height });
          await expect(comments).toBeVisible();
          await record.click();
          await expect(wait).toBeFocused();
          for (const button of [wait, start]) {
            await expect
              .poll(() =>
                button.evaluate((node) => {
                  const box = node.getBoundingClientRect();
                  const hit = document.elementFromPoint(
                    box.x + box.width / 2,
                    box.y + box.height / 2,
                  );
                  return node.contains(hit);
                }),
              )
              .toBe(true);
          }
          await wait.click();
          await expect(wait).toBeHidden();
          await expect(comments).toBeVisible();
          await expect(record).toBeFocused();
        }
        await record.click();
        await expect(start).toBeInViewport({ ratio: 1 });
        await host.setViewportSize({ width: 390, height: 844 });
        await host.locator(".sys-room-view-peek").press("Enter");
        await expect(wait).toBeHidden();
        await expect(comments).toBeVisible();
      });
    }, switchE2eProject);
  });

  test("the host confirms, starts without the guest and the take records", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [{}, {}], async ([host, guest]) => {
        await markSharecutE2e(host);
        await openProject(host, projectPath, { query: "&e2e=1" });
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath);
        const roomDlg = await openHostRecordRoom(host);
        await markSharecutE2e(guest);
        const guestUploads: string[] = [];
        guest.on("request", (request) => {
          if (
            request.method() !== "GET" &&
            new URL(request.url()).pathname.endsWith("/upload")
          ) {
            guestUploads.push(`${request.method()} ${request.url()}`);
          }
        });
        await openRecordLink(guest, room.guest.token);
        await fillDisplayNameField(guest, "Ben");
        await expect
          .poll(async () =>
            (await hostRecordSnapshot(host, projectPath)).participants.some(
              (person) => person.display_name === "Ben",
            ),
          )
          .toBe(true);

        await guest.getByRole("button", { name: "Allow microphone" }).click();
        const headphones = guest.getByRole("button", {
          name: "I'm wearing headphones",
        });
        await headphones.click();
        await expect(headphones).toHaveAttribute("aria-pressed", "true");

        const record = roomDlg.getByRole("button", {
          name: "Record",
          exact: true,
        });
        await expect(record).toBeEnabled();
        await record.click();
        await expect(
          roomDlg
            .locator(".ui-inline-confirm-prompt")
            .getByText("Ben hasn't joined and won't be recorded."),
        ).toBeVisible();
        await expect(
          roomDlg.getByRole("button", { name: "Wait", exact: true }),
        ).toBeFocused();
        expect((await hostRecordSnapshot(host, projectPath)).state).toBe(
          "lobby",
        );

        await clickHostTransport(
          host,
          roomDlg.getByRole("button", {
            name: "Start without Ben",
            exact: true,
          }),
          projectPath,
          "Start",
          "recording",
        );
        await expect(roomDlg.getByText("Not in this take yet")).toBeVisible();
        await expect(roomDlg.locator(".sys-record-btn")).toBeFocused();
        const snapshot = await hostRecordSnapshot(host, projectPath);
        const ben = snapshot.participants.find(
          (person) => person.display_name === "Ben",
        );
        const benId = ben?.participant_id ?? "";
        expect(benId).not.toBe("");
        type WindowedTake = {
          session_start_wall_ms: number;
          consented_participant_ids?: string[];
          consent_windows?: Record<string, { start_wall_ms: number }[]>;
        };
        const takeOf = (snap: unknown) =>
          (snap as { takes: WindowedTake[] }).takes.at(-1);
        expect(takeOf(snapshot)?.consented_participant_ids ?? []).not.toContain(
          benId,
        );

        await expect
          .poll(async () => keeperWavBytes(host), { timeout: 15_000 })
          .toBeGreaterThan(0);
        await expect
          .poll(
            async () =>
              (await hostRecordSnapshot(host, projectPath)).recording_ms,
          )
          .toBeGreaterThanOrEqual(2000);
        expect(guestUploads).toEqual([]);
        const guestWavs = await recordingWavs(guest);
        expect(guestWavs ?? []).toEqual([]);
        const uploadStatus = async () => {
          const res = await host.request.get("/api/record/upload", {
            params: { path: projectPath },
          });
          expect(res.ok(), await res.text()).toBeTruthy();
          return (await res.json()) as {
            segments?: {
              participant_id?: string;
              join_offset_ms?: number;
            }[];
          };
        };
        expect(
          ((await uploadStatus()).segments ?? []).filter(
            (seg) => seg.participant_id === benId,
          ),
        ).toEqual([]);

        await guest.getByRole("button", { name: "Join and record" }).click();
        await expect
          .poll(
            async () =>
              takeOf(await hostRecordSnapshot(host, projectPath))
                ?.consented_participant_ids ?? [],
          )
          .toContain(benId);
        await expect
          .poll(async () => keeperWavBytes(guest), { timeout: 15_000 })
          .toBeGreaterThan(150_000);
        const joined = takeOf(await hostRecordSnapshot(host, projectPath));
        await stopHostTake(host, roomDlg, projectPath);
        await waitForSegmentsAcked(host, projectPath, [
          HOST_PARTICIPANT_ID,
          benId,
        ]);
        const first = ((await uploadStatus()).segments ?? [])
          .filter((seg) => seg.participant_id === benId)
          .at(0);
        const windowStart =
          joined?.consent_windows?.[benId]?.[0]?.start_wall_ms;
        expect(windowStart).toBeDefined();
        const expectedOffset =
          (windowStart ?? 0) - (joined?.session_start_wall_ms ?? 0);
        expect(first?.join_offset_ms ?? 0).toBeGreaterThanOrEqual(2000);
        expect(
          Math.abs((first?.join_offset_ms ?? 0) - expectedOffset),
        ).toBeLessThanOrEqual(1500);
      });
    }, switchE2eProject);
  });
});

test.describe("two people with the same name", () => {
  test("are told apart in the room and on their landed tracks", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [LAPTOP, PHONE, PHONE],
        async ([host, first, second]) => {
          await markSharecutE2e(host!);
          await openProject(host!, projectPath, { query: "&e2e=1" });
          await expect(host!.getByRole("heading", { level: 1 })).toBeVisible();
          const room = await createRecordRoom(host!, projectPath);
          const roomDlg = await openHostRecordRoom(host!);

          await markSharecutE2e(first!);
          await joinAsGuest(first!, room.guest.token, "Ava");
          await markSharecutE2e(second!);
          await openRecordLink(second!, room.guest.token);
          await fillDisplayNameField(second!, "Ava");
          await expect(
            second!.getByText("Ava is already here. You'll show as Ava (2)."),
          ).toBeVisible();
          await joinAsGuest(second!, room.guest.token, "Ava", "Ava (2)");

          for (const page of [host!, first!, second!]) {
            await expect(roomTile(page, "Ava (2)")).toBeVisible();
            await expect(
              page.getByRole("group", { name: /^Ava(?! \()/ }),
            ).toHaveCount(1);
          }

          await expectNoGuestJoining(roomDlg);
          await clickHostTransport(
            host!,
            roomDlg.getByRole("button", { name: "Record", exact: true }),
            projectPath,
            "Start",
            "recording",
          );
          await expect(roomPill(second!)).toHaveText(LIVE_PILL);
          await stopHostTake(host!, roomDlg, projectPath);
          await waitForTakeLanded(host!, projectPath);
          await expect
            .poll(async () =>
              (await readSavedProject(projectPath)).timeline.tracks
                .map((track) => track.label ?? "")
                .filter((label) => label.startsWith("Ava"))
                .sort((a, b) => a.localeCompare(b)),
            )
            .toEqual(["Ava", "Ava (2)"]);
        },
      );
    });
  });
});
