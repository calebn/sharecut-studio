import { expect, test } from "@playwright/test";
import { withShareableProject } from "./shareableProject";
import { openHostShare } from "./shareNavigation";
import { openViewPopover, phone } from "./stageNav";
import { withTwoBrowserPages } from "./twoBrowserPages";

test("a touch-capable Edit timeline keeps a remote presence control at 44px after mouse input", async ({
  browser,
}) => {
  await withShareableProject(async (projectPath) => {
    await withTwoBrowserPages(
      browser,
      { viewport: { width: 1440, height: 900 } },
      { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true },
      async (leader, follower) => {
        await openHostShare(leader, projectPath);
        await openHostShare(follower, projectPath);
        await phone.showTimeline(follower);
        await expect(follower.locator(".timeline-area")).toBeVisible();
        expect(
          await follower.evaluate(
            () => matchMedia("(pointer: coarse)").matches,
          ),
        ).toBe(true);
        const ruler = leader.getByRole("slider", { name: "Timeline position" });
        await ruler.focus();
        await ruler.press("Home");
        await ruler.press("End");
        const leaderTime = (
          await leader
            .locator(".stage-frame-player .sys-player-now")
            .first()
            .textContent()
        )?.trim();
        expect(leaderTime).toBeTruthy();
        const followerTime = follower
          .locator(".stage-frame-player .sys-player-now")
          .first();
        await expect(followerTime).not.toHaveText(leaderTime!);
        const flag = follower.locator("button.sys-presence-hit").first();
        await expect(flag).toBeVisible({ timeout: 15_000 });
        await follower.mouse.move(380, 20);
        await expect(follower.locator(".timeline-area")).toHaveAttribute(
          "data-pointer-kind",
          "fine",
        );
        const box = await flag.boundingBox();
        expect(box?.width).toBeGreaterThanOrEqual(44);
        expect(box?.height).toBeGreaterThanOrEqual(44);
        await openViewPopover(follower);
        const viewBox = await flag.boundingBox();
        expect(viewBox?.width).toBeGreaterThanOrEqual(44);
        expect(viewBox?.height).toBeGreaterThanOrEqual(44);
        await follower.keyboard.press("Escape");
        await flag.tap();
        await expect(followerTime).toHaveText(leaderTime!);
      },
    );
  });
});
