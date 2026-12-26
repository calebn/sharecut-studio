import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { expect, type Page, test } from "@playwright/test";
import { postHistoryMove } from "../e2e/documentCommand";
import {
  keeperSegmentWavBytes,
  ONE_SECOND_KEEPER_WAV_BYTES,
} from "../e2e/keeperOpfs";
import { installNetworkOutage } from "../e2e/networkOutage";
import { LAPTOP } from "../e2e/recordLiveTake";
import {
  createRecordRoom,
  ensureHostRecordCommand,
  joinAsGuest,
  markSharecutE2e,
  openHostRecordRoom,
  recordParticipantId,
  removeGuest,
  startHostTake,
  stopHostTake,
  waitForSegmentsAcked,
} from "../e2e/recordRoom";
import {
  switchE2eProject,
  withShareableProject,
} from "../e2e/shareableProject";
import { openProject } from "../e2e/stageNav";
import { withBrowserPages } from "../e2e/twoBrowserPages";

const ROTATE_SEC = 6;
const CLOSE_PAGE = "You can close this page.";
const SAVED_LINE = `Saved to project. ${CLOSE_PAGE}`;

type Row = {
  segment_index: number;
  state: string;
  kept: boolean;
  byte_length: number;
};

type Removal = { name: string; row: Row | null };

type Probe = Window & {
  __SHARECUT_E2E_VIDEO_ROTATE_SEC?: number;
  __videoAuth?: { participant: string; lease: string };
  __videoRows?: Row[];
};

async function installGuestProbe(guest: Page, hold: "puts" | "status") {
  await guest.addInitScript(
    ({ rotateSec, closePage, hold }) => {
      const probe = window as unknown as Probe;
      probe.__SHARECUT_E2E_VIDEO_ROTATE_SEC = rotateSec;
      if (sessionStorage.getItem(`e2e-hold-${hold}`) === null) {
        sessionStorage.setItem(`e2e-hold-${hold}`, "1");
      }
      const remove = FileSystemDirectoryHandle.prototype.removeEntry;
      FileSystemDirectoryHandle.prototype.removeEntry = function (
        name,
        options,
      ) {
        const video = /^video-(\d+)\.mp4$/.exec(name);
        if (video) {
          const removals = JSON.parse(
            sessionStorage.getItem("e2e-removals") ?? "[]",
          );
          const row = probe.__videoRows?.find(
            (item) => item.segment_index === Number(video[1]),
          );
          removals.push({ name, row: row ?? null });
          sessionStorage.setItem("e2e-removals", JSON.stringify(removals));
        }
        return remove.call(this, name, options);
      };
      const real = window.fetch.bind(window);
      window.fetch = (input, init) => {
        const request = input instanceof Request ? input : null;
        const url = new URL(
          input instanceof Request ? input.url : input,
          location.href,
        );
        if (
          url.origin === location.origin &&
          url.pathname.includes("/video/segments")
        ) {
          const headers = new Headers(init?.headers ?? request?.headers);
          const participant = headers.get("X-Record-Participant");
          const lease = headers.get("X-Record-Lease");
          if (participant && lease) {
            probe.__videoAuth = { participant, lease };
          }
          headers.set("X-ShareCut-Relayed", "1");
          const reads = url.pathname.endsWith("/video/segments");
          if (reads && sessionStorage.getItem("e2e-hold-status") === "1") {
            return Promise.reject(new TypeError("held by the test"));
          }
          return real(input, { ...init, headers }).then(async (response) => {
            if (reads && response.ok) {
              probe.__videoRows = (await response.clone().json()).segments;
            }
            return response;
          });
        }
        if (
          url.origin !== location.origin &&
          init?.method === "PUT" &&
          sessionStorage.getItem("e2e-hold-puts") === "1"
        ) {
          return Promise.reject(new TypeError("held by the test"));
        }
        return real(input, init);
      };
      new MutationObserver(() => {
        if (
          sessionStorage.getItem("e2e-close-seen") === null &&
          document.body?.textContent?.includes(closePage)
        ) {
          sessionStorage.setItem("e2e-close-seen", String(Date.now()));
        }
      }).observe(document, {
        childList: true,
        subtree: true,
        characterData: true,
      });
    },
    { rotateSec: ROTATE_SEC, closePage: CLOSE_PAGE, hold },
  );
}

const closeSeenAt = (guest: Page) =>
  guest.evaluate(() => sessionStorage.getItem("e2e-close-seen"));

