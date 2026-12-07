import { expect, test } from "@playwright/test";
import { e2eProjectPath } from "../e2e/env";
import { openPanel, openProject, setAudition } from "../e2e/stageNav";

test("Space on a focused word and clip plays and does not select", async ({
  page,
}) => {
  await openProject(page, e2eProjectPath);
  await setAudition(page, "raw");
  await openPanel(page, "transcript");
  const play = page.locator(".sys-play-btn").first();
  const word = page
    .locator('.sys-script-body .sys-script-word[data-word-key^="reference:"]')
    .nth(12);
  const clip = page.locator(".clip-hit").first();
  for (const target of [word, clip]) {
    await target.focus();
    const selected = await target.getAttribute("aria-pressed");
    await page.keyboard.press("Space");
    await expect(play).toHaveAttribute("aria-label", "Pause");
    await page.keyboard.press("Space");
    await expect(play).toHaveAttribute("aria-label", "Play");
    await expect(target).toBeFocused();
    expect(await target.getAttribute("aria-pressed")).toBe(selected);
  }
  await expect(page.locator(".clip-block.selected")).toHaveCount(0);
  await expect(page.locator(".sys-script-word[data-selected]")).toHaveCount(0);
});
