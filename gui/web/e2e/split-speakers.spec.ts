import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { registerE2eCleanupWorkspace } from "./cleanupManifest";
import { e2eProjectPath } from "./env";
import { switchE2eProject } from "./shareableProject";
import { openProject } from "./stageNav";

test.afterEach(async ({ page }) => {
  await page.goto("about:blank");
  await switchE2eProject(e2eProjectPath);
});

const SAMPLE_RATE = 16_000;
const DURATION_SEC = 16;

function encodeToneWav(freqHz: number): Buffer {
  const n = SAMPLE_RATE * DURATION_SEC;
  const dataSize = n * 2;
  const buf = Buffer.alloc(44 + dataSize);
  buf.write("RIFF", 0);
  buf.writeUInt32LE(36 + dataSize, 4);
  buf.write("WAVEfmt ", 8);
  buf.writeUInt32LE(16, 16);
  buf.writeUInt16LE(1, 20);
  buf.writeUInt16LE(1, 22);
  buf.writeUInt32LE(SAMPLE_RATE, 24);
  buf.writeUInt32LE(SAMPLE_RATE * 2, 28);
  buf.writeUInt16LE(2, 32);
  buf.writeUInt16LE(16, 34);
  buf.write("data", 36);
  buf.writeUInt32LE(dataSize, 40);
  for (let i = 0; i < n; i += 1) {
    const sample = 0.2 * Math.sin((2 * Math.PI * freqHz * i) / SAMPLE_RATE);
    buf.writeInt16LE(Math.round(sample * 32767), 44 + i * 2);
  }
  return buf;
}

function writeTwoTrackProject(): string {
  const workspaceDir = fs.mkdtempSync(
    path.join(os.tmpdir(), "sharecut-e2e-split-"),
  );
  const registered = registerE2eCleanupWorkspace(workspaceDir);
  if (!registered) {
    fs.rmSync(workspaceDir, { recursive: true, force: true });
    throw new Error("E2E workspace cleanup registration unavailable");
  }
  fs.mkdirSync(path.join(workspaceDir, "raw"));
  fs.writeFileSync(
    path.join(workspaceDir, "raw", "room.wav"),
    encodeToneWav(220),
  );
  fs.writeFileSync(
    path.join(workspaceDir, "raw", "desk.wav"),
    encodeToneWav(340),
  );

  const template = JSON.parse(
    fs.readFileSync(
      new URL("./fixtures/script-recording-identity.sharecut", import.meta.url),
      "utf8",
    ),
  );
  const makeTrack = (id: string, label: string, rel: string) => ({
    id,
    label,
    role: "dialogue",
    speaker: label,
    media: {
      path: rel,
      duration_sec: DURATION_SEC,
      sample_rate: SAMPLE_RATE,
      channels: 1,
    },
    room_tone: null,
    room_tone_origin: null,
    gate_fill: null,
    gain_db: 0,
    balance_basis: null,
    fader_db: 0,
    muted: false,
    transcript_gate: false,
    transcript_gate_scope: null,
    proxy: null,
    timeline_empty: false,
  });
  template.meta.name = "Split Speakers QA";
  template.meta.workspace_dir = workspaceDir;
  template.sources = [
    {
      id: "room_src",
      path: "raw/room.wav",
      speaker: "Room",
      label: "Room",
      offset_sec: 0,
      duration_sec: DURATION_SEC,
      sample_rate: SAMPLE_RATE,
      channels: 1,
      clipping_regions: [],
      clipping_truncated: false,
    },
    {
      id: "desk_src",
      path: "raw/desk.wav",
      speaker: "Desk",
      label: "Desk",
      offset_sec: 0,
      duration_sec: DURATION_SEC,
      sample_rate: SAMPLE_RATE,
      channels: 1,
      clipping_regions: [],
      clipping_truncated: false,
    },
  ];
  template.timeline.duration_sec = DURATION_SEC;
  template.timeline.tracks = [
    makeTrack("room", "Room", "raw/room.wav"),
    makeTrack("desk", "Desk", "raw/desk.wav"),
  ];
  template.timeline.clips = [
    {
      id: "c-room",
      track_id: "room",
      source_id: "room_src",
      source_start: 0,
      source_end: DURATION_SEC,
      timeline_start: 0,
      fade_in_ms: 0,
      fade_out_ms: 0,
      join_in_mode: "fade",
      mute_regions: [],
    },
    {
      id: "c-desk",
      track_id: "desk",
      source_id: "desk_src",
      source_start: 0,
      source_end: DURATION_SEC,
      timeline_start: 0,
      fade_in_ms: 0,
      fade_out_ms: 0,
      join_in_mode: "fade",
      mute_regions: [],
    },
  ];
  template.transcripts.per_track = [];
  const projectPath = path.join(workspaceDir, "episode.sharecut");
  fs.writeFileSync(projectPath, `${JSON.stringify(template, null, 2)}\n`);
  return projectPath;
}

