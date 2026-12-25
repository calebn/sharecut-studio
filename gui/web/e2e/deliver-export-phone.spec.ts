import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { expect, type Page, type Response, test } from "@playwright/test";
import type { PipelineJobSnapshot } from "../src/types/pipeline";
import { expectPageAxeClean } from "./axe";
import { repoRoot } from "./env";
import { expectNoHorizontalScroll } from "./modelsMock";
import {
  expectFitsViewport,
  expectVisibleInOverlay,
} from "./overlayReachability";
import { setRootFontSize } from "./rootFontSize";
import { withShareableProject } from "./shareableProject";
import {
  deliverPage,
  goToStage,
  openDeliverOutput,
  openProject,
  setScrub,
  showReadiness,
  startExport,
} from "./stageNav";

for (const viewport of [
  { width: 390, height: 844 },
  { width: 844, height: 390 },
]) {
  test(`phone ${viewport.width}x${viewport.height}: the starting export and its cancel reason are on screen`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      let release!: () => void;
      const gate = new Promise<void>((r) => {
        release = r;
      });
      await page.route("**/api/export/deliverables", async (route) => {
        await gate;
        await route.abort();
      });
      try {
        await startExport(page);
        const deliver = deliverPage(page);
        await expect(deliver.getByText(/Starting export…/)).toBeVisible();
        await expectFitsViewport(
          page,
          deliver.getByRole("button", { name: /^Cancel/ }),
        );
        await expectFitsViewport(page, deliver.getByText(/still starting/i));
      } finally {
        release();
      }
    });
  });
}

const episodeFile = (page: Page) =>
  page.getByRole("region", { name: "Episode file", exact: true });
const exportButton = (page: Page) =>
  page.getByRole("button", { name: /^Export(?: again)?$/ });
const postTo = (response: Response, endpoint: string) =>
  response.request().method() === "POST" &&
  new URL(response.url()).pathname === endpoint;

async function finishJob(
  page: Page,
  response: {
    ok(): boolean;
    text(): Promise<string>;
    json(): Promise<unknown>;
  },
): Promise<PipelineJobSnapshot> {
  expect(response.ok(), await response.text()).toBe(true);
  const payload = (await response.json()) as {
    job?: { id: string };
    job_id?: string;
  };
  const jobId = payload.job?.id ?? payload.job_id;
  if (!jobId) throw new Error("Export response did not return a job id");
  await expect
    .poll(
      async () => {
        const status = await page.request.get("/api/pipeline/status");
        const body = (await status.json()) as {
          jobs?: PipelineJobSnapshot[];
          job?: PipelineJobSnapshot;
        };
        const jobs = body.jobs ?? (body.job ? [body.job] : []);
        return jobs.find((candidate) => candidate.id === jobId)?.status;
      },
      { timeout: 45_000 },
    )
    .toMatch(/^(ok|error|cancelled)$/);
  const status = await page.request.get("/api/pipeline/status");
  const body = (await status.json()) as {
    jobs?: PipelineJobSnapshot[];
    job?: PipelineJobSnapshot;
  };
  const current =
    body.jobs?.find((candidate) => candidate.id === jobId) ?? body.job;
  if (current?.id !== jobId)
    throw new Error("Completed export job is unavailable");
  expect(current.status, current.error ?? undefined).toBe("ok");
  return current;
}

async function refreshMix(page: Page) {
  const response = page.waitForResponse((result) =>
    postTo(result, "/api/pipeline/render-preview"),
  );
  await page.getByRole("button", { name: "Refresh mix", exact: true }).click();
  await finishJob(page, await response);
}

async function clickExport(page: Page): Promise<Response> {
  const response = page.waitForResponse((result) =>
    postTo(result, "/api/export/deliverables"),
  );
  await exportButton(page).click();
  return response;
}

