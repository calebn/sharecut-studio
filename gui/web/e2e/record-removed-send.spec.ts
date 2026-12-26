import { expect, type Page, test } from "@playwright/test";
import { KEEPER_OPFS_ROOT } from "../src/record/keeper/opfsPath";
import {
  type KeeperRef,
  keeperSegmentWavBytes,
  ONE_SECOND_KEEPER_PCM_BYTES,
} from "./keeperOpfs";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import { LAPTOP, type LiveTake, withLiveTake } from "./recordLiveTake";
import {
  ensureHostRecordCommand,
  hostRecordSnapshot,
  removeGuest,
} from "./recordRoom";

const SAVED = "Saved to project. You can close this page.";
const SEAL_LAG_SEC = 0.5;

test.use({
  launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] },
});

async function deviceFileHash(page: Page, keeper: KeeperRef): Promise<string> {
  return page.evaluate(
    async ({ root, sessionId, takeIndex, participantId }) => {
      let dir = await navigator.storage.getDirectory();
      for (const name of [root, sessionId, String(takeIndex), participantId]) {
        dir = await dir.getDirectoryHandle(name);
      }
      const file = await (await dir.getFileHandle("0.wav")).getFile();
      const digest = await crypto.subtle.digest(
        "SHA-256",
        await file.arrayBuffer(),
      );
      return Array.from(new Uint8Array(digest), (byte) =>
        byte.toString(16).padStart(2, "0"),
      ).join("");
    },
    { root: KEEPER_OPFS_ROOT, ...keeper },
  );
}

async function blockUploads(guest: Page) {
  const upload = { blocked: true };
  await guest.route(/\/api\/rec\/[^/]+\/upload/, (route) =>
    upload.blocked ? route.abort("failed") : route.fallback(),
  );
  return upload;
}

async function removeWithTheDialog({ roomDlg, host }: LiveTake) {
  await roomDlg.getByRole("button", { name: "Options for Ava" }).click();
  await host.getByRole("menuitem", { name: "Remove from room" }).click();
  const ask = host.getByRole("dialog", { name: "Remove Ava from the room?" });
  await ask
    .getByRole("checkbox", {
      name: "Also stop adding recordings they already made",
    })
    .check();
  await ask.getByRole("button", { name: "Remove", exact: true }).click();
}

async function endRoom({ host, projectPath, room }: LiveTake) {
  const ended = await host.request.post(
    `/api/shares/rooms/${room.session_id}/revoke`,
    { data: { path: projectPath } },
  );
  expect(ended.ok(), await ended.text()).toBeTruthy();
}

async function expectRemovedCopy(guest: Page, keeper: KeeperRef) {
  await expect(
    guest.getByRole("heading", { name: "The host removed you" }),
  ).toBeVisible({ timeout: 60_000 });
  await expect(guest.getByText(/recovery link/)).toHaveCount(0);
  const before = await deviceFileHash(guest, keeper);
  const download = guest.waitForEvent("download");
  await guest.getByRole("button", { name: "Save my recording" }).click();
  expect((await download).suggestedFilename()).toMatch(/\.(zip|wav)$/);
  expect(await deviceFileHash(guest, keeper)).toBe(before);
}

/** Nothing leaves the page, so its copy is still unsent; status answers are real. */
async function blockStatusAndUploads(guest: Page) {
  await guest.route(/\/api\/rec\/[^/]+\/upload/, (route) =>
    route.request().method() === "GET"
      ? route.fallback()
      : route.abort("failed"),
  );
}

async function removeGuestMidTake({ host, projectPath, guestId }: LiveTake) {
  await removeGuest(host, projectPath, guestId);
  const snapshot = (await hostRecordSnapshot(host, projectPath)) as unknown as {
    takes: {
      session_start_wall_ms: number;
      consent_windows: Record<string, { end_wall_ms: number }[]>;
    }[];
  };
  const take = snapshot.takes[0];
  const window = take?.consent_windows[guestId]?.at(-1);
  expect(window).toBeTruthy();
  return (
    ((window?.end_wall_ms ?? 0) - (take?.session_start_wall_ms ?? 0)) / 1000
  );
}

