import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { expectSurfaceAxeClean } from "./axe";
import { registerE2eCleanupWorkspace } from "./cleanupManifest";
import { repoRoot } from "./env";
import { expectNoHorizontalScroll, expectTouchTargets } from "./modelsMock";
import { e2eRuntimeEnv } from "./runtimeEnv";
import { withShareableProject } from "./shareableProject";
import { openProject } from "./stageNav";

const python = process.env.CI
  ? "python"
  : path.join(repoRoot, ".venv/bin/python");

function fixture(prefix: string, name: string) {
  const workspaceDir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  registerE2eCleanupWorkspace(workspaceDir);
  const projectPath = execFileSync(
    python,
    [
      "-c",
      [
        "import sys",
        "from pathlib import Path",
        "from tests.daw_export_fixture import create_daw_export_project",
        "from podcast_mcp.models.episode import TrackRole",
        "from podcast_mcp.segments.store import SegmentStore",
        "from podcast_mcp.services.app import ProjectWorkspace",
        "from podcast_mcp.services.document import save_segment, report_segment_drift",
        "from podcast_mcp.services.document_sync import submit_segment_insert",
        "ws = create_daw_export_project(Path(sys.argv[1]).resolve())",
        "store = SegmentStore()",
        "first = save_segment(ws, store, name=sys.argv[2], clip_ids=['moved'], role=TrackRole.INTRO)",
        "submit_segment_insert(ws.path, first.id, 'end', version=first.version)",
        "second = save_segment(ProjectWorkspace.open(ws.path, adopt=False), store, name=sys.argv[2], clip_ids=['overlap'], role=TrackRole.INTRO)",
        "assert second.version == 2",
        "rows = report_segment_drift(ws.path, store)",
        "assert len(rows) == 1 and rows[0]['state'] == 'newer'",
        "print(ws.path)",
      ].join("\n"),
      workspaceDir,
      name,
    ],
    {
      cwd: repoRoot,
      encoding: "utf8",
      env: e2eRuntimeEnv(process.env, `segment-drift-${process.pid}`),
    },
  ).trim();
  return { workspaceDir, projectPath };
}

for (const viewport of [
  { width: 1280, height: 800 },
  { width: 390, height: 844 },
]) {
  test(`a newer segment notice preserves copied audio at ${viewport.width}px`, async ({
    page,
  }, info) => {
    await page.setViewportSize(viewport);
    const name = "Synthetic intro";
    await withShareableProject(
      async (projectPath) => {
        await openProject(page, projectPath);
        const title = page.getByText(`${name} has a newer version`);
        await expect(title).toBeVisible();
        const slot = page.locator(".sys-room-alert-slot");
        await expect(
          slot.getByText("This episode keeps its inserted audio."),
        ).toBeVisible();
        await expectSurfaceAxeClean(page, ".sys-room-alert-slot");
        await expectNoHorizontalScroll(page);
        await expectTouchTargets(slot);
        await info.attach("version-notice", {
          body: await page.screenshot(),
          contentType: "image/png",
        });
        const saved = fs.readFileSync(projectPath);
        const raw = path.join(path.dirname(projectPath), "raw");
        const copied = fs
          .readdirSync(raw)
          .filter(
            (file) =>
              file.startsWith("segment-") &&
              fs.statSync(path.join(raw, file)).isFile(),
          )
          .map(
            (file) => [file, fs.readFileSync(path.join(raw, file))] as const,
          );
        expect(copied.length).toBeGreaterThan(0);
        await slot.getByRole("button", { name: "Keep current audio" }).click();
        await expect(title).toBeHidden();
        expect(fs.readFileSync(projectPath)).toEqual(saved);
        for (const [file, bytes] of copied) {
          expect(fs.readFileSync(path.join(raw, file))).toEqual(bytes);
        }
      },
      undefined,
      (prefix) => fixture(prefix, name),
    );
  });
}