async function setPart(page: Page, start: number, end: number) {
  const file = episodeFile(page);
  const inn = file.getByRole("spinbutton", { name: "In", exact: true });
  const out = file.getByRole("spinbutton", { name: "Out", exact: true });
  const currentEnd = Number(await out.getAttribute("aria-valuenow"));
  if (start >= currentEnd) {
    await setScrub(page, out, String(end));
    await setScrub(page, inn, String(start));
  } else {
    await setScrub(page, inn, String(start));
    await setScrub(page, out, String(end));
  }
  await expect(inn).toHaveAttribute("aria-valuenow", String(start));
  await expect(out).toHaveAttribute("aria-valuenow", String(end));
}

test("phone 200% text: Deliver exposes and writes all four server presets", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await goToStage(page, "deliver");
    await showReadiness(page);
    await setRootFontSize(page, 32);
    await refreshMix(page);
    await openDeliverOutput(page, "Episode file");
    const formats = episodeFile(page).getByRole("group", {
      name: "Formats",
      exact: true,
    });
    await expect(formats.getByRole("button")).toHaveCount(4);
    const wav = formats.getByRole("button", { name: /^WAV/ });
    const mp3 = formats.getByRole("button", { name: /^MP3/ });
    const flac = formats.getByRole("button", { name: /^FLAC/ });
    const m4a = formats.getByRole("button", { name: /^M4A.*AAC/ });
    await expect(wav).toHaveAttribute("aria-pressed", "true");
    if ((await mp3.getAttribute("aria-pressed")) === "false") await mp3.click();
    await flac.click();
    await m4a.click();
    await expect(m4a).toHaveAttribute("aria-pressed", "true");
    await expect(flac).toHaveAttribute("aria-pressed", "true");
    await expectNoHorizontalScroll(page);
    const response = await clickExport(page);
    await finishJob(page, response);
    const emitted = fs.readdirSync(
      path.join(path.dirname(projectPath), "export"),
    );
    for (const extension of ["wav", "mp3", "flac", "m4a"]) {
      expect(emitted.some((name) => name.endsWith(`.${extension}`))).toBe(true);
    }
  });
});

test("desktop Episode file exports an unnamed range as the next numbered Part", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await goToStage(page, "deliver");
    await openDeliverOutput(page, "Episode file");
    const file = episodeFile(page);
    const partMode = file.getByRole("button", { name: "Part…", exact: true });
    await expect(partMode).toBeVisible();
    await partMode.click();
    await setPart(page, 1, 6);
    await expect(file.getByRole("textbox", { name: /^Part name/ })).toHaveValue(
      "",
    );
    const loudness = file.getByRole("radiogroup", {
      name: "Loudness",
      exact: true,
    });
    await loudness.getByRole("radio", { name: /^Broadcast/ }).click();
    await expect(exportButton(page)).toBeDisabled();
    await expect(exportButton(page)).toHaveAccessibleDescription(
      /Project default/,
    );
    await expect(
      file.getByText(/Part.*Project default|Project default.*Part/),
    ).toBeVisible();
    await loudness
      .getByRole("radio", { name: "Project default", exact: true })
      .click();
    await expect(exportButton(page)).toBeEnabled();
    await refreshMix(page);

    const response = await clickExport(page);
    const part = await finishJob(page, response);
    expect(response.request().postDataJSON().range).toEqual({
      start_s: 1,
      end_s: 6,
    });
    await expect(exportButton(page)).toHaveAttribute("data-tip", "Export");
    expect(part.result?.part).toMatchObject({
      number: 1,
      start_s: 1,
      end_s: 6,
    });
    await expect(
      file.getByRole("link", { name: /Download .* - Part 1\.mp3,/ }).first(),
    ).toBeVisible();
  });
});

