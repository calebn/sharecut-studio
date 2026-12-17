import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import {
  postDocumentCommand,
  waitForDocumentCommand,
  waiveRefineGate,
} from "./documentCommand";
import { withShareableProject } from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openHostShare,
} from "./shareNavigation";
import { openPanel } from "./stageNav";
import { withBrowserPages } from "./twoBrowserPages";

const DESKTOP = { width: 1280, height: 800 } as const;
const COMMENT_SNIPPET = "Check 0:08 pacing";
const REPLY_BODY = "Also compare 0:14";

function openCommentRow(page: Page, snippet: string): Locator {
  return page
    .locator('.sys-queue-row[data-kind="comment"]:not(.sys-queue-row--decided)')
    .filter({ hasText: snippet });
}

async function selectCommentRow(row: Locator, page: Page): Promise<Locator> {
  await expect(row).toBeVisible();
  await row.getByRole("button").click();
  const card = page.locator("article.sys-decision .sys-comment");
  await expect(card).toBeVisible();
  return card;
}

async function ensureDecidedExpanded(page: Page): Promise<void> {
  const toggle = page
    .getByRole("region", { name: "Decided" })
    .getByRole("button", { name: /Decided/ });
  await expect(toggle).toBeVisible();
  if ((await toggle.getAttribute("aria-expanded")) !== "true") {
    await toggle.click();
  }
}

