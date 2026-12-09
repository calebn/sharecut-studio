import { expect, type Route, test } from "@playwright/test";
import { hostOfflineQueueCount } from "./offlineQueue";
import { withShareableProject } from "./shareableProject";
import { inspectSelection, openProject } from "./stageNav";

type FadeCommand = { command_id: string; type: string };

for (const surface of ["Inspector", "timeline"]) {
  test(`${surface} fade is kept until the host receives it`, async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      const commands: FadeCommand[] = [];
      let offline = true;
      await page.route("**/api/document/command?*", async (route: Route) => {
        if (route.request().method() !== "POST") return route.continue();
        const command = route.request().postDataJSON() as FadeCommand;
        if (command.type !== "SetClipFade") return route.continue();
        commands.push(command);
        return offline ? route.abort("failed") : route.continue();
      });
      await openProject(page, projectPath);
      const block = page.locator(".lane-row").first().locator(".clip-block");
      await expect(block).toHaveCount(1);
      const clipId = await block.getAttribute("data-clip-id");
      await block.click();
      await inspectSelection(page);

      const fadeIn = page.getByRole("spinbutton", { name: "Fade in" });
      const handle = block.getByRole("button", { name: /^Fade in, \d+ ms$/ });
      await expect(fadeIn).toHaveAttribute("aria-valuenow", "0");
      const serverFadeIn = async () => {
        const response = await page.request.get(
          `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
        );
        const saved = (await response.json()) as {
          clips: {
            tracks: Record<string, Array<{ id: string; fade_in_ms: number }>>;
          };
        };
        return Object.values(saved.clips.tracks)
          .flat()
          .find((row) => row.id === clipId)?.fade_in_ms;
      };

      const status = await page.evaluateHandle(() => {
        const fadeMessages = new Set<string>();
        const observer = new MutationObserver(() => {
          for (const node of document.querySelectorAll('[role="status"]')) {
            const message = node.textContent?.trim();
            if (message?.startsWith("Fade ")) fadeMessages.add(message);
          }
        });
        observer.observe(document.body, {
          childList: true,
          subtree: true,
          characterData: true,
        });
        return { fadeMessages, observer };
      });

      if (surface === "Inspector") {
        await fadeIn.press("Shift+ArrowUp");
      } else {
        await handle.press("Shift+ArrowRight");
      }

      await expect.poll(() => commands.length).toBe(1);
      await expect.poll(() => hostOfflineQueueCount(page, projectPath)).toBe(1);
      const fadeMessages = () =>
        status.evaluate(({ fadeMessages }) => [...fadeMessages]);
      await expect
        .poll(async () => (await fadeMessages()).length)
        .toBeGreaterThan(0);
      expect(await fadeMessages()).toEqual([
        "Fade kept. It sends when you can reach the host.",
      ]);
      await status.evaluate(({ observer }) => observer.disconnect());
      await status.dispose();

      await expect(fadeIn).toHaveAttribute("aria-valuenow", "10");
      await expect(handle).toHaveAttribute("aria-label", "Fade in, 10 ms");
      await expect(handle).not.toHaveClass(/zero/);
      expect(await serverFadeIn()).toBe(0);

      offline = false;
      await page.evaluate(() => window.dispatchEvent(new Event("online")));
      await expect.poll(() => commands.length).toBe(2);
      expect(commands[1]?.command_id).toBe(commands[0]?.command_id);
      await expect.poll(() => hostOfflineQueueCount(page, projectPath)).toBe(0);
      await expect(fadeIn).toHaveAttribute("aria-valuenow", "10");
      await expect.poll(serverFadeIn).toBe(10);
    });
  });
}
