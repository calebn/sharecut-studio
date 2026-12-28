import { expect, test } from "@playwright/test";
import { postDocumentCommand } from "./documentCommand";
import { withShareableProject } from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openHostShare,
} from "./shareNavigation";
import { openScript, selectWord } from "./transcriptEdit";
import { withBrowserPages } from "./twoBrowserPages";

test("an Editor never sees a host-struck word, and its words menu offers Mute without host Restore", async ({
  browser,
}) => {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [{}, { viewport: { width: 1280, height: 800 } }],
      async ([host, editor]) => {
        await openHostShare(host, projectPath);
        await postDocumentCommand(
          host,
          "words-role-proof",
          "SetTranscriptWordsIgnored",
          {
            track_id: "reference",
            start_word_index: 3,
            end_word_index: 3,
            ignored: true,
          },
          projectPath,
        );
        const token = await createReviewShare(host, projectPath, "editor");
        await openGuestShare(editor, token);
        const script = await openScript(editor);
        await expect(
          script.locator('[data-word-key="reference::3"]'),
        ).toHaveCount(0);
        await expect(
          script.locator('[data-word-key="reference::2"]'),
        ).toHaveCount(1);
        const word = script.locator('[data-word-key="reference::4"]');
        await expect(word).toHaveCount(1);
        await selectWord(editor, word);
        await expect(word).toHaveAttribute("data-selected");
        await editor
          .getByRole("toolbar", { name: "Selection actions" })
          .getByRole("button", { name: /^More/ })
          .click();
        await expect(
          editor.getByRole("menuitem", { name: "Mute", exact: true }),
        ).toBeVisible();
        await expect(
          editor.getByRole("menuitem", {
            name: "Restore ignored words",
            exact: true,
          }),
        ).toHaveCount(0);
        await expect(
          editor.getByRole("menuitem", { name: "Suggest mute", exact: true }),
        ).toHaveCount(0);
        await editor.screenshot({
          path: "playwright-report/words-actionbar/editor-more.png",
        });
      },
    );
  });
});
