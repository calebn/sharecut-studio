import { expect, test } from "@playwright/test";
import { AUTO_MIX_PREF_KEY } from "../src/hooks/autoMixPref";
import { liveLog, recordLiveLog } from "./liveLog";
import { withShareableProject } from "./shareableProject";
import { deliverPage, runPaletteCommand, startExport } from "./stageNav";

test("Export started right after Undo waits for the mix rebuild and finishes", async ({
  page,
}) => {
  await page.addInitScript((key) => {
    window.localStorage.setItem(key, "off");
  }, AUTO_MIX_PREF_KEY);
  await recordLiveLog(page);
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
    const mixCurrent = async () => {
      const response = await page.request.get(
        `/api/project?path=${pathParam}&phase=full`,
      );
      const { render_status: status } = (await response.json()) as {
        render_status: {
          needs_rerender?: boolean;
          premix: {
            exists?: boolean;
            stale_vs_stems?: boolean;
            stale_vs_mix?: boolean;
          };
          tracks?: Record<
            string,
            { stem_is_fresh?: boolean | null; stem_exists?: boolean }
          >;
        };
      };
      return (
        !status.needs_rerender &&
        status.premix.exists === true &&
        !status.premix.stale_vs_stems &&
        !status.premix.stale_vs_mix &&
        Object.values(status.tracks ?? {}).every(
          (track) =>
            track.stem_is_fresh !== false && track.stem_exists !== false,
        )
      );
    };
    const waitForIdlePipeline = () =>
      expect
        .poll(
          async () => {
            const response = await page.request.get("/api/pipeline/status");
            if (!response.ok()) return false;
            const status = (await response.json()) as {
              running: boolean;
              running_count: number;
            };
            return !status.running && status.running_count === 0;
          },
          { timeout: 60_000 },
        )
        .toBe(true);
    await block.locator(".fade-corner.in").focus();
    await page.keyboard.press("ArrowRight");
    await expect.poll(fadeIn).toBe(1);

    // Establish a fresh mix of the edit before Undo, so Undo makes it stale.
    await waitForIdlePipeline();
    const preview = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/pipeline/render-preview" &&
        response.request().method() === "POST",
    );
    await runPaletteCommand(page, "Refresh mix");
    expect((await preview).ok()).toBe(true);
    await expect.poll(mixCurrent, { timeout: 60_000 }).toBe(true);
    await waitForIdlePipeline();

    let rebuildStarted!: () => void;
    const rebuildLive = new Promise<void>((resolve) => {
      rebuildStarted = resolve;
    });
    const rebuildStatuses: number[] = [];
    await page.route("**/api/pipeline/render-preview", async (route) => {
      try {
        const response = await route.fetch();
        rebuildStatuses.push(response.status());
        await route.fulfill({ response });
      } finally {
        rebuildStarted();
      }
    });
    const exportStatuses: number[] = [];
    await page.route("**/api/export/deliverables", async (route) => {
      await rebuildLive;
      const response = await route.fetch();
      exportStatuses.push(response.status());
      await route.fulfill({ response });
    });

    await page.evaluate(
      (key) => localStorage.setItem(key, "on"),
      AUTO_MIX_PREF_KEY,
    );
    await page.locator("body").click({ position: { x: 1, y: 1 } });
    await page.keyboard.press("ControlOrMeta+z");
    await expect.poll(fadeIn).toBe(0);
    await startExport(page);
    const deliver = deliverPage(page);

    await expect(deliver).toContainText(/Exported \d+ files? to export\//);
    await expect(deliver).not.toContainText(/Export failed|pipeline-slot/);
    expect(exportStatuses).toEqual([200]);
    expect(rebuildStatuses).toEqual([200]);

    const heard = () => liveLog(page);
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