test("source-anchored live review comments, time mentions, audio-removed resolve, and undo sync live between host and guest", async ({
  browser,
}) => {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [{ viewport: DESKTOP }, { viewport: DESKTOP }],
      async ([host, guest]) => {
        await openHostShare(host, projectPath);
        await waiveRefineGate(host, "live review comments e2e", projectPath);
        await openPanel(host, "comments");

        const token = await createReviewShare(host, projectPath, "commenter");
        await openGuestShare(guest, token);

        // 1. Guest seeks to exact 0:12 via Go to time, posts comment with 0:08,
        // and adds a reply with 0:14. Both host and guest update without refresh.
        await guest.getByRole("button", { name: /Go to time$/ }).click();
        const goToTime = guest.getByRole("textbox", {
          name: "Go to time",
          exact: true,
        });
        await goToTime.fill("0:12");
        await goToTime.press("Enter");
        await expect(guest.locator(".sys-player-now")).toHaveText("00:12.000");

        const compose = guest.locator(".rv-compose");
        await expect(compose.locator(".sys-composer-chip")).toContainText(
          "0:12",
        );
        await compose
          .getByRole("textbox", { name: "Comment", exact: true })
          .fill(COMMENT_SNIPPET);
        await compose
          .getByRole("button", { name: "Post", exact: true })
          .click();

        const guestRow = openCommentRow(guest, COMMENT_SNIPPET);
        const guestCard = await selectCommentRow(guestRow, guest);
        await expect(
          guestCard.locator(".sys-comment-by .sys-comment-time"),
        ).toContainText("0:12");
        await expect(
          guestCard.getByRole("button", { name: "Jump to 0:08" }),
        ).toBeVisible();

        await guestCard
          .getByRole("textbox", { name: /^Reply/ })
          .fill(REPLY_BODY);
        await guestCard.getByRole("button", { name: /^Reply/ }).click();
        await expect(
          guestCard.getByRole("button", { name: "Jump to 0:14" }),
        ).toBeVisible();

        const hostRow = openCommentRow(host, COMMENT_SNIPPET);
        const hostCard = await selectCommentRow(hostRow, host);
        await expect(
          hostCard.locator(".sys-comment-by .sys-comment-time"),
        ).toContainText("0:12");
        await expect(
          hostCard.getByRole("button", { name: "Jump to 0:08" }),
        ).toBeVisible();
        await expect(
          hostCard.getByRole("button", { name: "Jump to 0:14" }),
        ).toBeVisible();

        // 2. Host ripple-cuts [0, 2) before the comment and both time mentions.
        // Without refreshing, both comment time (0:12 -> 0:10) and live chips
        // (0:08 -> 0:06, reply 0:14 -> 0:12) shift on host and guest.
        await postDocumentCommand(
          host,
          "e2e-live-review-shift",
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

        for (const [card, row] of [
          [hostCard, hostRow],
          [guestCard, guestRow],
        ] as const) {
          await expect(row).toContainText("0:10");
          await expect(
            card.locator(".sys-comment-by .sys-comment-time"),
          ).toContainText("0:10");
          await expect(
            card.getByRole("button", { name: "Jump to 0:06" }),
          ).toBeVisible();
          await expect(
            card.getByRole("button", { name: "Jump to 0:12" }),
          ).toBeVisible();
          await expect(card).not.toHaveAttribute("data-audio-removed", "true");
        }

        await expectPageAxeClean(host);
        await expectPageAxeClean(guest);

        // 3. Host cuts [9, 11) across the commented audio (at 0:10) without refreshing.
        // Comment pins at 0:09 with "Audio removed" badge on both host and guest,
        // while the 0:06 chip stays live and 0:12 shifts to 0:10.
        await postDocumentCommand(
          host,
          "e2e-live-review-remove-audio",
          "CutRange",
          {
            start: 9,
            end: 11,
            mode: "ripple",
            use_inaudible_opt: false,
            override_audio_checks: true,
          },
          projectPath,
        );

        for (const [card, row] of [
          [hostCard, hostRow],
          [guestCard, guestRow],
        ] as const) {
          await expect(row).toContainText("0:09");
          await expect(row).toContainText("Audio removed");
          await expect(card).toHaveAttribute("data-audio-removed", "true");
          await expect(
            card.locator(".sys-comment-by .sys-comment-time"),
          ).toContainText("0:09");
          await expect(
            card.locator(".sys-comment-by .sys-comment-audio-removed"),
          ).toHaveText("Audio removed");
          await expect(
            card.getByRole("button", { name: "Jump to 0:06" }),
          ).toBeVisible();
          await expect(
            card.getByRole("button", { name: "Jump to 0:10" }),
          ).toBeVisible();
        }

        // 4. Host resolves the "Audio removed" comment via the UI Resolve button.
        // Both host and guest reflect the resolved state under Decided.
        await host
          .locator("article.sys-decision")
          .getByRole("button", { name: "Resolve", exact: true })
          .click();
        const toast = host.locator(".ui-toast-region--app .ui-toast");
        await expect(toast).toContainText("Resolved comment at 0:09");
        await expect(openCommentRow(host, COMMENT_SNIPPET)).toHaveCount(0);
        await expect(openCommentRow(guest, COMMENT_SNIPPET)).toHaveCount(0);

        await ensureDecidedExpanded(guest);
        const guestDecidedButton = guest
          .getByRole("region", { name: "Decided" })
          .getByRole("button", {
            name: new RegExp(`Resolved 0:09.*${COMMENT_SNIPPET}`),
          });
        await expect(guestDecidedButton).toBeVisible();
        await guestDecidedButton.click();
        const guestDecidedCard = guest.locator(
          "article.sys-decision .sys-comment",
        );
        await expect(guestDecidedCard).toBeVisible();
        await expect(guestDecidedCard).toHaveAttribute("data-resolved", "true");
        await expect(guestDecidedCard).toHaveAttribute(
          "data-audio-removed",
          "true",
        );
        await expect(
          guestDecidedCard.locator(".sys-comment-resolved"),
        ).toContainText("Resolved");

        // 5. Host reopens via the Resolve toast Undo, then steps back with header Undo
        // across the reopen, resolve, and [9, 11) cut so the live comment + chips return.
        await toast.getByRole("button", { name: "Undo", exact: true }).click();
        await expect(toast).toContainText("Comment reopened");
        await expect(hostCard).toHaveAttribute("data-audio-removed", "true");
        await expect(openCommentRow(guest, COMMENT_SNIPPET)).toHaveCount(1);

        const headerUndo = host
          .locator(".sys-header-history")
          .getByRole("button", { name: /^Undo/ });
        for (let step = 0; step < 3; step += 1) {
          await expect(headerUndo).toBeEnabled();
          const undoDone = waitForDocumentCommand(
            host,
            projectPath,
            "UndoHistory",
            () => true,
          );
          await headerUndo.click();
          await undoDone;
        }

        const restoredHostRow = openCommentRow(host, COMMENT_SNIPPET);
        const restoredGuestRow = openCommentRow(guest, COMMENT_SNIPPET);
        const restoredHostCard = await selectCommentRow(restoredHostRow, host);
        const restoredGuestCard = await selectCommentRow(
          restoredGuestRow,
          guest,
        );

        for (const [card, row] of [
          [restoredHostCard, restoredHostRow],
          [restoredGuestCard, restoredGuestRow],
        ] as const) {
          await expect(row).toContainText("0:10");
          await expect(row).not.toContainText("Audio removed");
          await expect(card).not.toHaveAttribute("data-audio-removed", "true");
          await expect(card).not.toHaveAttribute("data-resolved", "true");
          await expect(
            card.locator(".sys-comment-by .sys-comment-time"),
          ).toContainText("0:10");
          await expect(
            card.locator(".sys-comment-by .sys-comment-audio-removed"),
          ).toHaveCount(0);
          await expect(
            card.getByRole("button", { name: "Jump to 0:06" }),
          ).toBeVisible();
          await expect(
            card.getByRole("button", { name: "Jump to 0:12" }),
          ).toBeVisible();
        }
      },
    );
  });
});
