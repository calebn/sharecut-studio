/**
 * A pinned and a paused link serve a stored copy, whose words hold their final
 * times. Both show the words of that copy after the host cuts the episode (#6503).
 */
import { expect, type Page, test } from "@playwright/test";
import { hostEdit, WORD } from "./guestTranscript";
import { withShareableProject } from "./shareableProject";
import { createReviewShare, openGuestShare } from "./shareNavigation";

async function guestWords(host: Page, token: string): Promise<string[]> {
  const context = await host.context().browser()!.newContext();
  try {
    const page = await context.newPage();
    await openGuestShare(page, token);
    await expect(page.locator(WORD).first()).toBeVisible({ timeout: 20_000 });
    return await page.locator(WORD).allTextContents();
  } finally {
    await context.close();
  }
}

for (const held of ["pinned", "paused"] as const) {
  test(`a ${held} link keeps its words through a host cut`, async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      const token = await createReviewShare(page, projectPath, "commenter", {
        frozen: held === "pinned",
      });
      if (held === "paused") {
        const paused = await page.request.post(`/api/shares/${token}/pause`, {
          data: { path: projectPath, paused: true },
        });
        expect(paused.ok(), await paused.text()).toBe(true);
      }
      const before = await guestWords(page, token);
      expect(before.length).toBeGreaterThan(0);

      await hostEdit(page, projectPath, "cut", 0);

      expect(await guestWords(page, token)).toEqual(before);
    });
  });
}