async function videoSizes(
  guest: Page,
  sessionId: string,
  participantId: string,
): Promise<Record<string, number>> {
  return guest.evaluate(
    async (parts) => {
      const sizes: Record<string, number> = {};
      let dir = await navigator.storage.getDirectory();
      try {
        for (const part of parts) dir = await dir.getDirectoryHandle(part);
      } catch {
        return sizes;
      }
      for await (const name of (
        dir as unknown as { keys(): AsyncIterable<string> }
      ).keys()) {
        if (/^video-\d+\.mp4$/.test(name)) {
          const handle = await dir.getFileHandle(name);
          sizes[name] = (await handle.getFile()).size;
        }
      }
      return sizes;
    },
    ["Sharecut Recordings", sessionId, "0", participantId],
  );
}

const removals = (guest: Page): Promise<Removal[]> =>
  guest.evaluate(() =>
    JSON.parse(sessionStorage.getItem("e2e-removals") ?? "[]"),
  );

async function hostRows(
  host: Page,
  guest: Page,
  token: string,
): Promise<Row[]> {
  const auth = await guest.evaluate(
    () => (window as unknown as Probe).__videoAuth,
  );
  if (!auth) return [];
  const res = await host.request.get(`/api/rec/${token}/video/segments`, {
    headers: {
      "X-Record-Participant": auth.participant,
      "X-Record-Lease": auth.lease,
    },
  });
  if (!res.ok()) return [];
  return ((await res.json()) as { segments: Row[] }).segments;
}

async function devicePiece(
  guest: Page,
  sessionId: string,
  participantId: string,
) {
  return guest.evaluate(
    async (parts) => {
      let dir = await navigator.storage.getDirectory();
      for (const part of parts) dir = await dir.getDirectoryHandle(part);
      const read = async (name: string) =>
        (await dir.getFileHandle(name)).getFile();
      const video = await read("video-0.mp4");
      const digest = await crypto.subtle.digest(
        "SHA-256",
        await video.arrayBuffer(),
      );
      const record = JSON.parse(await (await read("video-0.json")).text());
      return {
        record: record as {
          state: string;
          startSec: number;
          bytes: number;
          sha256: string;
        },
        size: video.size,
        sha256: [...new Uint8Array(digest)]
          .map((byte) => byte.toString(16).padStart(2, "0"))
          .join(""),
      };
    },
    ["Sharecut Recordings", sessionId, "0", participantId],
  );
}

async function downloadFirstPart(guest: Page, startSec: number) {
  const start = Math.floor(startSec);
  const two = (value: number) => String(value).padStart(2, "0");
  const started = guest.waitForEvent("download");
  await guest
    .getByRole("button", { name: "Save a copy of take 1, part 1" })
    .click();
  const download = await started;
  expect(download.suggestedFilename()).toBe(
    `video-take-1-part-1-from-${two(Math.floor(start / 60))}m${two(start % 60)}s.mp4`,
  );
  const bytes = await readFile(await download.path());
  await expect(
    guest.getByRole("button", { name: "Save again: take 1, part 1" }),
  ).toBeVisible();
  return {
    size: bytes.length,
    sha256: createHash("sha256").update(bytes).digest("hex"),
  };
}

const heldCopies = (sizes: Record<string, number>, rows: Row[]) =>
  rows.filter(
    (row) => sizes[`video-${row.segment_index}.mp4`] === row.byte_length,
  ).length;

type Recorded = { bytes: number; sha256: string; state: string };

async function installRecorderTap(guest: Page) {
  await guest.addInitScript(() => {
    const blobs: Blob[] = [];
    let recorder: MediaRecorder | null = null;
    const Real = window.MediaRecorder;
    window.MediaRecorder = class extends Real {
      constructor(stream: MediaStream, options?: MediaRecorderOptions) {
        super(stream, options);
        recorder = this;
        this.addEventListener("dataavailable", (event) => {
          if (event.data.size > 0) blobs.push(event.data);
        });
      }
    };
    (window as unknown as { __recorded: unknown }).__recorded = async () => {
      const whole = new Blob(blobs);
      const digest = await crypto.subtle.digest(
        "SHA-256",
        await whole.arrayBuffer(),
      );
      return {
        bytes: whole.size,
        sha256: [...new Uint8Array(digest)]
          .map((byte) => byte.toString(16).padStart(2, "0"))
          .join(""),
        state: recorder?.state ?? "none",
      };
    };
  });
}

