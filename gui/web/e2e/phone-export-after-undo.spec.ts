import { expect, type Page, test } from "@playwright/test";
import { AUTO_MIX_PREF_KEY } from "../src/hooks/autoMixPref";
import { expectFitsViewport } from "./overlayReachability";
import { openPhoneTimeline } from "./phoneTimeline";
import { withShareableProject } from "./shareableProject";
import {
  deliverPage,
  goToStage,
  openProject,
  runPaletteCommand,
} from "./stageNav";

const PHONE_VIEWPORTS = [
  { width: 390, height: 844 },
  { width: 844, height: 390 },
] as const;

const CANCEL_REASON = /still starting/i;

async function cutThenUndo(
  page: Page,
  pathParam: string,
  beforeUndo: () => Promise<void>,
): Promise<void> {
  const clipCount = async () => {
    const res = await page.request.get(
      `/api/project?path=${pathParam}&phase=full`,
    );
    const body = (await res.json()) as {
      clips: { tracks: Record<string, unknown[]> };
    };
    return Object.values(body.clips.tracks).reduce(
      (sum, clips) => sum + clips.length,
      0,
    );
  };
  const mixCurrent = async () => {
    const res = await page.request.get(
      `/api/project?path=${pathParam}&phase=full`,
    );
    const body = (await res.json()) as {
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
    const status = body.render_status;
    return (
      !status.needs_rerender &&
      status.premix.exists === true &&
      !status.premix.stale_vs_stems &&
      !status.premix.stale_vs_mix &&
      Object.values(status.tracks ?? {}).every(
        (track) => track.stem_is_fresh !== false && track.stem_exists !== false,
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
  const before = await clipCount();
  await page.getByRole("slider", { name: "Timeline position" }).focus();
  await page.keyboard.press("ArrowRight");
  await page
    .getByRole("button", { name: "Select reference clip at 00:00.000, 1m 0s" })
    .click();
  // A phone has no Alt key: the palette runs the same split at the playhead.
  await runPaletteCommand(page, "Blade cut");
  await expect.poll(clipCount).toBeGreaterThan(before);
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
  await beforeUndo();
  await page
    .locator(".sys-header-history")
    .getByRole("button", { name: /^Undo/ })
    .click();
  await expect.poll(clipCount).toBe(before);
}

for (const viewport of PHONE_VIEWPORTS) {
  test(`phone ${viewport.width}x${viewport.height}: Export right after Undo waits for the mix rebuild and finishes`, async ({
    page,
  }) => {
    await page.setViewportSize(PHONE_VIEWPORTS[0]);
    await page.addInitScript((key) => {
      window.localStorage.setItem(key, "off");
    }, AUTO_MIX_PREF_KEY);
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await expect(page.locator(".stage-frame--phone")).toBeVisible();
      await openPhoneTimeline(page);
      let rebuildStarted!: () => void;
      const rebuildLive = new Promise<void>((resolve) => {
        rebuildStarted = resolve;
      });
      let releaseExport!: () => void;
      const exportGate = new Promise<void>((resolve) => {
        releaseExport = resolve;
      });
      let armed = false;
      const autoRebuildStatuses: number[] = [];
      await page.route("**/api/pipeline/render-preview", async (route) => {
        if (!armed) {
          await route.fallback();
          return;
        }
        try {
          const response = await route.fetch();
          autoRebuildStatuses.push(response.status());
          await route.fulfill({ response });
        } finally {
          rebuildStarted();
        }
      });
      await cutThenUndo(page, encodeURIComponent(projectPath), async () => {
        await page.evaluate(
          (key) => localStorage.setItem(key, "on"),
          AUTO_MIX_PREF_KEY,
        );
        armed = true;
      });
      const exportStatuses: number[] = [];
      await page.route("**/api/export/deliverables", async (route) => {
        await rebuildLive;
        await exportGate;
        const response = await route.fetch();
        exportStatuses.push(response.status());
        await route.fulfill({ response });
      });

      await page.setViewportSize(viewport);
      try {
        await goToStage(page, "deliver");
        const exportButton = page.getByRole("button", {
          name: "Export",
          exact: true,
        });
        if (viewport.width > viewport.height) {
          // Start from the short scroller position where progress was clipped above Export.
          await exportButton.evaluate((el) =>
            el.scrollIntoView({ block: "start" }),
          );
        }
        await exportButton.click();
        const deliver = deliverPage(page);

        await expect(deliver.getByText(/Starting export…/)).toBeVisible();
        const cancel = deliver.getByRole("button", { name: /^Cancel/ });
        await expect(cancel).toBeDisabled();
        const reason = deliver.getByText(CANCEL_REASON);
        await expect(reason).toBeVisible();
        await expect(cancel).toHaveAttribute(
          "aria-describedby",
          (await reason.getAttribute("id")) ?? "",
        );
        await expectFitsViewport(page, cancel);
        await expectFitsViewport(page, reason);
        await expect.poll(() => autoRebuildStatuses).toEqual([200]);
      } finally {
        releaseExport();
      }

      const deliver = deliverPage(page);
      await expect(deliver).toContainText(/Exported \d+ files? to export\//);
      await expect(deliver).not.toContainText(/Export failed|pipeline-slot/);
      expect(exportStatuses).toEqual([200]);
    });
  });
}
