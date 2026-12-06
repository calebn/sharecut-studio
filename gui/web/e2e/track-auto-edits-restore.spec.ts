import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import {
  postDocumentCommand,
  waitForDocumentCommand,
  waiveRefineGate,
} from "./documentCommand";
import { e2eProjectPath } from "./env";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { switchE2eProject } from "./shareableProject";
import { openProject } from "./stageNav";
import { projectJson } from "./touchTimeline";

let projectPath: string;
let workspaceDir: string;

function sha256Hex(data: Buffer): string {
  return crypto.createHash("sha256").update(data).digest("hex");
}

function seedTrackAutoEdits(filePath: string, rootDir: string): void {
  const project = JSON.parse(fs.readFileSync(filePath, "utf8")) as {
    timeline: {
      tracks: Array<Record<string, unknown>>;
    };
    editorial?: {
      edit_log?: Array<Record<string, unknown>>;
    };
  };

  const refTrack = project.timeline.tracks.find((t) => t.id === "reference");
  if (!refTrack) {
    throw new Error("Expected reference track in aligned_dialogue fixture");
  }

  const rawRefPath = path.join(rootDir, "raw", "reference.wav");
  const rawStat = fs.statSync(rawRefPath);
  const rawSha = sha256Hex(fs.readFileSync(rawRefPath));

  const bedRelPath = "artifacts/room_tone/reference.wav";
  const bedAbsPath = path.join(rootDir, bedRelPath);
  fs.mkdirSync(path.dirname(bedAbsPath), { recursive: true });
  const bedBytes = fs.readFileSync(rawRefPath).subarray(0, 44 + 48_000 * 2);
  fs.writeFileSync(bedAbsPath, bedBytes);
  const bedSha = sha256Hex(bedBytes);

  const gateFillRelPath = "artifacts/gate_fill/reference.wav";
  const gateFillAbsPath = path.join(rootDir, gateFillRelPath);
  fs.mkdirSync(path.dirname(gateFillAbsPath), { recursive: true });
  fs.writeFileSync(gateFillAbsPath, bedBytes);

  const gateFill = {
    source: "room_tone_bed",
    path: gateFillRelPath,
    media_size: rawStat.size,
    media_mtime_ns: Math.round(rawStat.mtimeMs * 1_000_000),
    holes: 3,
    filled_sec: 1.5,
    level_db: -62.0,
    noise_db: -64.0,
    fade_ms: 10,
    audio_stream: 0,
  };

  const balanceBasis = {
    digest: "e2e-balance-digest",
    measured_lufs: -18.5,
    speech_gated: true,
  };

  refTrack.room_tone = {
    path: bedRelPath,
    duration_sec: 1.0,
    sample_rate: 48000,
    channels: 1,
  };
  refTrack.room_tone_origin = {
    kind: "extracted",
    source_id: null,
    source_start: 0.0,
    source_end: 1.0,
    source_path: "raw/reference.wav",
    media_sha256: rawSha,
    media_size: rawStat.size,
    media_mtime_ns: Math.round(rawStat.mtimeMs * 1_000_000),
    extractor_rev: 1,
    file_sha256: bedSha,
    floor_db: -62.0,
    bed_rms_db: -62.0,
    speech_prob: 0.0,
    checks: [],
  };
  refTrack.gate_fill = gateFill;
  refTrack.gain_db = -2.5;
  refTrack.balance_basis = balanceBasis;

  const now = new Date().toISOString();
  project.editorial = project.editorial ?? {};
  project.editorial.edit_log = [
    {
      id: "auto-bed-1",
      applied_at: now,
      operation: "extract_room_tone_beds",
      decision_ids: [],
      track_ids: ["reference"],
      source_start: null,
      source_end: null,
      timeline_start: null,
      timeline_end: null,
      reason: "extracted room tone",
      crossfade_ms: null,
      boundary_mode: null,
      cut_confidence: null,
      params: {},
      inverse: {
        kind: "clear_extracted_bed",
        tracks: [
          {
            track_id: "reference",
            path: bedRelPath,
            file_sha256: bedSha,
          },
        ],
      },
    },
    {
      id: "auto-gate-1",
      applied_at: now,
      operation: "fill_gate_holes",
      decision_ids: [],
      track_ids: ["reference"],
      source_start: null,
      source_end: null,
      timeline_start: null,
      timeline_end: null,
      reason: "mode auto",
      crossfade_ms: null,
      boundary_mode: null,
      cut_confidence: null,
      params: { mode: "auto" },
      inverse: {
        kind: "restore_gate_fill",
        tracks: [
          {
            track_id: "reference",
            prev_gate_fill: null,
            applied_gate_fill: gateFill,
          },
        ],
      },
    },
    {
      id: "auto-bal-1",
      applied_at: now,
      operation: "balance_levels",
      decision_ids: [],
      track_ids: ["reference"],
      source_start: null,
      source_end: null,
      timeline_start: null,
      timeline_end: null,
      reason: "target -16 LUFS",
      crossfade_ms: null,
      boundary_mode: null,
      cut_confidence: null,
      params: { target_lufs: -16 },
      inverse: {
        kind: "restore_track_levels",
        tracks: [
          {
            track_id: "reference",
            prev_gain_db: 0.0,
            applied_gain_db: -2.5,
            prev_balance_basis: null,
            applied_balance_basis: balanceBasis,
          },
        ],
      },
    },
  ];

  fs.writeFileSync(filePath, `${JSON.stringify(project, null, 2)}\n`);
}

