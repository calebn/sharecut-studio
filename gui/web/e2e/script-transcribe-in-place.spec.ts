import fs from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import type {
  PipelineJobSnapshot,
  PipelineStatusResponse,
} from "../src/types/pipeline";
import { expectPageAxeClean } from "./axe";
import { createRelocatedE2eProject } from "./liveProject";
import { withShareableProject } from "./shareableProject";
import { openProject, phone, stageTab } from "./stageNav";

function withoutTranscript(projectPath: string) {
  const project = JSON.parse(fs.readFileSync(projectPath, "utf8")) as {
    transcripts: { per_track: unknown[]; combined: unknown };
  };
  project.transcripts = { per_track: [], combined: null };
  fs.writeFileSync(projectPath, `${JSON.stringify(project, null, 2)}\n`);
}

function transcribing(projectPath: string): PipelineJobSnapshot {
  return {
    id: "transcribe-in-place",
    project_path: projectPath,
    from_step: null,
    only_step: null,
    kind: "pipeline",
    status: "running",
    current: 1,
    total: 4,
    message: null,
    error: null,
    elapsed_sec: 12,
    steps: [
      { name: "ingest_tracks", status: "ok", elapsed_sec: 1, error: null },
      {
        name: "transcribe_tracks",
        status: "running",
        elapsed_sec: 11,
        error: null,
      },
    ],
    step_progress: {
      step: "transcribe_tracks",
      unit: "tracks",
      current: 1,
      total: 2,
      fraction: 0.5,
      eta_sec: null,
    },
  };
}

async function mockRun(page: Page, job: PipelineJobSnapshot) {
  let started = false;
  await page.route("**/api/pipeline/run", (route) => {
    started = true;
    return route.fulfill({ json: { job } });
  });
  await page.route("**/api/pipeline/status", (route) => {
    const body: PipelineStatusResponse = started
      ? { running: true, job, jobs: [job], running_count: 1 }
      : { running: false, job: null, jobs: [], running_count: 0 };
    return route.fulfill({ json: body });
  });
  await page.route("**/api/pipeline/events*", (route) => route.abort());
}

const VIEWPORTS = [
  { name: "desktop", width: 1280, height: 800 },
  { name: "phone", width: 390, height: 844 },
];

for (const viewport of VIEWPORTS) {
  test(`Script: Transcribe starts in place and stays in Edit on ${viewport.name}`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    await withShareableProject(
      async (projectPath) => {
        await mockRun(page, transcribing(projectPath));
        await openProject(page, projectPath, { stage: "edit" });
        if (viewport.name === "phone") {
          await phone.showText(page);
        }
        await expect(page.getByText("No transcript yet")).toBeVisible();
        await page
          .getByRole("button", { name: "Transcribe this episode" })
          .click();

        await expect(
          page.getByRole("progressbar", { name: "Transcribing" }),
        ).toHaveAttribute("aria-valuenow", "50");
        await expect(
          page.getByText("Transcribing", { exact: true }),
        ).toBeVisible();
        await expect(stageTab(page, "edit")).toHaveAttribute(
          "aria-selected",
          "true",
        );
        await expectPageAxeClean(page);
      },
      undefined,
      (prefix) => {
        const project = createRelocatedE2eProject(prefix);
        withoutTranscript(project.projectPath);
        return project;
      },
    );
  });
}
