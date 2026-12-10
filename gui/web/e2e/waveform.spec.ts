import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, type Page, test } from "@playwright/test";
import { timelineTestIds } from "../src/timeline/selectors";
import { e2eProjectPath } from "./env";
import { createScriptRecordingIdentityProject } from "./scriptRecordingIdentityProject";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openHostShare,
} from "./shareNavigation";
import { openProject } from "./stageNav";
import { zoomTimelineIn } from "./timelineZoom";
import {
  crashWaveformWorker,
  expectPaintedWaveformTile,
  rasterParity,
  waveformBackend,
  waveformTilesByMode,
  waveformTilesRendered,
  waveformWorkerRestarts,
} from "./waveformHook";

const thresholds = JSON.parse(
  fs.readFileSync(
    path.join(
      path.dirname(fileURLToPath(import.meta.url)),
      "waveform-thresholds.json",
    ),
    "utf8",
  ),
) as {
  max_tile_response_bytes: number;
  tile_count_slop: number;
  max_full_audio_bytes: number;
};

/** Record waveform and audio traffic for one page. */
function watchWaveformTraffic(page: Page) {
  const seen = {
    tiles: [] as { url: string; bytes: number }[],
    pcm: 0,
    audioWindows: 0,
    fullAudio: 0,
  };
  page.on("response", async (res) => {
    const url = res.url();
    if (url.includes("/waveform/tiles/")) {
      const body = await res.body().catch(() => Buffer.alloc(0));
      seen.tiles.push({ url, bytes: body.byteLength });
    }
    if (url.includes("/waveform/pcm/")) {
      seen.pcm += 1;
    }
    if (/\/api\/audio.*start_sec/.test(url)) {
      seen.audioWindows += 1;
    }
    if (url.includes("/api/audio") && !res.request().headers()["range"]) {
      const len = Number(res.headers()["content-length"] || 0);
      if (len > thresholds.max_full_audio_bytes) {
        seen.fullAudio += 1;
      }
    }
  });
  return seen;
}

