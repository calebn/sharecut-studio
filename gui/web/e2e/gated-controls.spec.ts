import { expect, test } from "@playwright/test";
import { PRE_ROLL_SKIP_GUARD_MS } from "../src/record/preRollClock";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import { painted } from "./painted";
import {
  createRecordRoom,
  markSharecutE2e,
  openHostRecordRoom,
} from "./recordRoom";
import { withShareableProject } from "./shareableProject";
import { openHostShare } from "./shareNavigation";
import { deliverPage, goToStage } from "./stageNav";

// The gate checks that need Chromium: its fake microphone and forced colors.
// The rest run on every engine in e2e-compat/gated-controls.spec.ts.
test.use({
  viewport: { width: 1280, height: 800 },
  launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] },
});

test.describe("gates that need Chromium", () => {
  test("Space in the countdown does not start the take early", async ({
    page,
  }) => {
    await page.clock.install();
    await withShareableProject(async (projectPath) => {
      await markSharecutE2e(page);
      await openHostShare(page, projectPath);
      await createRecordRoom(page, projectPath);
      const room = await openHostRecordRoom(page);
      const record = room.getByRole("button", { name: "Record", exact: true });
      await expect(record).toBeEnabled();
      const commands: string[] = [];
      page.on("request", (request) => {
        if (request.url().includes("/api/record/command"))
          commands.push(request.postDataJSON()?.command_type);
      });
      await record.click();
      // The numeral shows once the pre-roll is accepted; before it, a press
      // starts nothing.
      await expect(
        room.getByRole("button", { name: /^Start now, [123]$/ }),
      ).toBeEnabled();
      await painted(page);
      // Past the guard that ignores an early Start now, short of the take.
      await page.clock.runFor(PRE_ROLL_SKIP_GUARD_MS * 2);
      await page.keyboard.press("Space");
      await painted(page);
      expect(commands).toContain("PreRoll");
      expect(commands).not.toContain("Start");
    });
  });

  test("a gate looks off in forced colors", async ({ page }) => {
    await page.emulateMedia({ forcedColors: "active" });
    await withShareableProject(async (projectPath) => {
      await openHostShare(page, projectPath);
      await goToStage(page, "deliver");
      const wav = deliverPage(page).getByRole("button", {
        name: "WAV",
        exact: true,
      });
      await expect(wav).toHaveAttribute("aria-disabled", "true");
      const grayText = await page.evaluate(() => {
        const probe = document.body.appendChild(document.createElement("i"));
        probe.style.color = "GrayText";
        const color = getComputedStyle(probe).color;
        probe.remove();
        return color;
      });
      const colors = () =>
        wav.evaluate((el) => {
          const style = getComputedStyle(el);
          return [style.color, style.borderTopColor];
        });
      const off = [grayText, grayText];
      await expect.poll(colors).toEqual(off);
      await wav.hover();
      await expect.poll(colors).toEqual(off);
      await page.mouse.move(0, 0);
      for (let presses = 0; presses < 250; presses++) {
        if (await wav.evaluate((el) => el === document.activeElement)) break;
        await page.keyboard.press("Tab");
      }
      await expect(wav).toBeFocused();
      await expect.poll(colors).toEqual(off);

      // The composer submit has a look of its own at rest.
      await page
        .getByRole("group", { name: "Player" })
        .getByRole("button", { name: "Comment", exact: true })
        .click();
      const post = page.getByRole("button", { name: "Post", exact: true });
      await expect(post).toHaveAttribute("aria-disabled", "true");
      const inks = (el: Element) => {
        const style = getComputedStyle(el);
        return [style.color, style.borderTopColor];
      };
      await expect.poll(() => post.evaluate(inks)).toEqual(off);

      // A labelled dock needs a touch guest mid-take, so the built stylesheet
      // gets its markup: a held Leave room dims the disc and keeps the word.
      await page.evaluate(() => {
        document.body.insertAdjacentHTML(
          "beforeend",
          '<div class="sys-dock" data-labelled><button class="sys-dock-btn" data-testid="held-leave" aria-disabled="true"><span class="sys-dock-label">Leave</span></button></div>',
        );
      });
      const leave = page.getByTestId("held-leave");
      await expect.poll(() => leave.evaluate(inks)).toEqual(off);
      const word = await leave
        .locator(".sys-dock-label")
        .evaluate((el) =>
          getComputedStyle(el).getPropertyValue("-webkit-text-fill-color"),
        );
      expect(word).not.toBe(grayText);
    });
  });
});
