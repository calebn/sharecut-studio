import { type Browser, expect, type Page, test } from "@playwright/test";
import { KEEPER_OPFS_ROOT } from "../src/record/keeper/opfsPath";
import {
  type KeeperRef,
  keeperSegmentWavBytes,
  ONE_SECOND_KEEPER_PCM_BYTES,
} from "./keeperOpfs";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import { LAPTOP, type LiveTake, withLiveTake } from "./recordLiveTake";
import { ensureHostRecordCommand, hostRecordSnapshot } from "./recordRoom";

const SAVED = "Saved to project. You can close this page.";

test.use({
  launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] },
});

/** SHA-256 of the guest's first keeper file, as it lies on their device. */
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

/** Remove the guest, and return the recording-clock second it happened at. */
async function removeGuest({ host, projectPath, guestId }: LiveTake) {
  const removed = await host.request.post("/api/record/command", {
    data: {
      path: projectPath,
      command_type: "RemoveParticipant",
      payload: { participant_id: guestId },
    },
  });
  expect(removed.ok(), await removed.text()).toBeTruthy();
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

/** Where the guest's landed clip ends, in seconds from the start of the take. */
async function landedClipEnd({ host, projectPath, guestId }: LiveTake) {
  const hostFile = await host.request.get("/api/record/upload", {
    params: { path: projectPath },
  });
  const { segments } = (await hostFile.json()) as {
    segments: {
      participant_id: string;
      join_offset_ms?: number | null;
      byte_length?: number | null;
      landed?: boolean;
    }[];
  };
  const row = segments.find((entry) => entry.participant_id === guestId);
  expect(row?.landed, JSON.stringify(segments)).toBe(true);
  const res = await host.request.get("/api/project", {
    params: { path: projectPath, phase: "full" },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
  const body = (await res.json()) as {
    clips: {
      tracks: Record<string, { source_start: number; source_end: number }[]>;
    };
  };
  const clips = body.clips.tracks[guestId] ?? [];
  expect(clips).toHaveLength(1);
  const clip = clips[0];
  return (
    (clip?.source_end ?? 0) -
    (clip?.source_start ?? 0) +
    (row?.join_offset_ms ?? 0) / 1000
  );
}

test.describe("a guest the host removes mid-take", () => {
  test("sends what came before the removal, though the page recorded past it", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.setTimeout(300_000);
    await withLiveTake(browser, LAPTOP, async (take) => {
      const { guest, host, projectPath, guestKeeper, guestNet } = take;
      const upload = await blockUploads(guest);
      // The page does not hear of the removal for a while, so it records past it.
      await guestNet.drop();
      const removedAtSec = await removeGuest(take);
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
      console.log(
        `removed at ${removedAtSec.toFixed(3)}s, clip ends at ${end.toFixed(3)}s, device file ${(
          (await keeperSegmentWavBytes(guest, guestKeeper, 0)) /
            ONE_SECOND_KEEPER_PCM_BYTES
        ).toFixed(3)}s`,
      );
      expect(Math.abs(end - removedAtSec)).toBeLessThan(0.1);
      expect(await deviceFileHash(guest, guestKeeper)).toBe(before);
    });
  });

  test("still sends after the page is reloaded", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.setTimeout(300_000);
    await withLiveTake(browser, LAPTOP, async (take) => {
      const { guest, host, projectPath, guestKeeper } = take;
      const upload = await blockUploads(guest);
      const removedAtSec = await removeGuest(take);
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
      console.log(
        `removed at ${removedAtSec.toFixed(3)}s, clip ends at ${end.toFixed(3)}s`,
      );
      // The page sealed its file when it heard, a network delay after the cut.
      expect(end).toBeLessThan(removedAtSec + 0.1);
      expect(end).toBeGreaterThan(removedAtSec - 0.5);
      expect(await deviceFileHash(guest, guestKeeper)).toBe(before);
    });
  });
});
