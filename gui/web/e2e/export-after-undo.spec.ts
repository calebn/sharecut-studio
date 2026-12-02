import { expect, test } from "@playwright/test";
import { AUTO_MIX_PREF_KEY } from "../src/hooks/autoMixPref";
import { withShareableProject } from "./shareableProject";
import { deliverPage, startExport } from "./stageNav";

test("Export started right after Undo waits for the mix rebuild and finishes", async ({
  page,
}) => {
  await page.addInitScript((key) => {
    window.localStorage.setItem(key, "on");
  }, AUTO_MIX_PREF_KEY);
  await page.addInitScript(() => {
    const spoken: string[] = [];
    (window as unknown as { __liveLog: string[] }).__liveLog = spoken;
    let bound: Element | null = null;
    let observer: MutationObserver | null = null;
    const bind = () => {
      const region = document.querySelector(
        '.stage-frame > [role="status"][aria-live="polite"][aria-atomic="true"]',
      );
      if (!region || region === bound) return;
      observer?.disconnect();
      bound = region;
      observer = new MutationObserver(() => {
        const text = region.textContent?.trim();
        if (text) spoken.push(text);
      });
      observer.observe(region, {
        childList: true,
        characterData: true,
        subtree: true,
      });
    };
    new MutationObserver(bind).observe(document, {
      childList: true,
      subtree: true,
    });
    bind();
  });
  await withShareableProject(async (projectPath) => {
    const pathParam = encodeURIComponent(projectPath);
    await page.goto(`/?project=${pathParam}`);
    const block = page.locator(".lane-row").first().locator(".clip-block");
    await expect(block).toHaveCount(1);
    const clipId = await block.getAttribute("data-clip-id");
    const fadeIn = async () => {
      const res = await page.request.get(
        `/api/project?path=${pathParam}&phase=full`,
      );
      const project = (await res.json()) as {
        clips: {
          tracks: Record<string, Array<{ id: string; fade_in_ms: number }>>;
        };
      };
      return Object.values(project.clips.tracks)
        .flat()
        .find((clip) => clip.id === clipId)?.fade_in_ms;
    };
    await block.locator(".fade-corner.in").focus();
    await page.keyboard.press("ArrowRight");
    await expect.poll(fadeIn).toBe(1);

    let rebuildStarted!: () => void;
    const rebuildLive = new Promise<void>((resolve) => {
      rebuildStarted = resolve;
    });
    await page.route("**/api/pipeline/render-preview", async (route) => {
      const response = await route.fetch();
      await route.fulfill({ response });
      rebuildStarted();
    });
    const exportStatuses: number[] = [];
    await page.route("**/api/export/deliverables", async (route) => {
      await rebuildLive;
      const response = await route.fetch();
      exportStatuses.push(response.status());
      await route.fulfill({ response });
    });

    await page.locator("body").click({ position: { x: 1, y: 1 } });
    await page.keyboard.press("ControlOrMeta+z");
    await expect.poll(fadeIn).toBe(0);
    await startExport(page);
    const deliver = deliverPage(page);

    await expect(deliver).toContainText(/Exported \d+ files? to export\//);
    await expect(deliver).not.toContainText(/Export failed|pipeline-slot/);
    expect(exportStatuses).toEqual([200]);

    const heard = () =>
      page.evaluate(
        () => (window as unknown as { __liveLog: string[] }).__liveLog,
      );
    await expect
      .poll(async () => (await heard()).some((line) => /Exported/.test(line)))
      .toBe(true);
    await expect(page.locator(".sys-player-mix")).toHaveCount(0);
    const mixLines = async () =>
      (await heard()).filter((line) =>
        /^(Updating the mix|Mix ready)$/.test(line),
      );
    await expect
      .poll(async () => {
        const mix = await mixLines();
        return (
          mix.length === 0 ||
          (mix.length === 2 &&
            mix[0] === "Updating the mix" &&
            mix[1] === "Mix ready")
        );
      })
      .toBe(true);
    const log = await heard();
    expect(
      log.filter((line) =>
        /Render preview|Rendering preview|Assembled|Mixed music|Reconcil|status updates/.test(
          line,
        ),
      ),
    ).toEqual([]);
  });
});