const recorded = (guest: Page): Promise<Recorded> =>
  guest.evaluate(() =>
    (window as unknown as { __recorded: () => Promise<Recorded> }).__recorded(),
  );

test.beforeAll(async ({ browser }) => {
  const page = await browser.newPage();
  const records = await page.evaluate(() =>
    MediaRecorder.isTypeSupported('video/mp4;codecs="avc1.640028"'),
  );
  await page.close();
  expect(records, "this browser can't record H.264 MP4").toBe(true);
});

test("guest video reaches the host, and only then may the page close", async ({
  browser,
}) => {
  test.setTimeout(420_000);
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [LAPTOP, LAPTOP], async (pages) => {
      const [host, guest] = pages as [Page, Page];
      await markSharecutE2e(host);
      await openProject(host, projectPath, { query: "&e2e=1" });
      await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
      const room = await createRecordRoom(host, projectPath, undefined, {
        withVideo: true,
      });
      const roomDlg = await openHostRecordRoom(host);
      const boot = await host.request.get(
        `/api/rec/${room.guest.token}/bootstrap`,
      );
      expect(await boot.json()).toMatchObject({ video_enabled: true });

      await markSharecutE2e(guest);
      await installGuestProbe(guest, "puts");
      const guestNet = await installNetworkOutage(guest, {
        webSocket: /\/api\/rec\/[^/]+\/ws/,
      });
      await joinAsGuest(guest, room.guest.token, "Ava");
      const guestId = await recordParticipantId(host, projectPath, "Ava");
      const camera = guest.getByRole("button", { name: "Enable camera" });
      const sizes = () => videoSizes(guest, room.session_id, guestId);
      const files = async () => Object.keys(await sizes()).length;

      await camera.click();
      await startHostTake(host, roomDlg, projectPath);
      await expect.poll(files, { timeout: 60_000 }).toBeGreaterThanOrEqual(2);

      await guestNet.drop();
      await guest.reload();
      await ensureHostRecordCommand(host, projectPath, "Pause", "paused");
      guestNet.restore();
      const reconnectMic = guest.getByRole("button", { name: "Reconnect mic" });
      await reconnectMic.click({ timeout: 60_000 });
      await expect(reconnectMic).toBeHidden();
      const beforeRejoin = await files();
      await camera.click();
      await ensureHostRecordCommand(host, projectPath, "Resume", "recording");
      await expect
        .poll(
          () =>
            keeperSegmentWavBytes(
              guest,
              {
                sessionId: room.session_id,
                takeIndex: 0,
                participantId: guestId,
              },
              1,
            ),
          { timeout: 30_000 },
        )
        .toBeGreaterThan(ONE_SECOND_KEEPER_WAV_BYTES);
      await expect
        .poll(files, { timeout: 60_000 })
        .toBeGreaterThanOrEqual(beforeRejoin + 2);
      await stopHostTake(host, roomDlg, projectPath);
      await guest.getByRole("button", { name: "Finish saving" }).click();
      await waitForSegmentsAcked(host, projectPath, [guestId], {
        timeout: 90_000,
      });

      const done = guest.getByRole("button", { name: "Done" });
      const leave = guest.getByRole("button", { name: "Leave room" });
      await expect(leave).not.toHaveAttribute("aria-disabled", "true", {
        timeout: 60_000,
      });
      await expect(done).toBeHidden();
      await expect(guest).not.toHaveTitle(/Saved to project/);
      expect(await closeSeenAt(guest)).toBeNull();

      await leave.click();
      const dialog = guest.getByRole("dialog");
      await expect(dialog).toContainText("The host doesn’t have it yet.");
      await dialog.getByRole("button", { name: "Finish sending" }).click();
      await expect(dialog).toBeHidden();
      expect(await closeSeenAt(guest)).toBeNull();

      const releasedAt = await guest.evaluate(() => {
        sessionStorage.setItem("e2e-hold-puts", "0");
        return Date.now();
      });
      const retry = guest.getByRole("button", { name: "Try again" });
      await expect
        .poll(
          async () => {
            if (await retry.isVisible()) await retry.click();
            const segments = await hostRows(host, guest, room.guest.token);
            const states = segments.map((segment) => segment.state);
            const cutByReload = segments.some(
              (segment) => segment.segment_index === beforeRejoin - 1,
            );
            return cutByReload &&
              states.length >= 3 &&
              states.every((state) => ["staged", "landed"].includes(state))
              ? "sent"
              : states.join(",");
          },
          { timeout: 180_000, intervals: [1_000] },
        )
        .toBe("sent");

      await expect(guest.getByText(SAVED_LINE)).toBeVisible({
        timeout: 90_000,
      });
      expect(Number(await closeSeenAt(guest))).toBeGreaterThan(releasedAt);

      await expect
        .poll(
          async () => {
            const rows = await hostRows(host, guest, room.guest.token);
            const landed = rows.every(
              (row) => row.state === "landed" && row.kept,
            );
            return landed ? heldCopies(await sizes(), rows) : "not landed";
          },
          { timeout: 180_000, intervals: [2_000] },
        )
        .toBe(0);
      const removed = await removals(guest);
      expect(removed.length).toBeGreaterThan(0);
      for (const removal of removed) {
        expect(removal.row, removal.name).toMatchObject({
          state: "landed",
          kept: true,
        });
      }

      await guest.reload();
      await expect(
        guest.getByText(/The copy on this device was removed to free space\./),
      ).toBeVisible({ timeout: 90_000 });
      expect(await removals(guest)).toEqual(removed);
    });
  }, switchE2eProject);
});