test.describe("pyramid waveforms", () => {
  test("host draws tiles from the pyramid, never audio windows", async ({
    page,
    browserName,
  }) => {
    const seen = watchWaveformTraffic(page);
    await openProject(page, e2eProjectPath);
    await expect(page.locator(".stage-frame")).toBeVisible();
    await page.locator(".timeline-scroll").waitFor({ state: "visible" });

    const backend = await waveformBackend(page);
    if (browserName === "chromium") {
      expect(backend).toBe("webgl2");
      const parity = await rasterParity(page);
      expect(parity).not.toBeNull();
      expect(parity!).toBeLessThanOrEqual(2 / 255);
    } else {
      expect(["webgl2", "cpu-worker"]).toContain(backend);
    }
    await expectPaintedWaveformTile(page);

    // Deep zoom: tiles stay tile-sized and only the view (plus overscan) mounts.
    await zoomTimelineIn(page, { maxSteps: 16 });
    await expectPaintedWaveformTile(page);
    const layout = await page.evaluate((ids) => {
      const view =
        (document.querySelector(".timeline-scroll") as HTMLElement | null)
          ?.clientWidth ?? 0;
      const layers = [
        ...document.querySelectorAll(`[data-testid="${ids.waveform}"]`),
      ].map((layer) =>
        [...layer.querySelectorAll(`[data-testid="${ids.waveformTile}"]`)].map(
          (c) => c.getBoundingClientRect().width,
        ),
      );
      return { view, layers };
    }, timelineTestIds);
    const maxTiles =
      Math.ceil((layout.view + 2 * 512) / 512) + thresholds.tile_count_slop;
    for (const widths of layout.layers) {
      expect(widths.length).toBeLessThanOrEqual(maxTiles);
      for (const w of widths) {
        expect(w).toBeLessThanOrEqual(512 + 1);
      }
    }

    expect(seen.tiles.length).toBeGreaterThan(0);
    for (const { bytes } of seen.tiles) {
      expect(bytes).toBeLessThanOrEqual(thresholds.max_tile_response_bytes);
    }
    expect(seen.audioWindows).toBe(0);
    expect(seen.fullAudio).toBe(0);
  });

  test("host restarts a crashed raster worker and keeps painting", async ({
    page,
    browserName,
  }) => {
    await openProject(page, e2eProjectPath);
    await expect(page.locator(".stage-frame")).toBeVisible();
    await page.locator(".timeline-scroll").waitFor({ state: "visible" });
    const backend = await waveformBackend(page);
    await expectPaintedWaveformTile(page);

    // Against a baseline: the worker may already have restarted on its own.
    const restarts = await waveformWorkerRestarts(page);
    expect(await crashWaveformWorker(page)).toBe(restarts + 1);
    const rendered = await waveformTilesRendered(page);
    // Zoom in so the new worker has tiles to render.
    await zoomTimelineIn(page, { maxSteps: 4 });
    await expect
      .poll(() => waveformTilesRendered(page), { timeout: 30_000 })
      .toBeGreaterThan(rendered);
    await expectPaintedWaveformTile(page);
    expect(await waveformBackend(page)).toBe(backend);
    if (browserName === "chromium") {
      // Parity is a round trip through the new module worker.
      expect(await rasterParity(page)).not.toBeNull();
    }
  });

  test("host zooms to near-sample detail from PCM, with a bounded ruler", async ({
    page,
  }) => {
    const seen = watchWaveformTraffic(page);
    await openProject(page, e2eProjectPath);
    await expect(page.locator(".stage-frame")).toBeVisible();
    await page.locator(".timeline-scroll").waitFor({ state: "visible" });
    await expectPaintedWaveformTile(page);

    // Zoom in until the session-aware ceiling stops it (12,000 px/s on the
    // 60 s fixture), at most 50 steps.
    const { rulerWidthPx: width, atCeiling } = await zoomTimelineIn(page, {
      maxSteps: 50,
      untilCeiling: true,
    });
    expect(atCeiling).toBe(true);
    // The fixture's ceiling is the 12,000 px/s cap, not the content cap.
    expect(width).toBeGreaterThan(60 * 12000 * 0.99);
    expect(width).toBeLessThanOrEqual(15_000_000);

    // Below level 0 the host draws from PCM: 4 samples a CSS px, a line on a 2x screen.
    await expectPaintedWaveformTile(page);
    await expect.poll(() => seen.pcm, { timeout: 30_000 }).toBeGreaterThan(0);
    await expect
      .poll(
        async () => {
          const modes = await waveformTilesByMode(page);
          return (modes?.pcm ?? 0) + (modes?.line ?? 0);
        },
        { timeout: 30_000 },
      )
      .toBeGreaterThan(0);
    expect(seen.audioWindows).toBe(0);

    // Ruler: centisecond labels at the 10 ms step, and only a few viewports of ticks mount.
    const ruler = await page.evaluate(() => {
      const view =
        (document.querySelector(".timeline-scroll") as HTMLElement | null)
          ?.clientWidth ?? 0;
      const labels = [...document.querySelectorAll(".sys-ruler-tick")]
        .map((el) => el.textContent ?? "")
        .filter(Boolean);
      return { view, labels };
    });
    expect(ruler.labels.length).toBeGreaterThan(0);
    for (const label of ruler.labels) {
      expect(label).toMatch(/^\d+:\d{2}\.\d{2,4}$/);
    }
    // The ruler draws a window of at most four viewports and one label's bleed, a tick per 64 px at most.
    expect(ruler.labels.length).toBeLessThanOrEqual(
      Math.ceil((4 * ruler.view + 64) / 64) + 1,
    );
  });

  test("guest share draws tiles through the share route, with no PCM", async ({
    browser,
  }) => {
    await withShareableProject(async (projectPath) => {
      const hostContext = await browser.newContext();
      const guestContext = await browser.newContext();
      try {
        const host = await hostContext.newPage();
        await openHostShare(host, projectPath);
        // A viewer link opens on Review, which has no timeline; an editor link
        // opens on the Edit stage, where the waveforms are.
        const token = await createReviewShare(host, projectPath, "editor");

        const guest = await guestContext.newPage();
        const seen = watchWaveformTraffic(guest);
        await openGuestShare(guest, token);
        await expectPaintedWaveformTile(guest);
        expect(
          seen.tiles.some((t) =>
            t.url.includes(`/api/review/${token}/daw/waveform/tiles/`),
          ),
        ).toBe(true);
        expect(seen.tiles.every((t) => t.url.includes("/api/review/"))).toBe(
          true,
        );
        expect(seen.pcm).toBe(0);
        expect(seen.audioWindows).toBe(0);
      } finally {
        await guestContext.close();
        await hostContext.close();
      }
    });
  });
});