async function referenceTrackState(page: Page): Promise<{
  gainDb: number;
  balanceLufs: number | null;
  roomToneKind: string | null;
  clipCount: number;
  autoEditIds: string[];
}> {
  const body = (await projectJson(page, projectPath)) as unknown as {
    tracks: Array<{
      id: string;
      gain_db: number;
      balance_measured_lufs: number | null;
      room_tone_kind: string | null;
    }>;
    clips: {
      tracks: Record<string, Array<Record<string, unknown>>>;
    };
    applied_edits: {
      records: Array<{ id: string }>;
    };
  };
  const track = body.tracks.find((t) => t.id === "reference");
  if (!track) throw new Error("Missing reference track");
  return {
    gainDb: track.gain_db,
    balanceLufs: track.balance_measured_lufs,
    roomToneKind: track.room_tone_kind,
    clipCount: (body.clips.tracks.reference ?? []).length,
    autoEditIds: body.applied_edits.records.map((r) => r.id),
  };
}

test.beforeEach(async () => {
  const fixture = createRelocatedE2eProject("sharecut-e2e-track-auto-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  seedTrackAutoEdits(projectPath, workspaceDir);
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

test("Prepare Clean and level links to Edit Track Inspector, restores balance_levels without losing later edits, and supports Undo/Redo", async ({
  page,
}) => {
  await waiveRefineGate(page, "e2e track auto edits", projectPath);
  await postDocumentCommand(
    page,
    "e2e-track-auto",
    "CutRange",
    { start: 2, end: 4, mode: "ripple" },
    projectPath,
  );

  await openProject(page, projectPath, { stage: "prepare" });
  const inspectLink = page.getByRole("button", {
    name: "Inspect in Edit, Clean and level",
  });
  await expect(inspectLink).toBeVisible();
  await inspectLink.click();

  await expect(
    page.getByRole("tab", { name: /^Edit\b/, selected: true }),
  ).toBeVisible();

  const inspector = page.getByRole("dialog", {
    name: "Inspector",
    exact: true,
  });
  await expect(inspector).toBeVisible();
  await expect(
    inspector.getByRole("button", { name: "Automatic edits", exact: true }),
  ).toBeVisible();

  const balRow = inspector.locator('[data-auto-edit-id="auto-bal-1"]');
  const gateRow = inspector.locator('[data-auto-edit-id="auto-gate-1"]');
  const bedRow = inspector.locator('[data-auto-edit-id="auto-bed-1"]');
  await expect(balRow).toBeVisible();
  await expect(gateRow).toBeVisible();
  await expect(bedRow).toBeVisible();

  const referenceLane = page.locator('.lane-row[data-track-id="reference"]');
  const seamGlyph = referenceLane.locator(".seam-mark .sys-seam-hit");
  await expect(seamGlyph).toHaveCount(1);

  await expectPageAxeClean(page, ".sys-inspector");

  const restoreDone = waitForDocumentCommand(
    page,
    projectPath,
    "RestoreAppliedEdit",
    (payload) =>
      Array.isArray(payload.ids) &&
      payload.ids.length === 1 &&
      payload.ids[0] === "auto-bal-1",
  );
  await balRow.getByRole("button", { name: /Restore/ }).click();
  await restoreDone;

  await expect(balRow).toHaveCount(0);
  await expect(gateRow).toBeVisible();
  await expect(bedRow).toBeVisible();
  await expect(seamGlyph).toHaveCount(1);

  await expect
    .poll(() => referenceTrackState(page))
    .toMatchObject({
      gainDb: 0,
      balanceLufs: null,
      roomToneKind: "extracted",
      clipCount: 2,
    });

  await page.evaluate(() => {
    if (document.activeElement instanceof HTMLElement) {
      document.activeElement.blur();
    }
  });
  await page.keyboard.press("ControlOrMeta+Z");
  await expect(balRow).toBeVisible();
  await expect(seamGlyph).toHaveCount(1);
  await expect
    .poll(() => referenceTrackState(page))
    .toMatchObject({
      gainDb: -2.5,
      balanceLufs: -18.5,
      clipCount: 2,
    });

  await page.keyboard.press("ControlOrMeta+Shift+Z");
  await expect(balRow).toHaveCount(0);
  await expect(seamGlyph).toHaveCount(1);
  await expect
    .poll(() => referenceTrackState(page))
    .toMatchObject({
      gainDb: 0,
      balanceLufs: null,
      clipCount: 2,
    });
});