test("a host who undoes the landing first keeps the guest's files", async ({
  browser,
}) => {
  test.setTimeout(420_000);
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [LAPTOP, LAPTOP], async (pages) => {
      const [host, guest] = pages as [Page, Page];
      await markSharecutE2e(host);
      await openProject(host, projectPath, { query: "&e2e=1" });
      const room = await createRecordRoom(host, projectPath, undefined, {
        withVideo: true,
      });
      const roomDlg = await openHostRecordRoom(host);
      await markSharecutE2e(guest);
      await installGuestProbe(guest, "status");
      await joinAsGuest(guest, room.guest.token, "Ava");
      const guestId = await recordParticipantId(host, projectPath, "Ava");
      const sizes = () => videoSizes(guest, room.session_id, guestId);

      await guest.getByRole("button", { name: "Enable camera" }).click();
      await startHostTake(host, roomDlg, projectPath);
      await expect
        .poll(async () => Object.keys(await sizes()).length, {
          timeout: 60_000,
        })
        .toBeGreaterThanOrEqual(2);
      await stopHostTake(host, roomDlg, projectPath);
      await waitForSegmentsAcked(host, projectPath, [guestId], {
        timeout: 90_000,
      });
      const states = async () => {
        const rows = await hostRows(host, guest, room.guest.token);
        return [...new Set(rows.map((row) => `${row.state} ${row.kept}`))];
      };
      await expect
        .poll(states, { timeout: 180_000, intervals: [2_000] })
        .toEqual(["landed true"]);
      await postHistoryMove(host, "e2e-undo", "UndoHistory", projectPath);
      await expect.poll(states).toEqual(["landed false"]);
      const before = await sizes();

      await guest.evaluate(() =>
        sessionStorage.setItem("e2e-hold-status", "0"),
      );
      await guest.reload();
      await expect
        .poll(
          () =>
            guest.evaluate(() =>
              (window as unknown as Probe).__videoRows?.map((row) => row.kept),
            ),
          { timeout: 90_000 },
        )
        .toContain(false);
      await expect(guest.getByText("Your video has been sent.")).toBeVisible({
        timeout: 90_000,
      });
      expect(await removals(guest)).toEqual([]);
      expect(await sizes()).toEqual(before);
    });
  }, switchE2eProject);
});