test("Split speakers works from Analyze and Source cards with required count, sample, confidence preview, apply, and undo", async ({
  page,
}) => {
  const projectPath = writeTwoTrackProject();
  await switchE2eProject(projectPath);

  let splitPhase: "idle" | "preview" | "applied" | "undone" = "idle";
  let seenDryRunPayload: Record<string, unknown> | null = null;
  let seenApplyPayload: Record<string, unknown> | null = null;
  let initialProjectSnapshot: Record<string, unknown> | null = null;
  let headIdBeforeSplit: string | null = null;

  const previewResult = {
    dry_run: true,
    speakers: ["Ana", "Speaker 2"],
    method: "enroll",
    backend: "ecapa",
    turns: 3,
    seconds_by_speaker: { Ana: 8, "Speaker 2": 6 },
    crosstalk_sec: 2,
    low_confidence_sec: 3,
    preview: [{ start_sec: 0, end_sec: 5, speakers: ["Ana"] }],
    turn_details: [
      {
        start_sec: 0,
        end_sec: 6,
        speakers: ["Ana"],
        confidence: 0.92,
        unsure: false,
        overlapping: false,
        timeline_spans: [{ start_s: 0, end_s: 6 }],
      },
      {
        start_sec: 6,
        end_sec: 9,
        speakers: ["Speaker 2"],
        confidence: 0.35,
        unsure: true,
        overlapping: false,
        timeline_spans: [{ start_s: 6, end_s: 9 }],
      },
      {
        start_sec: 9,
        end_sec: 11,
        speakers: ["Ana", "Speaker 2"],
        confidence: 0.71,
        unsure: false,
        overlapping: true,
        timeline_spans: [{ start_s: 9, end_s: 11 }],
      },
    ],
    voice_clips: [
      {
        speaker: "Ana",
        start_sec: 0,
        end_sec: 5,
        confidence: 0.92,
        timeline_spans: [{ start_s: 0, end_s: 5 }],
      },
      {
        speaker: "Speaker 2",
        start_sec: 6,
        end_sec: 9,
        confidence: 0.35,
        timeline_spans: [{ start_s: 6, end_s: 9 }],
      },
    ],
  };

  const applyResult = {
    split_id: "split_desk",
    lanes: [
      { track_id: "desk", name: "Ana", muted_sec: 8 },
      { track_id: "desk_speaker_2", name: "Speaker 2", muted_sec: 8 },
    ],
    crosstalk_sec: 2,
    low_confidence_sec: 3,
    review_spans: [],
    history_head_id: "h-split-1",
  };

  await page.route("**/api/speaker/split", async (route) => {
    const body = JSON.parse(route.request().postData() ?? "{}") as Record<
      string,
      unknown
    >;
    if (body.dry_run) {
      seenDryRunPayload = body;
      splitPhase = "preview";
      await route.fulfill({
        json: {
          job: {
            id: "split-preview-1",
            kind: "split_speakers",
            project_path: projectPath,
            label: "Split speakers",
            status: "ok",
            current: 4,
            total: 4,
            message: "Split preview ready",
            error: null,
            result: previewResult,
          },
        },
      });
      return;
    }

    seenApplyPayload = body;
    splitPhase = "applied";
    await route.fulfill({
      json: {
        job: {
          id: "split-apply-1",
          kind: "split_speakers",
          project_path: projectPath,
          label: "Split speakers",
          status: "ok",
          current: 4,
          total: 4,
          message: "Split complete",
          error: null,
          result: applyResult,
        },
      },
    });
  });

  await page.route("**/api/pipeline/status**", async (route) => {
    if (splitPhase === "preview") {
      await route.fulfill({
        json: {
          job: {
            id: "split-preview-1",
            kind: "split_speakers",
            project_path: projectPath,
            label: "Split speakers",
            status: "ok",
            current: 4,
            total: 4,
            message: "Split preview ready",
            error: null,
            result: previewResult,
          },
        },
      });
      return;
    }
    if (splitPhase === "applied") {
      await route.fulfill({
        json: {
          job: {
            id: "split-apply-1",
            kind: "split_speakers",
            project_path: projectPath,
            label: "Split speakers",
            status: "ok",
            current: 4,
            total: 4,
            message: "Split complete",
            error: null,
            result: applyResult,
          },
        },
      });
      return;
    }
    await route.fallback();
  });

  await page.route("**/api/document/state**", async (route) => {
    if (splitPhase === "applied" && initialProjectSnapshot) {
      const nextJson = structuredClone(initialProjectSnapshot);
      const nextProj = nextJson.project as Record<string, unknown>;
      const tracks = nextProj.tracks as Array<Record<string, unknown>>;
      const desk = tracks.find((t) => t.id === "desk");
      nextProj.tracks = tracks.flatMap((t) =>
        t.id === "desk"
          ? [
              {
                ...t,
                label: "Ana",
                speaker: "Ana",
                speaker_split_id: "split_desk",
                speaker_audio_sec: 8,
              },
              {
                ...desk,
                id: "desk_speaker_2",
                label: "Speaker 2",
                speaker: "Speaker 2",
                speaker_split_id: "split_desk",
                speaker_audio_sec: 8,
              },
            ]
          : [t],
      );
      const nextHistory = nextProj.history as
        | Record<string, unknown>
        | undefined;
      if (nextHistory) {
        nextHistory.head_id = "h-split-1";
      }
      nextJson.server_seq = Number(initialProjectSnapshot.server_seq ?? 0) + 1;
      await route.fulfill({ json: nextJson });
      return;
    }
    if (splitPhase === "undone" && initialProjectSnapshot) {
      await route.fulfill({
        json: {
          ...initialProjectSnapshot,
          server_seq: Number(initialProjectSnapshot.server_seq ?? 0) + 2,
        },
      });
      return;
    }
    let json: Record<string, unknown>;
    try {
      const res = await route.fetch();
      json = (await res.json()) as Record<string, unknown>;
    } catch {
      await route.abort();
      return;
    }
    const proj = json.project as Record<string, unknown> | undefined;
    if (!initialProjectSnapshot && proj && Array.isArray(proj.tracks)) {
      initialProjectSnapshot = structuredClone(json);
      const history = proj.history as Record<string, unknown> | undefined;
      headIdBeforeSplit = (history?.head_id as string | undefined) ?? "h-init";
    }
    await route.fulfill({ json });
  });

  await page.route("**/api/document/command**", async (route) => {
    const body = JSON.parse(route.request().postData() ?? "{}") as {
      type?: string;
    };
    if (
      body.type === "UndoHistory" &&
      splitPhase === "applied" &&
      initialProjectSnapshot
    ) {
      splitPhase = "undone";
      const nextSeq = Number(initialProjectSnapshot.server_seq ?? 0) + 2;
      await route.fulfill({
        json: {
          ok: true,
          type: "Applied",
          plane: "document",
          command: {
            seq: nextSeq,
            command_id: "cmd-undo-1",
            type: "undo_history",
            client_id: "e2e",
            actor: "host",
          },
          snapshot: {
            ...initialProjectSnapshot,
            server_seq: nextSeq,
          },
          server_seq: nextSeq,
          history_head_id: headIdBeforeSplit,
        },
      });
      return;
    }
    await route.fallback();
  });

  await openProject(page, projectPath, { stage: "prepare" });

  await expect(page.getByText("One recording of several people?")).toHaveCount(
    0,
  );
  await expect(
    page.locator("[data-split-entry]").getByRole("button", {
      name: "Split speakers",
    }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Split speakers for Room" }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Split speakers for Desk" }),
  ).toBeVisible();

  await page
    .locator("[data-split-entry]")
    .getByRole("button", { name: "Split speakers" })
    .click();
  const panel = page.locator("[data-split-panel]");
  await expect(panel).toBeVisible();
  await expect(panel.getByLabel("Track to split")).toBeVisible();
  await expect(panel.getByLabel("Number of people")).toHaveValue("");
  await expect(
    panel.getByRole("button", { name: "Find voices" }),
  ).toBeDisabled();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await panel.getByRole("button", { name: "Close Split speakers" }).click();

  await page.getByRole("button", { name: "Split speakers for Desk" }).click();
  await expect(panel).toBeVisible();
  await expect(panel.getByLabel("Track to split")).toHaveValue("desk");

  const countInput = panel.getByLabel("Number of people");
  await countInput.fill("2");
  await panel.getByLabel("Voice 1 name").fill("Ana");
  await panel.getByLabel("Sample from (Ana)").fill("0:01");
  await panel.getByLabel("Sample to (Ana)").fill("0:05");
  await expectPageAxeClean(page);

  await panel.getByRole("button", { name: "Hear sample for Ana" }).click();
  await expect(
    panel.getByRole("button", { name: "Stop Ana sample" }),
  ).toBeVisible();
  await panel.getByRole("button", { name: "Stop Ana sample" }).click();

  await panel.getByRole("button", { name: "Find voices", exact: true }).click();
  await expect
    .poll(() => seenDryRunPayload)
    .toMatchObject({
      track_id: "desk",
      speaker_count: 2,
      names: ["Ana", "Speaker 2"],
      enrollment: { Ana: [[1, 5]] },
      dry_run: true,
    });

  const turns = panel.getByRole("list", { name: "Speaker turns" });
  await expect(turns.getByText("92% confidence")).toBeVisible();
  await expect(
    turns.getByText("Low confidence", { exact: true }),
  ).toBeVisible();
  await expect(
    turns.getByText("Overlapping speech", { exact: true }),
  ).toBeVisible();
  await expectPageAxeClean(page);

  await panel.getByRole("button", { name: "Hear Ana" }).click();
  await expect(panel.getByRole("button", { name: "Stop Ana" })).toBeVisible();
  await panel.getByRole("button", { name: "Stop Ana" }).click();

  await panel.getByRole("button", { name: "Needs attention (2)" }).click();
  await expect(turns.getByText("92% confidence")).toHaveCount(0);
  await expect(
    turns.getByText("Low confidence", { exact: true }),
  ).toBeVisible();
  await expect(
    turns.getByText("Overlapping speech", { exact: true }),
  ).toBeVisible();

  await panel.getByRole("button", { name: "Apply split" }).click();
  await expect
    .poll(() => seenApplyPayload)
    .toMatchObject({
      track_id: "desk",
      speaker_count: 2,
      dry_run: false,
    });

  await expect(
    page.getByRole("region", { name: "Status messages" }),
  ).toContainText(/Split Desk into 2 tracks: Ana and Speaker 2\./);
  await expect(page.getByRole("region", { name: /Ana/ })).toBeVisible();
  await expect(page.getByRole("region", { name: /Speaker 2/ })).toBeVisible();

  await page
    .getByRole("region", { name: "Status messages" })
    .getByRole("button", { name: "Undo" })
    .click();
  await expect(
    page.getByRole("button", { name: "Split speakers for Desk" }),
  ).toBeVisible();
  await expect(page.getByRole("region", { name: /Speaker 2/ })).toHaveCount(0);
});
