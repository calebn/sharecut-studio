import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { expect, type Page, type Response, test } from "@playwright/test";
import type { PipelineJobSnapshot } from "../src/types/pipeline";
import { repoRoot } from "./env";
import {
  expectFitsViewport,
  expectVisibleInOverlay,
} from "./overlayReachability";
import { withShareableProject } from "./shareableProject";
import {
  deliverPage,
  goToStage,
  openProject,
  setScrub,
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
          deliver.getByRole("button", { name: "Cancel" }),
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
  response: Response,
): Promise<PipelineJobSnapshot> {
  expect(response.ok(), await response.text()).toBe(true);
  const { job } = (await response.json()) as { job: { id: string } };
  await expect
    .poll(
      async () => {
        const status = await page.request.get("/api/pipeline/status");
        const body = (await status.json()) as {
          jobs?: PipelineJobSnapshot[];
          job?: PipelineJobSnapshot;
        };
        const jobs = body.jobs ?? (body.job ? [body.job] : []);
        return jobs.find((candidate) => candidate.id === job.id)?.status;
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
    body.jobs?.find((candidate) => candidate.id === job.id) ?? body.job;
  if (current?.id !== job.id)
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

test("desktop Episode file exports an unnamed range as the next numbered Part", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await goToStage(page, "deliver");
    const file = episodeFile(page);
    const partMode = file.getByRole("button", { name: "Part…", exact: true });
    await expect(partMode).toBeVisible();
    await partMode.click();
    await setPart(page, 1, 6);
    await expect(file.getByRole("textbox", { name: /^Part name/ })).toHaveValue(
      "",
    );
    const loudness = file.getByRole("group", { name: "Loudness", exact: true });
    await loudness.getByRole("button", { name: /^Broadcast/ }).click();
    await expect(exportButton(page)).toBeDisabled();
    await expect(exportButton(page)).toHaveAccessibleDescription(
      /Project default/,
    );
    await expect(
      file.getByText(/Part.*Project default|Project default.*Part/),
    ).toBeVisible();
    await loudness
      .getByRole("button", { name: "Project default", exact: true })
      .click();
    await expect(exportButton(page)).toBeEnabled();
    await refreshMix(page);

    const response = await clickExport(page);
    const part = await finishJob(page, response);
    expect(response.request().postDataJSON().range).toEqual({
      start_s: 1,
      end_s: 6,
    });
    await expect(exportButton(page)).toHaveAttribute("title", "Export");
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
    const file = episodeFile(page);
    const output = path.join(path.dirname(projectPath), "export");
    const digest = (name: string) =>
      createHash("sha256")
        .update(fs.readFileSync(path.join(output, name)))
        .digest("hex");
    await refreshMix(page);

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
    await expect(exportButton(page)).toHaveAttribute("title", "Export");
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