async function landedClips({ host, projectPath, guestId }: LiveTake) {
  const hostFile = await host.request.get("/api/record/upload", {
    params: { path: projectPath },
  });
  const { segments } = (await hostFile.json()) as {
    segments: {
      participant_id: string;
      segment_index: number;
      join_offset_ms?: number | null;
      landed?: boolean;
    }[];
  };
  const rows = segments
    .filter((entry) => entry.participant_id === guestId)
    .sort((a, b) => a.segment_index - b.segment_index);
  expect(
    rows.every((row) => row.landed),
    JSON.stringify(segments),
  ).toBe(true);
  const res = await host.request.get("/api/project", {
    params: { path: projectPath, phase: "full" },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
  const body = (await res.json()) as {
    clips: {
      tracks: Record<
        string,
        { source_start: number; source_end: number; timeline_start: number }[]
      >;
    };
  };
  const clips = (body.clips.tracks[guestId] ?? []).sort(
    (a, b) => a.timeline_start - b.timeline_start,
  );
  expect(clips).toHaveLength(rows.length);
  return clips.map((clip, at) => ({
    joinSec: (rows[at]?.join_offset_ms ?? 0) / 1000,
    lengthSec: clip.source_end - clip.source_start,
    timelineSec: clip.timeline_start,
  }));
}

async function landedClipEnd(take: LiveTake) {
  const clips = await landedClips(take);
  expect(clips).toHaveLength(1);
  return (clips[0]?.joinSec ?? 0) + (clips[0]?.lengthSec ?? 0);
}

test.describe("a guest the host removes mid-take", () => {
  test("sends what came before the removal, though the page recorded past it", async ({
    browser,
  }) => {
    test.setTimeout(300_000);
    await withLiveTake(browser, LAPTOP, async (take) => {
      const { guest, host, projectPath, guestKeeper, guestNet } = take;
      const upload = await blockUploads(guest);
      await guestNet.drop();
      const removedAtSec = await removeGuestMidTake(take);
      const past = Math.ceil((removedAtSec + 3) * ONE_SECOND_KEEPER_PCM_BYTES);
      await expect
        .poll(() => keeperSegmentWavBytes(guest, guestKeeper, 0), {
          timeout: 60_000,
        })
        .toBeGreaterThan(past);
      await ensureHostRecordCommand(host, projectPath, "Stop", "stopped");
      guestNet.restore();
      await expect(
        guest.getByRole("button", { name: "Save my recording" }),
      ).toBeVisible({ timeout: 60_000 });
      await expect(guest.getByText("Recordings to send")).toBeHidden();
      const before = await deviceFileHash(guest, guestKeeper);

      upload.blocked = false;
      await expect(guest.getByText(SAVED)).toBeVisible({ timeout: 60_000 });

      const end = await landedClipEnd(take);
      expect(Math.abs(end - removedAtSec)).toBeLessThan(0.1);
      expect(await deviceFileHash(guest, guestKeeper)).toBe(before);
    });
  });

  test("still sends after the page is reloaded", async ({ browser }) => {
    test.setTimeout(300_000);
    await withLiveTake(browser, LAPTOP, async (take) => {
      const { guest, host, projectPath, guestKeeper } = take;
      const upload = await blockUploads(guest);
      const removedAtSec = await removeGuestMidTake(take);
      await expect(
        guest.getByRole("button", { name: "Save my recording" }),
      ).toBeVisible({ timeout: 60_000 });
      const before = await deviceFileHash(guest, guestKeeper);
      await ensureHostRecordCommand(host, projectPath, "Stop", "stopped");

      await guest.reload();
      upload.blocked = false;
      await expect(guest.getByText(SAVED)).toBeVisible({ timeout: 60_000 });
      await expect(
        guest.getByRole("heading", { name: "This session has ended" }),
      ).toBeVisible();

      const end = await landedClipEnd(take);
      expect(end).toBeLessThan(removedAtSec + 0.1);
      expect(end).toBeGreaterThan(removedAtSec - SEAL_LAG_SEC);
      expect(await deviceFileHash(guest, guestKeeper)).toBe(before);
    });
  });

  test("leaves out a pause the page never heard of, and keeps both sides of it", async ({
    browser,
  }) => {
    test.setTimeout(300_000);
    await withLiveTake(browser, LAPTOP, async (take) => {
      const { guest, host, projectPath, guestKeeper, guestNet } = take;
      const recordsSeconds = async (seconds: number) => {
        const from = await keeperSegmentWavBytes(guest, guestKeeper, 0);
        await expect
          .poll(() => keeperSegmentWavBytes(guest, guestKeeper, 0), {
            timeout: 60_000,
          })
          .toBeGreaterThan(from + seconds * ONE_SECOND_KEEPER_PCM_BYTES);
      };
      const upload = await blockUploads(guest);
      await guestNet.drop();
      await ensureHostRecordCommand(host, projectPath, "Pause", "paused");
      await recordsSeconds(3);
      await ensureHostRecordCommand(host, projectPath, "Resume", "recording");
      await recordsSeconds(3);
      const removedWallSec = await removeGuestMidTake(take);
      await recordsSeconds(1);
      await ensureHostRecordCommand(host, projectPath, "Stop", "stopped");
      const [pause] =
        (await hostRecordSnapshot(host, projectPath)).takes?.[0]?.pauses ?? [];
      const pauseSec =
        ((pause?.resume_wall_ms ?? 0) - (pause?.pause_wall_ms ?? 0)) / 1000;
      expect(pauseSec).toBeGreaterThan(2);

      guestNet.restore();
      await expect(
        guest.getByRole("button", { name: "Save my recording" }),
      ).toBeVisible({ timeout: 60_000 });
      const before = await deviceFileHash(guest, guestKeeper);
      upload.blocked = false;
      await expect(guest.getByText(SAVED)).toBeVisible({ timeout: 60_000 });

      const clips = await landedClips(take);
      expect(clips).toHaveLength(2);
      const [first, second] = clips as [
        (typeof clips)[number],
        (typeof clips)[number],
      ];
      const pausedAtSec = second.joinSec;
      expect(
        Math.abs(first.joinSec + first.lengthSec - pausedAtSec),
      ).toBeLessThan(0.1);
      expect(
        Math.abs(
          second.joinSec + second.lengthSec - (removedWallSec - pauseSec),
        ),
      ).toBeLessThan(0.1);
      expect(
        Math.abs(
          second.timelineSec -
            first.timelineSec -
            (pausedAtSec - first.joinSec),
        ),
      ).toBeLessThan(0.1);
      expect(await deviceFileHash(guest, guestKeeper)).toBe(before);
    });
  });
});

test.describe("a removed guest this page can send nothing more for", () => {
  test("is told the host refused their recordings: at once, reloaded, and after End room", async ({
    browser,
  }) => {
    test.setTimeout(300_000);
    await withLiveTake(browser, LAPTOP, async (take) => {
      const { guest, host, projectPath, guestKeeper } = take;
      await blockStatusAndUploads(guest);
      await removeWithTheDialog(take);
      const refusal = guest.getByText(
        /isn't accepting more recordings from you\./,
      );
      await expectRemovedCopy(guest, guestKeeper);
      await expect(refusal).toBeVisible();
      await ensureHostRecordCommand(host, projectPath, "Stop", "stopped");

      await guest.reload();
      await expectRemovedCopy(guest, guestKeeper);
      await expect(refusal).toBeVisible();

      await endRoom(take);
      await guest.reload();
      await expectRemovedCopy(guest, guestKeeper);
      await expect(refusal).toBeVisible();
    });
  });

  test("still says a refused guest's recording is saved when all of it was", async ({
    browser,
  }) => {
    test.setTimeout(300_000);
    await withLiveTake(browser, LAPTOP, async (take) => {
      const { guest, host, projectPath } = take;
      await ensureHostRecordCommand(host, projectPath, "Stop", "stopped");
      await expect(guest.getByText("Saved to project").first()).toBeVisible({
        timeout: 60_000,
      });
      await expect.poll(async () => (await landedClips(take)).length).toBe(1);

      await removeWithTheDialog(take);

      await expect(
        guest.getByText("Your recording is saved to the host's project."),
      ).toBeVisible({ timeout: 60_000 });
      await expect(
        guest.getByText(/isn't accepting more recordings from you\./),
      ).toBeVisible();
    });
  });

  test("asks an ordinary removed guest for no recovery link after End room", async ({
    browser,
  }) => {
    test.setTimeout(300_000);
    await withLiveTake(browser, LAPTOP, async (take) => {
      const { guest, host, projectPath, guestKeeper } = take;
      await blockStatusAndUploads(guest);
      await removeGuestMidTake(take);
      await expect(
        guest.getByRole("button", { name: "Save my recording" }),
      ).toBeVisible({ timeout: 60_000 });
      await ensureHostRecordCommand(host, projectPath, "Stop", "stopped");
      await endRoom(take);

      await guest.reload();
      await expectRemovedCopy(guest, guestKeeper);
      await expect(
        guest.getByText(/isn't accepting more recordings/),
      ).toHaveCount(0);
    });
  });
});