test("phone replaces a named Part only after confirmation and preserves the episode download", async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await goToStage(page, "deliver");
    await showReadiness(page);
    await refreshMix(page);
    await openDeliverOutput(page, "Episode file");
    const file = episodeFile(page);
    const output = path.join(path.dirname(projectPath), "export");
    const digest = (name: string) =>
      createHash("sha256")
        .update(fs.readFileSync(path.join(output, name)))
        .digest("hex");

    const whole = await finishJob(page, await clickExport(page));
    const master = whole.result?.paths
      ?.map((name) => path.basename(name))
      .find((name) => name.endsWith(".wav"));
    if (!master) throw new Error("Whole-episode WAV is missing");
    const beforeWhole = digest(master);
    await expect(
      file.getByRole("link", { name: /^Download .*\.wav,/ }).first(),
    ).toBeVisible();

    const name = "Verification Part";
    const mp3 = `${name}.mp3`;
    const partMode = file.getByRole("button", { name: "Part…", exact: true });
    await expect(partMode).toBeVisible();
    await partMode.click();
    await setPart(page, 1, 6);
    await file.getByRole("textbox", { name: /^Part name/ }).fill(name);
    await expect(exportButton(page)).toHaveAttribute("data-tip", "Export");
    const first = await clickExport(page);
    expect(first.request().postDataJSON().range).toEqual({
      name,
      start_s: 1,
      end_s: 6,
    });
    await finishJob(page, first);
    const part = file.getByRole("link", {
      name: /Download Verification Part\.mp3,/,
    });
    await expect(part).toBeVisible();
    const beforePart = digest(mp3);

    await setPart(page, 8, 15);
    const rejected = await clickExport(page);
    expect(rejected.status()).toBe(409);
    expect(rejected.headers()["x-sharecut-error-code"]).toBe(
      "export_part_name_exists",
    );
    const submitted = rejected.request().postDataJSON();
    expect(submitted.range).toEqual({ name, start_s: 8, end_s: 15 });

    const dialog = page.getByRole("dialog", {
      name: /Replace.*Verification Part/,
    });
    const keep = dialog.getByRole("button", { name: "Keep files" });
    const replace = dialog.getByRole("button", { name: "Replace files" });
    await expectFitsViewport(page, dialog);
    await expectVisibleInOverlay(dialog, replace);
    await expect(keep).toBeFocused();
    expect(digest(mp3)).toBe(beforePart);
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    expect(digest(mp3)).toBe(beforePart);

    const retry = await clickExport(page);
    expect(retry.status()).toBe(409);
    expect(retry.request().postDataJSON()).toEqual(submitted);
    await expect(keep).toBeFocused();
    const accepted = page.waitForResponse((result) =>
      postTo(result, "/api/export/deliverables"),
    );
    await replace.press("Enter");
    const replacement = await accepted;
    expect(replacement.request().postDataJSON()).toEqual({
      ...submitted,
      range: { ...submitted.range, overwrite: true },
    });
    const saved = await finishJob(page, replacement);
    expect(saved.result?.part).toMatchObject({
      name,
      start_s: 8,
      end_s: 15,
      replaced: expect.arrayContaining([mp3]),
    });
    expect(digest(mp3)).not.toBe(beforePart);
    expect(digest(master)).toBe(beforeWhole);

    await file
      .getByRole("button", { name: "Whole episode", exact: true })
      .click();
    await expect(exportButton(page)).toBeEnabled();
    const download = page.waitForEvent("download");
    await page.getByRole("link", { name: /^Download all / }).click();
    const artifact = info.outputPath("whole-episode.zip");
    await (await download).saveAs(artifact);
    const archiveNames = execFileSync(
      process.env.CI ? "python" : path.join(repoRoot, ".venv/bin/python"),
      [
        "-c",
        "import json, sys, zipfile; print(json.dumps(zipfile.ZipFile(sys.argv[1]).namelist()))",
        artifact,
      ],
      { encoding: "utf8" },
    );
    const members = JSON.parse(archiveNames) as string[];
    expect(members.map((member) => path.basename(member))).toContain(master);
    expect(
      members.some((member) => path.basename(member).startsWith(`${name}.`)),
    ).toBe(false);
  });
});

