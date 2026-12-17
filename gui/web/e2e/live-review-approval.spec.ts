import { expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { postDocumentCommand, postHistoryMove } from "./documentCommand";
import { withShareableProject } from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openHostShare,
} from "./shareNavigation";
import { goToStage } from "./stageNav";
import { withBrowserPages } from "./twoBrowserPages";

const DESKTOP = {
  viewport: { width: 1280, height: 800 },
  deviceScaleFactor: 1,
  reducedMotion: "reduce" as const,
};

const LIVE_SYNC_TIMEOUT_MS = 15_000;

function approvalBar(page: Page) {
  return page.getByRole("region", { name: "Episode approval" });
}

test.describe("Live review episode approvals", () => {
  test("syncs approve, non-audio stability, audio change, undo, re-approve, and clear live across host, commenter, and viewer", async ({
    browser,
  }) => {
    test.setTimeout(90_000);
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [DESKTOP, DESKTOP, DESKTOP],
        async ([host, commenter, viewer]) => {
          const hostPage = host!;
          const commenterPage = commenter!;
          const viewerPage = viewer!;

          await openHostShare(hostPage, projectPath);
          await goToStage(hostPage, "review");

          const commenterToken = await createReviewShare(
            hostPage,
            projectPath,
            "commenter",
          );
          const viewerToken = await createReviewShare(
            hostPage,
            projectPath,
            "viewer",
          );

          await openGuestShare(commenterPage, commenterToken);
          await openGuestShare(viewerPage, viewerToken);

          // Initially no approval exists: host and viewer stay clean/hidden,
          // while the live Commenter sees the 1-tap "Approve episode" action.
          await expect(approvalBar(hostPage)).toHaveCount(0, {
            timeout: LIVE_SYNC_TIMEOUT_MS,
          });
          await expect(approvalBar(viewerPage)).toHaveCount(0, {
            timeout: LIVE_SYNC_TIMEOUT_MS,
          });
          const commenterBar = approvalBar(commenterPage);
          await expect(commenterBar).toBeVisible({
            timeout: LIVE_SYNC_TIMEOUT_MS,
          });
          await expect(commenterBar).toHaveAttribute(
            "data-approval-status",
            "none",
          );
          const approveBtn = commenterBar.getByRole("button", {
            name: "Approve episode",
          });
          await expect(approveBtn).toBeVisible();

          // 1. Commenter taps "Approve episode" -> Host and Viewer update live without reload.
          await approveBtn.click();

          const hostBar = approvalBar(hostPage);
          const viewerBar = approvalBar(viewerPage);
          await expect(commenterBar).toHaveAttribute(
            "data-approval-status",
            "approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
          await expect(hostBar).toBeVisible({ timeout: LIVE_SYNC_TIMEOUT_MS });
          await expect(hostBar).toHaveAttribute(
            "data-approval-status",
            "approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
          await expect(viewerBar).toBeVisible({
            timeout: LIVE_SYNC_TIMEOUT_MS,
          });
          await expect(viewerBar).toHaveAttribute(
            "data-approval-status",
            "approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
          // Viewer stays strictly read-only: no approve/withdraw/clear buttons.
          await expect(viewerBar.getByRole("button")).toHaveCount(0);

          // Full-page axe checks across Host and Guest Review views.
          await expectPageAxeClean(hostPage);
          await expectPageAxeClean(commenterPage);
          await expectPageAxeClean(viewerPage);

          // 2. Host non-audio edit (adding a comment) keeps approval intact on every tab.
          await postDocumentCommand(
            hostPage,
            "e2e-approval-host",
            "AddComment",
            {
              body: "Non-audio editorial note",
              author: "Host",
              timeline_start: 5,
            },
            projectPath,
          );
          // Wait for the new comment to arrive live on the guest so we know WS sync ran.
          await expect(
            commenterPage.getByText("Non-audio editorial note").first(),
          ).toBeVisible({ timeout: LIVE_SYNC_TIMEOUT_MS });
          await expect(hostBar).toHaveAttribute(
            "data-approval-status",
            "approved",
          );
          await expect(commenterBar).toHaveAttribute(
            "data-approval-status",
            "approved",
          );
          await expect(viewerBar).toHaveAttribute(
            "data-approval-status",
            "approved",
          );

          // 3. Host audio edit (muting a track) succeeds unblocked and flips all 3 tabs live.
          await postDocumentCommand(
            hostPage,
            "e2e-approval-host",
            "SetTrackMute",
            { track_id: "guest", muted: true },
            projectPath,
          );
          await expect(hostBar).toHaveAttribute(
            "data-approval-status",
            "changed_since_approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
          await expect(commenterBar).toHaveAttribute(
            "data-approval-status",
            "changed_since_approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
          await expect(viewerBar).toHaveAttribute(
            "data-approval-status",
            "changed_since_approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
          await expect(
            commenterBar.getByRole("button", { name: "Re-approve episode" }),
          ).toBeVisible();

          // 4. Host Undo restores the approved audio state -> all 3 tabs flip back to "approved".
          await postHistoryMove(
            hostPage,
            "e2e-approval-host",
            "UndoHistory",
            projectPath,
          );
          await expect(hostBar).toHaveAttribute(
            "data-approval-status",
            "approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
          await expect(commenterBar).toHaveAttribute(
            "data-approval-status",
            "approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
          await expect(viewerBar).toHaveAttribute(
            "data-approval-status",
            "approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );

          // 5. Second audio edit -> Commenter 1-tap "Re-approve episode" restores "approved".
          await postDocumentCommand(
            hostPage,
            "e2e-approval-host",
            "SetTrackMute",
            { track_id: "reference", muted: true },
            projectPath,
          );
          await expect(commenterBar).toHaveAttribute(
            "data-approval-status",
            "changed_since_approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
          await commenterBar
            .getByRole("button", { name: "Re-approve episode" })
            .click();

          await expect(commenterBar).toHaveAttribute(
            "data-approval-status",
            "approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
          await expect(hostBar).toHaveAttribute(
            "data-approval-status",
            "approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
          await expect(viewerBar).toHaveAttribute(
            "data-approval-status",
            "approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );

          // 6. Host clicks "Clear" -> resets live cleanly across all 3 tabs.
          await hostBar.getByRole("button", { name: "Clear" }).click();
          await expect(approvalBar(hostPage)).toHaveCount(0, {
            timeout: LIVE_SYNC_TIMEOUT_MS,
          });
          await expect(approvalBar(viewerPage)).toHaveCount(0, {
            timeout: LIVE_SYNC_TIMEOUT_MS,
          });
          await expect(commenterBar).toHaveAttribute(
            "data-approval-status",
            "none",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
          await expect(
            commenterBar.getByRole("button", { name: "Approve episode" }),
          ).toBeVisible();
        },
      );
    });
  });

  test("allows pinned review links to approve their published version independently of live edits", async ({
    browser,
  }) => {
    test.setTimeout(90_000);
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [DESKTOP, DESKTOP],
        async ([host, pinnedGuest]) => {
          const hostPage = host!;
          const pinnedPage = pinnedGuest!;

          await openHostShare(hostPage, projectPath);
          await goToStage(hostPage, "review");
          const pinnedToken = await createReviewShare(
            hostPage,
            projectPath,
            "commenter",
            { frozen: true },
          );

          await openGuestShare(pinnedPage, pinnedToken);
          const pinnedBar = approvalBar(pinnedPage);
          await expect(
            pinnedBar.getByRole("button", { name: "Approve episode" }),
          ).toBeVisible({ timeout: LIVE_SYNC_TIMEOUT_MS });
          await pinnedBar
            .getByRole("button", { name: "Approve episode" })
            .click();
          await expect(pinnedBar).toHaveAttribute(
            "data-approval-status",
            "approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
          await expectPageAxeClean(pinnedPage);

          const hostBar = approvalBar(hostPage);
          await expect(hostBar).toHaveAttribute(
            "data-approval-status",
            "approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );

          // Live audio edit on the host draft does NOT invalidate the pinned version's approval.
          await postDocumentCommand(
            hostPage,
            "e2e-approval-host",
            "SetTrackMute",
            { track_id: "reference", muted: true },
            projectPath,
          );
          await expect(pinnedBar).toHaveAttribute(
            "data-approval-status",
            "approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
          await expect(hostBar).toHaveAttribute(
            "data-approval-status",
            "approved",
            { timeout: LIVE_SYNC_TIMEOUT_MS },
          );
        },
      );
    });
  });
});
