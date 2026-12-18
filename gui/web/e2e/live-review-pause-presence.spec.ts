import { expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { postDocumentCommand, waiveRefineGate } from "./documentCommand";
import { withShareableProject } from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openPreparedHostShare,
} from "./shareNavigation";
import { goToStage, openPanel, openProjectDialog } from "./stageNav";
import { parseTimecodeSec } from "./timecode";
import { withBrowserPages } from "./twoBrowserPages";

const DESKTOP = {
  viewport: { width: 1280, height: 800 },
  deviceScaleFactor: 1,
  reducedMotion: "reduce" as const,
};

const LIVE_SYNC_TIMEOUT_MS = 15_000;

async function clockSec(page: Page): Promise<number> {
  return parseTimecodeSec(await page.locator(".sys-player-now").innerText());
}

async function totalSec(page: Page): Promise<number> {
  const raw = await page.locator(".sys-player-total").innerText();
  return parseTimecodeSec(raw.replace(/^\s*\/\s*/, ""));
}

function observePauseStates(page: Page): () => boolean[] {
  const states: boolean[] = [];
  page.on("websocket", (socket) => {
    socket.on("framereceived", ({ payload }) => {
      if (typeof payload !== "string") return;
      try {
        const frame = JSON.parse(payload) as {
          plane?: string;
          type?: string;
          sharing_paused?: unknown;
        };
        if (
          frame.plane === "document" &&
          frame.type === "SharePauseState" &&
          typeof frame.sharing_paused === "boolean"
        ) {
          states.push(frame.sharing_paused);
        }
      } catch {
        return;
      }
    });
  });
  return () => [...states];
}

function observePinnedSession(page: Page): {
  leaks: () => number;
  deltas: () => number;
  snapshots: () => number;
} {
  let leaks = 0;
  let deltas = 0;
  let snapshots = 0;
  page.on("websocket", (socket) => {
    socket.on("framereceived", ({ payload }) => {
      if (typeof payload !== "string") return;
      try {
        const frame = JSON.parse(payload) as {
          plane?: string;
          type?: string;
          snapshot?: {
            clients?: Record<string, { meta?: { editing?: unknown } }>;
          };
          clients?: Record<string, { meta?: { editing?: unknown } }>;
          changes?: {
            editing?: unknown;
            meta?: { editing?: unknown };
          };
        };
        if (frame.plane !== "session") return;
        if (frame.type === "Snapshot") snapshots += 1;
        if (frame.type === "PresenceDelta") {
          deltas += 1;
          if (
            frame.changes?.meta?.editing != null ||
            frame.changes?.editing != null
          ) {
            leaks += 1;
          }
        }
        const clients = frame.snapshot?.clients ?? frame.clients;
        if (!clients || typeof clients !== "object") return;
        for (const client of Object.values(clients)) {
          if (client?.meta?.editing != null) leaks += 1;
        }
      } catch {
        return;
      }
    });
  });
  return {
    leaks: () => leaks,
    deltas: () => deltas,
    snapshots: () => snapshots,
  };
}

async function openInviteDialog(hostPage: Page) {
  const dialog = hostPage.getByRole("dialog", { name: "Invite" });
  if (!(await dialog.isVisible())) {
    await openProjectDialog(hostPage, "share");
    await expect(dialog).toBeVisible({ timeout: LIVE_SYNC_TIMEOUT_MS });
  }
  return dialog;
}

async function toggleSharePauseInInvite(
  hostPage: Page,
  linkLabel: string,
  action: "Pause sharing" | "Resume sharing",
): Promise<void> {
  const dialog = await openInviteDialog(hostPage);
  await dialog.getByRole("button", { name: `More for ${linkLabel}` }).click();
  await hostPage.getByRole("menuitemradio", { name: action }).click();
}