test("desktop 1280x800: keyboard Export focus moves to Cancel while running, then Download all or Try again", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await goToStage(page, "deliver");
    await refreshMix(page);

    let holdGate: Promise<void> | null = null;
    let releaseHold: (() => void) | null = null;
    const armHold = () => {
      holdGate = new Promise<void>((resolve) => {
        releaseHold = resolve;
      });
    };
    const release = () => {
      releaseHold?.();
      holdGate = null;
      releaseHold = null;
    };

    let mockFailPhase: "none" | "running" | "error" = "none";
    const failJobId = "e2e-fail-export";
    const makeFailJob = (status: "running" | "error"): PipelineJobSnapshot => ({
      id: failJobId,
      project_path: projectPath,
      from_step: null,
      only_step: null,
      kind: "export",
      status,
      current: null,
      total: null,
      message: status === "running" ? "Exporting" : "Export failed",
      error: status === "error" ? "Simulated export failure" : null,
      elapsed_sec: 0.1,
      steps: [],
    });

    await page.route("**/api/export/deliverables", async (route) => {
      if (mockFailPhase === "running") {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ job_id: failJobId }),
        });
        return;
      }
      await route.continue();
    });

    await page.route("**/api/pipeline/status", async (route) => {
      if (mockFailPhase !== "none") {
        const snapshot = makeFailJob(mockFailPhase);
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            running: mockFailPhase === "running",
            job: snapshot,
            jobs: [snapshot],
          }),
        });
        return;
      }
      if (holdGate) {
        const res = await route.fetch();
        const json = (await res.json()) as {
          jobs?: PipelineJobSnapshot[];
          job?: PipelineJobSnapshot | null;
        };
        const runningOnly = (job: PipelineJobSnapshot): PipelineJobSnapshot =>
          job.kind === "export"
            ? { ...job, status: "running", message: "Exporting" }
            : job;
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            ...json,
            ...(json.jobs ? { jobs: json.jobs.map(runningOnly) } : {}),
            ...(json.job ? { job: runningOnly(json.job) } : {}),
          }),
        });
        return;
      }
      await route.continue();
    });

    await page.route("**/api/pipeline/events*", async (route) => {
      if (holdGate) {
        await holdGate;
      }
      if (mockFailPhase !== "none") {
        const snapshot = makeFailJob("error");
        await route.fulfill({
          status: 200,
          contentType: "text/event-stream",
          body: `data: ${JSON.stringify({ type: "done", job: snapshot })}\n\n`,
        });
        return;
      }
      await route.continue();
    });

    const exportFoot = page.getByRole("region", {
      name: "Export",
      exact: true,
    });
    const cancelBtn = exportFoot.getByRole("button", {
      name: "Cancel export",
      exact: true,
    });
    const downloadAll = page.getByRole("link", { name: /^Download all / });
    const tryAgain = exportFoot.getByRole("button", {
      name: "Try again to export",
      exact: true,
    });

    try {
      armHold();
      const exp = exportButton(page);
      await exp.focus();
      await expect(exp).toBeFocused();
      await page.keyboard.press("Enter");

      await expect(cancelBtn).toBeEnabled();
      await expect(cancelBtn).toBeFocused();
      const activeWhileRunning = await page.evaluate(
        () =>
          document.activeElement?.className ?? document.activeElement?.tagName,
      );
      expect(activeWhileRunning).not.toContain("dv-stage");
      expect(activeWhileRunning).not.toBe("BODY");

      release();
      await expect
        .poll(
          () =>
            page.evaluate(() => ({
              key: document.activeElement?.getAttribute("data-focus-key"),
              tag: document.activeElement?.tagName,
              cls: document.activeElement?.className,
            })),
          { timeout: 30_000 },
        )
        .toMatchObject({
          key: expect.stringMatching(/^export:(primary|run)$/),
        });
      await expect(downloadAll).toBeVisible({ timeout: 30_000 });

      // Second export that fails while running so Export again -> Cancel -> Try again -> Cancel is proven.
      const again = exportButton(page);
      mockFailPhase = "running";
      armHold();
      await again.focus();
      await expect(again).toBeFocused();
      await page.keyboard.press("Enter");

      await expect(cancelBtn).toBeEnabled();
      await expect(cancelBtn).toBeFocused();

      mockFailPhase = "error";
      release();
      await expect(tryAgain).toBeFocused({ timeout: 30_000 });

      mockFailPhase = "none";
      armHold();
      await page.keyboard.press("Enter");
      await expect(cancelBtn).toBeEnabled();
      await expect(cancelBtn).toBeFocused();

      release();
      await expect
        .poll(
          () =>
            page.evaluate(() => ({
              key: document.activeElement?.getAttribute("data-focus-key"),
              tag: document.activeElement?.tagName,
              cls: document.activeElement?.className,
            })),
          { timeout: 30_000 },
        )
        .toMatchObject({
          key: expect.stringMatching(/^export:(primary|run)$/),
        });
    } finally {
      release();
      mockFailPhase = "none";
      await page.unroute("**/api/pipeline/events*");
      await page.unroute("**/api/pipeline/status");
      await page.unroute("**/api/export/deliverables");
    }
  });
});

