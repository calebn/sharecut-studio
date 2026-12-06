import fs from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { postDocumentCommand, waiveRefineGate } from "./documentCommand";
import { e2eProjectPath } from "./env";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { switchE2eProject } from "./shareableProject";
import { goToStage, inspectSelection, openProject } from "./stageNav";
import { projectJson } from "./touchTimeline";

let projectPath: string;
let workspaceDir: string;

function seedPendingAutoMute(filePath: string): void {
  const project = JSON.parse(fs.readFileSync(filePath, "utf8")) as {
    editorial?: {
      edit_decisions?: Array<Record<string, unknown>>;
    };
  };
  project.editorial = project.editorial ?? {};
  project.editorial.edit_decisions = [
    {
      id: "auto-mute-e2e-1",
      track_id: "reference",
      type: "mute",
      start: 10,
      end: 12,
      proposal_origin: "programmatic",
      boundary_intent: "programmatic",
      reason: "off_speaker",
      scope: "track",
      applied: false,
    },
  ];
  fs.writeFileSync(filePath, `${JSON.stringify(project, null, 2)}\n`);
}

async function setupMuteAndLaterCut(page: Page): Promise<void> {
  await waiveRefineGate(page, "e2e auto mute", projectPath);
  await postDocumentCommand(
    page,
    "e2e-auto-mute",
    "ApproveEdits",
    { ids: ["auto-mute-e2e-1"] },
    projectPath,
  );
  await waiveRefineGate(page, "e2e later unrelated cut", projectPath);
  await postDocumentCommand(
    page,
    "e2e-auto-mute",
    "CutRange",
    { start: 2, end: 4, mode: "ripple" },
    projectPath,
  );
}

async function referenceClipState(page: Page): Promise<{
  clipCount: number;
  muteCount: number;
}> {
  const body = (await projectJson(page, projectPath)) as unknown as {
    clips: {
      tracks: Record<
        string,
        Array<{ mute_regions?: Array<Record<string, unknown>> }>
      >;
    };
  };
  const clips = body.clips.tracks.reference ?? [];
  const muteCount = clips.reduce(
    (sum, clip) => sum + (clip.mute_regions?.length ?? 0),
    0,
  );
  return { clipCount: clips.length, muteCount };
}

test.beforeEach(async () => {
  const fixture = createRelocatedE2eProject("sharecut-e2e-auto-mute-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  seedPendingAutoMute(projectPath);
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

test("automatic mute is selectable on the timeline, restores via Inspector without losing later edits, and supports Undo/Redo", async ({
  page,
}) => {
  await setupMuteAndLaterCut(page);
  await openProject(page, projectPath);
  await goToStage(page, "edit");

  const referenceLane = page.locator('.lane-row[data-track-id="reference"]');
  const muteTarget = referenceLane.locator(
    '.applied-mute-mark .applied-mute-hit[data-hit-kind="applied-mute"]',
  );
  const seamGlyph = referenceLane.locator(".seam-mark .sys-seam-hit");

  await expect(muteTarget).toHaveCount(1);
  await expect(seamGlyph).toHaveCount(1);
  expect(await referenceClipState(page)).toEqual({
    clipCount: 2,
    muteCount: 1,
  });

  await muteTarget.click();
  await expect(muteTarget).toHaveAttribute("aria-pressed", "true");
  await expect(seamGlyph).toHaveAttribute("aria-pressed", "false");

  await inspectSelection(page);
  const inspector = page.getByRole("dialog", {
    name: "Inspector",
    exact: true,
  });
  await expect(inspector).toBeVisible();
  await expect(inspector.getByText("Automatic mute")).toBeVisible();
  await expect(inspector.getByText("Mute: off_speaker")).toBeVisible();
  await expectPageAxeClean(page, ".sys-inspector");
  await expectPageAxeClean(page, ".timeline-area");

  const restoreRequest = page.waitForResponse((response) => {
    const request = response.request();
    if (
      request.method() !== "POST" ||
      !request.url().includes("/api/document/command")
    ) {
      return false;
    }
    return request.postDataJSON()?.type === "RestoreAppliedEdit";
  });
  await inspector.getByRole("button", { name: "Restore", exact: true }).click();
  expect((await restoreRequest).ok()).toBe(true);

  await expect(muteTarget).toHaveCount(0);
  await expect(seamGlyph).toHaveCount(1);
  await expect
    .poll(() => referenceClipState(page))
    .toEqual({ clipCount: 2, muteCount: 0 });

  await page.evaluate(() => {
    if (document.activeElement instanceof HTMLElement) {
      document.activeElement.blur();
    }
  });
  await page.keyboard.press("ControlOrMeta+Z");
  await expect(muteTarget).toHaveCount(1);
  await expect(seamGlyph).toHaveCount(1);
  await expect
    .poll(() => referenceClipState(page))
    .toEqual({ clipCount: 2, muteCount: 1 });

  await page.keyboard.press("ControlOrMeta+Shift+Z");
  await expect(muteTarget).toHaveCount(0);
  await expect(seamGlyph).toHaveCount(1);
  await expect
    .poll(() => referenceClipState(page))
    .toEqual({ clipCount: 2, muteCount: 0 });
});