test("a guest saves a copy of unsent video from the room and after leaving", async ({
  browser,
}) => {
  test.setTimeout(420_000);
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [LAPTOP, LAPTOP], async (pages) => {
      const [host, guest] = pages as [Page, Page];
      await markSharecutE2e(host);
      await openProject(host, projectPath, { query: "&e2e=1" });
      const room = await createRecordRoom(host, projectPath, undefined, {
        withVideo: true,
      });
      const roomDlg = await openHostRecordRoom(host);
      await markSharecutE2e(guest);
      await installGuestProbe(guest, "puts");
      await joinAsGuest(guest, room.guest.token, "Ava");
      const guestId = await recordParticipantId(host, projectPath, "Ava");
      const piece = () => devicePiece(guest, room.session_id, guestId);

      await guest.getByRole("button", { name: "Enable camera" }).click();
      await startHostTake(host, roomDlg, projectPath);
      await expect
        .poll(
          async () =>
            Object.keys(await videoSizes(guest, room.session_id, guestId))
              .length,
          { timeout: 60_000 },
        )
        .toBeGreaterThanOrEqual(2);
      await expect(guest.getByText(/^Unsent video on this device/)).toHaveCount(
        0,
      );
      await stopHostTake(host, roomDlg, projectPath);
      await waitForSegmentsAcked(host, projectPath, [guestId], {
        timeout: 90_000,
      });

      const list = guest.getByText(
        /^Unsent video on this device \(\d+ parts\)$/,
      );
      await expect(list).toBeVisible({ timeout: 90_000 });
      const save = guest.getByRole("button", {
        name: "Save a copy of take 1, part 1",
      });
      if (!(await save.isVisible())) await list.click();
      const before = await piece();
      expect(before.record.state).toBe("sealed");
      expect(before.sha256).toBe(before.record.sha256);

      const fromRoom = await downloadFirstPart(guest, before.record.startSec);
      expect(fromRoom).toEqual({
        size: before.record.bytes,
        sha256: before.record.sha256,
      });
      expect(await piece()).toEqual(before);
      await expect(
        guest.getByRole("button", { name: "Save a copy of take 1, part 2" }),
      ).toBeVisible({ timeout: 30_000 });
      await guest.screenshot({
        path: test.info().outputPath("room.png"),
        fullPage: true,
      });

      const leave = guest.getByRole("button", { name: "Leave room" });
      await expect(leave).not.toHaveAttribute("aria-disabled", "true", {
        timeout: 60_000,
      });
      await leave.click();
      await guest
        .getByRole("dialog")
        .getByRole("button", { name: "Leave anyway" })
        .click();
      await expect(
        guest.getByRole("heading", { name: "You left the room" }),
      ).toBeVisible();
      await expect(
        guest.getByRole("heading", { name: /^Unsent video on this device/ }),
      ).toBeVisible();

      const fromCover = await downloadFirstPart(guest, before.record.startSec);
      expect(fromCover).toEqual(fromRoom);
      expect(await piece()).toEqual(before);
      expect(await removals(guest)).toEqual([]);
      await guest.screenshot({
        path: test.info().outputPath("cover.png"),
        fullPage: true,
      });
      await guest.setViewportSize({ width: 390, height: 844 });
      await guest.screenshot({
        path: test.info().outputPath("cover-phone.png"),
        fullPage: true,
      });
    });
  }, switchE2eProject);
});

// Chromium hands over MP4 in pieces seconds apart, so a removal can land before
// any of the take is on disk.
for (const [when, onDisk] of [
  ["before any video reached the disk", false],
  ["after video reached the disk", true],
] as const) {
  test(`removing a guest ${when} keeps every byte their camera recorded`, async ({
    browser,
  }) => {
    test.setTimeout(300_000);
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [LAPTOP, LAPTOP], async (pages) => {
        const [host, guest] = pages as [Page, Page];
        await markSharecutE2e(host);
        await openProject(host, projectPath, { query: "&e2e=1" });
        const room = await createRecordRoom(host, projectPath, undefined, {
          withVideo: true,
        });
        const roomDlg = await openHostRecordRoom(host);
        await markSharecutE2e(guest);
        await installRecorderTap(guest);
        await joinAsGuest(guest, room.guest.token, "Ava");
        const guestId = await recordParticipantId(host, projectPath, "Ava");
        const size = async () =>
          (await videoSizes(guest, room.session_id, guestId))["video-0.mp4"] ??
          0;

        await guest.getByRole("button", { name: "Enable camera" }).click();
        await startHostTake(host, roomDlg, projectPath);
        await expect
          .poll(async () => (onDisk ? size() : (await recorded(guest)).bytes), {
            timeout: 60_000,
          })
          .toBeGreaterThan(0);
        const beforeRemoval = await recorded(guest);
        await removeGuest(host, projectPath, guestId);

        await expect
          .poll(async () => (await recorded(guest)).state, { timeout: 60_000 })
          .toBe("inactive");
        const whole = await recorded(guest);
        expect(whole.bytes).toBeGreaterThan(beforeRemoval.bytes);
        await expect.poll(size, { timeout: 30_000 }).toBe(whole.bytes);
        await expect
          .poll(
            async () =>
              (await devicePiece(guest, room.session_id, guestId)).record.state,
            { timeout: 30_000 },
          )
          .toBe("sealed");
        const piece = await devicePiece(guest, room.session_id, guestId);
        expect(piece.sha256).toBe(whole.sha256);
        expect(piece.record).toMatchObject({
          bytes: whole.bytes,
          sha256: whole.sha256,
        });
      });
    }, switchE2eProject);
  });
}