test.describe("phone 200% text exported files reflow", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("390x844 and 320x640 at 200% text keep exported files within bounds, >=44px tall, and axe clean", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      const bounceRes = await page.request.post("/api/export/bounce", {
        data: { path: projectPath, start_s: 1, end_s: 3 },
      });
      await finishJob(page, bounceRes);

      await goToStage(page, "deliver");
      await showReadiness(page);
      await refreshMix(page);
      await openDeliverOutput(page, "Episode file");
      await finishJob(page, await clickExport(page));

      const file = episodeFile(page);
      await expect(
        file.getByRole("heading", { name: "Exports of a selection" }),
      ).toBeVisible();
      await expect(
        file.getByRole("link", { name: /^Download .*\.wav,/ }).first(),
      ).toBeVisible();

      await setRootFontSize(page, 32);

      for (const vp of [
        { width: 390, height: 844 },
        { width: 320, height: 640 },
      ]) {
        await page.setViewportSize(vp);
        await expectNoHorizontalScroll(page);

        const metrics = await page.evaluate(() => {
          const dvPage = document.querySelector(".dv-page");
          const region = document.querySelector(
            'section[aria-label="Episode file"], [aria-label="Episode file"]',
          );
          return {
            docScrollW: document.documentElement.scrollWidth,
            innerW: window.innerWidth,
            pageScrollW: dvPage ? dvPage.scrollWidth : 0,
            pageClientW: dvPage ? dvPage.clientWidth : 0,
            regionScrollW: region ? region.scrollWidth : 0,
            regionClientW: region ? region.clientWidth : 0,
          };
        });
        expect(metrics.docScrollW).toBeLessThanOrEqual(metrics.innerW);
        expect(metrics.pageScrollW).toBeLessThanOrEqual(metrics.pageClientW);
        expect(metrics.regionScrollW).toBeLessThanOrEqual(
          metrics.regionClientW,
        );

        const actions = file.locator(".dv-file-action");
        const count = await actions.count();
        expect(count).toBeGreaterThan(0);
        for (let i = 0; i < count; i++) {
          const action = actions.nth(i);
          await action.scrollIntoViewIfNeeded();
          const box = await action.boundingBox();
          expect(box).not.toBeNull();
          expect(box!.x).toBeGreaterThanOrEqual(-1);
          expect(box!.x + box!.width).toBeLessThanOrEqual(vp.width + 1);
          expect(box!.height).toBeGreaterThanOrEqual(44);
        }
      }

      await page.setViewportSize({ width: 390, height: 844 });
      await expectPageAxeClean(page);
    });
  });
});