async function verifyAudioPlays(page: Page): Promise<void> {
  const playBtn = page.getByRole("button", { name: "Play", exact: true });
  const pauseBtn = page.getByRole("button", { name: "Pause", exact: true });
  const before = await clockSec(page);
  await playBtn.click();
  await expect(pauseBtn).toBeVisible({ timeout: LIVE_SYNC_TIMEOUT_MS });
  await expect
    .poll(() => clockSec(page), { timeout: LIVE_SYNC_TIMEOUT_MS })
    .toBeGreaterThan(before + 1.0);
  await pauseBtn.click();
  await expect(playBtn).toBeVisible({ timeout: LIVE_SYNC_TIMEOUT_MS });
}

test.describe("Live review presence and pause sharing", () => {
  test("shows host Being edited presence to unpinned guest, pauses/resumes live without reload, isolates edits, keeps audio and comments working, and never exposes it to pinned guests", async ({
    browser,
  }) => {
    test.setTimeout(120_000);
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [DESKTOP, DESKTOP, DESKTOP],
        async ([host, liveEditor, pinnedViewer]) => {
          const hostPage = host!;
          const editorPage = liveEditor!;
          const pinnedPage = pinnedViewer!;

          await openPreparedHostShare(hostPage, projectPath);
          await waiveRefineGate(
            hostPage,
            "live review pause presence e2e",
            projectPath,
          );
          await goToStage(hostPage, "edit");

          const editorToken = await createReviewShare(
            hostPage,
            projectPath,
            "editor",
          );
          const pinnedToken = await createReviewShare(
            hostPage,
            projectPath,
            "viewer",
            { frozen: true },
          );

          const pauseStates = observePauseStates(editorPage);
          const pinnedSession = observePinnedSession(pinnedPage);
          await openGuestShare(editorPage, editorToken);
          await goToStage(editorPage, "edit");
          await openGuestShare(pinnedPage, pinnedToken);

          const initialTotal = await totalSec(editorPage);
          expect(initialTotal).toBeGreaterThan(4);

          const hostClips = hostPage.getByTestId("timeline-clip");
          expect(await hostClips.count()).toBeGreaterThanOrEqual(2);

          // 1. Host selects clip 0 -> unpinned live guest sees "Being edited"
          // active-region overlay, while pinned guest receives the post-click
          // PresenceDelta and a fresh Snapshot while selection is active with
          // zero meta.editing leaks and zero overlay elements.
          const deltasBeforeClick = pinnedSession.deltas();
          await hostPage.bringToFront();
          await hostClips.first().locator(".clip-hit").click();

          const editingRegion = editorPage.locator(".sys-presence-editing");
          await expect(editingRegion.first()).toBeVisible({
            timeout: LIVE_SYNC_TIMEOUT_MS,
          });
          await expect(
            editingRegion.first().locator(".sys-presence-editing-tag"),
          ).toHaveText("Being edited");
          const editingBox = await editingRegion.first().boundingBox();
          expect(editingBox?.width ?? 0).toBeGreaterThan(0);
          expect(editingBox?.height ?? 0).toBeGreaterThan(0);

          await expect
            .poll(() => pinnedSession.deltas(), {
              timeout: LIVE_SYNC_TIMEOUT_MS,
            })
            .toBeGreaterThan(deltasBeforeClick);
          const snapshotsBeforeReload = pinnedSession.snapshots();
          await openGuestShare(pinnedPage, pinnedToken);
          await expect
            .poll(() => pinnedSession.snapshots(), {
              timeout: LIVE_SYNC_TIMEOUT_MS,
            })
            .toBeGreaterThan(snapshotsBeforeReload);
          await expect(pinnedPage.locator(".sys-presence-editing")).toHaveCount(
            0,
          );
          expect(pinnedSession.leaks()).toBe(0);

          await expectPageAxeClean(editorPage);

          // 2. Select a distinct clip (last) right before opening Invite so the
          // host starts a fresh 15s EDITING_IDLE_MS window (no axe timing race),
          // confirm the marker stays live while Invite is open, then click
          // "Pause sharing" -> live guest receives SharePauseState without
          // reload, "Being edited" clears, and header shows "Updates paused".
          await hostPage.bringToFront();
          await hostClips.last().locator(".clip-hit").click();
          await expect(editingRegion.first()).toBeVisible({
            timeout: LIVE_SYNC_TIMEOUT_MS,
          });

          const inviteDialog = await openInviteDialog(hostPage);
          await expect(editingRegion.first()).toBeVisible();
          await toggleSharePauseInInvite(
            hostPage,
            "Editor link",
            "Pause sharing",
          );

          await expect(inviteDialog).toContainText("Updates paused", {
            timeout: LIVE_SYNC_TIMEOUT_MS,
          });

          await expect
            .poll(() => pauseStates(), { timeout: LIVE_SYNC_TIMEOUT_MS })
            .toEqual([true]);
          await expect(editingRegion).toHaveCount(0, {
            timeout: LIVE_SYNC_TIMEOUT_MS,
          });
          await expect(editorPage.locator(".sys-version-paused")).toBeVisible({
            timeout: LIVE_SYNC_TIMEOUT_MS,
          });
          await expect(editorPage.locator(".sys-version-paused")).toContainText(
            "Updates paused",
          );

          // Confirm pinned viewer row never offers Pause/Resume sharing.
          await inviteDialog
            .getByRole("button", { name: "More for Viewer link" })
            .click();
          await expect(
            hostPage.getByRole("menuitemradio", {
              name: /Pause sharing|Resume sharing/,
            }),
          ).toHaveCount(0);
          await hostPage.keyboard.press("Escape");

          await expectPageAxeClean(hostPage);
          await expectPageAxeClean(editorPage);
          await hostPage.keyboard.press("Escape");
          await expect(inviteDialog).toHaveCount(0);

          // 3. While paused: host ripple-cuts [0, 2). Host duration shrinks,
          // paused guest keeps pre-pause duration, audio stays playable, and
          // guest comments still post live to both guest and host.
          await postDocumentCommand(
            hostPage,
            "e2e-pause-ripple-cut",
            "CutRange",
            {
              start: 0,
              end: 2,
              mode: "ripple",
              use_inaudible_opt: false,
              override_audio_checks: true,
            },
            projectPath,
          );

          await expect
            .poll(() => totalSec(hostPage), { timeout: LIVE_SYNC_TIMEOUT_MS })
            .toBeLessThan(initialTotal - 1.5);

          await verifyAudioPlays(editorPage);

          const pausedComment = "Comment posted while updates paused";
          await goToStage(editorPage, "review");
          const compose = editorPage.locator(".rv-compose");
          await compose
            .getByRole("textbox", { name: "Comment", exact: true })
            .fill(pausedComment);
          await compose
            .getByRole("button", { name: "Post", exact: true })
            .click();
          await expect(editorPage.getByText(pausedComment).first()).toBeVisible(
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );

          await openPanel(hostPage, "comments");
          await expect(hostPage.getByText(pausedComment).first()).toBeVisible({
            timeout: LIVE_SYNC_TIMEOUT_MS,
          });

          // Even after the live comment WS roundtrip, the paused guest's
          // timeline duration stays frozen at the pre-pause snapshot.
          await goToStage(editorPage, "edit");
          await expect(editorPage.locator(".sys-version-paused")).toBeVisible();
          expect(await totalSec(editorPage)).toBeCloseTo(initialTotal, 1);

          // 4. Host clicks "Resume sharing" -> guest receives SharePauseState
          // (false), "Updates paused" clears, and the host's paused-window cut
          // catches up live without page reload.
          await toggleSharePauseInInvite(
            hostPage,
            "Editor link",
            "Resume sharing",
          );

          await expect
            .poll(() => pauseStates(), { timeout: LIVE_SYNC_TIMEOUT_MS })
            .toEqual([true, false]);
          await expect(editorPage.locator(".sys-version-paused")).toHaveCount(
            0,
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
          await expect
            .poll(() => totalSec(editorPage), { timeout: LIVE_SYNC_TIMEOUT_MS })
            .toBeLessThan(initialTotal - 1.5);

          await hostPage.keyboard.press("Escape");
          await expect(inviteDialog).toHaveCount(0);
          await goToStage(hostPage, "edit");
          // Clip `last()` was selected before Pause, so selecting `first()` here
          // guarantees nextKey !== lastEditingKey and starts a fresh 15s window.
          await hostPage.bringToFront();
          await hostClips.first().locator(".clip-hit").click();
          await expect(editingRegion.first()).toBeVisible({
            timeout: LIVE_SYNC_TIMEOUT_MS,
          });

          await expectPageAxeClean(hostPage);
          await expectPageAxeClean(editorPage);
        },
      );
    });
  });

  test("pauses and resumes an unpinned Commenter link live with playable audio and working comments", async ({
    browser,
  }) => {
    test.setTimeout(120_000);
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [DESKTOP, DESKTOP],
        async ([host, liveCommenter]) => {
          const hostPage = host!;
          const commenterPage = liveCommenter!;

          await openPreparedHostShare(hostPage, projectPath);
          await waiveRefineGate(
            hostPage,
            "live review commenter pause e2e",
            projectPath,
          );
          await goToStage(hostPage, "edit");

          const commenterToken = await createReviewShare(
            hostPage,
            projectPath,
            "commenter",
          );
          const pauseStates = observePauseStates(commenterPage);
          await openGuestShare(commenterPage, commenterToken);

          const initialTotal = await totalSec(commenterPage);
          expect(initialTotal).toBeGreaterThan(4);

          await toggleSharePauseInInvite(
            hostPage,
            "Commenter link",
            "Pause sharing",
          );

          await expect
            .poll(() => pauseStates(), { timeout: LIVE_SYNC_TIMEOUT_MS })
            .toEqual([true]);
          await expect(
            commenterPage.locator(".sys-version-paused"),
          ).toBeVisible({ timeout: LIVE_SYNC_TIMEOUT_MS });
          await expect(
            commenterPage.locator(".sys-version-paused"),
          ).toContainText("Updates paused");

          await expectPageAxeClean(commenterPage);

          // Host cuts [0, 2) while paused: commenter stays on pre-pause audio
          // and duration, can play audio, and can post a comment.
          await hostPage.keyboard.press("Escape");
          await postDocumentCommand(
            hostPage,
            "e2e-commenter-pause-cut",
            "CutRange",
            {
              start: 0,
              end: 2,
              mode: "ripple",
              use_inaudible_opt: false,
              override_audio_checks: true,
            },
            projectPath,
          );
          await expect
            .poll(() => totalSec(hostPage), { timeout: LIVE_SYNC_TIMEOUT_MS })
            .toBeLessThan(initialTotal - 1.5);

          await verifyAudioPlays(commenterPage);

          const note = "Commenter note during pause";
          const compose = commenterPage.locator(".rv-compose");
          await compose
            .getByRole("textbox", { name: "Comment", exact: true })
            .fill(note);
          await compose
            .getByRole("button", { name: "Post", exact: true })
            .click();
          await expect(commenterPage.getByText(note).first()).toBeVisible({
            timeout: LIVE_SYNC_TIMEOUT_MS,
          });
          await openPanel(hostPage, "comments");
          await expect(hostPage.getByText(note).first()).toBeVisible({
            timeout: LIVE_SYNC_TIMEOUT_MS,
          });
          expect(await totalSec(commenterPage)).toBeCloseTo(initialTotal, 1);

          // Resume sharing -> Commenter catches up live without reload.
          await toggleSharePauseInInvite(
            hostPage,
            "Commenter link",
            "Resume sharing",
          );
          await expect
            .poll(() => pauseStates(), { timeout: LIVE_SYNC_TIMEOUT_MS })
            .toEqual([true, false]);
          await expect(
            commenterPage.locator(".sys-version-paused"),
          ).toHaveCount(0, { timeout: LIVE_SYNC_TIMEOUT_MS });
          await expect
            .poll(() => totalSec(commenterPage), {
              timeout: LIVE_SYNC_TIMEOUT_MS,
            })
            .toBeLessThan(initialTotal - 1.5);

          await expectPageAxeClean(commenterPage);
        },
      );
    });
  });
});