const TIMED_PIECES = 31;

function createManyPieceProject(prefix: string) {
  const created = createScriptRecordingIdentityProject(prefix);
  const project = JSON.parse(fs.readFileSync(created.projectPath, "utf8"));
  project.timeline.clips = [
    {
      id: "timed",
      track_id: "host",
      source_id: "primary",
      source_start: 0,
      source_end: 8,
      timeline_start: 0,
      fade_in_ms: 0,
      fade_out_ms: 0,
      join_in_mode: "fade",
      mute_regions: [],
      timing: {
        kind: "step",
        method: "bleed_lag",
        steps: Array.from({ length: TIMED_PIECES - 1 }, (_, i) => ({
          at: (i + 1) * 0.25,
          delta_sec: 0.1,
        })),
      },
    },
  ];
  project.timeline.duration_sec = 8 + (TIMED_PIECES - 1) * 0.1;
  fs.writeFileSync(created.projectPath, JSON.stringify(project));
  return created;
}

test("a visible timed clip mounts waveform pieces on its first frames", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await page.addInitScript(
        ({ clipId, pieceId }) => {
          const state = window as Window & { pieceCounts?: number[] };
          const pieceCounts: number[] = [];
          state.pieceCounts = pieceCounts;
          function sample() {
            const clip = document.querySelector(
              '[data-clip-id="timed"][data-testid="' + clipId + '"]',
            );
            const timeline = document.querySelector(".timeline-scroll");
            if (clip && timeline) {
              const visible = timeline.getBoundingClientRect();
              const bounds = clip.getBoundingClientRect();
              if (
                visible.width > 0 &&
                visible.height > 0 &&
                bounds.width > 0 &&
                bounds.right > visible.left &&
                bounds.left < visible.right &&
                bounds.bottom > visible.top &&
                bounds.top < visible.bottom
              ) {
                pieceCounts.push(
                  clip.querySelectorAll('[data-testid="' + pieceId + '"]')
                    .length,
                );
              }
            }
            if (pieceCounts.length < 8) requestAnimationFrame(sample);
          }
          requestAnimationFrame(sample);
        },
        {
          clipId: timelineTestIds.clip,
          pieceId: timelineTestIds.waveformPiece,
        },
      );
      await openProject(page, projectPath);
      const counts = () =>
        page.evaluate(
          () =>
            (window as Window & { pieceCounts?: number[] }).pieceCounts ?? [],
        );
      await expect.poll(async () => (await counts()).length).toBe(8);
      const frames = await counts();
      expect(frames.every((count) => count > 0 && count <= TIMED_PIECES)).toBe(
        true,
      );

      const mountedPieces = page
        .locator('[data-clip-id="timed"]')
        .getByTestId(timelineTestIds.waveformPiece);
      await expect(mountedPieces).toHaveCount(TIMED_PIECES);

      const viewportWidth = await page
        .locator(".timeline-scroll")
        .evaluate((node) => node.clientWidth);
      await zoomTimelineIn(page, {
        maxSteps: 16,
        minRangePx: viewportWidth * 3,
      });
      await expect
        .poll(async () => {
          const count = await mountedPieces.count();
          return count > 0 && count < TIMED_PIECES;
        })
        .toBe(true);
    },
    switchE2eProject,
    createManyPieceProject,
  );
});
