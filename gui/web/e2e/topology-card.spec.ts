import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { registerE2eCleanupWorkspace } from "./cleanupManifest";
import { e2eProjectPath } from "./env";
import { switchE2eProject } from "./shareableProject";
import { openProject, openProjectMenu } from "./stageNav";

test.afterEach(async ({ page }) => {
  await page.goto("about:blank");
  await switchE2eProject(e2eProjectPath);
});

const SAMPLE_RATE = 16_000;
const DURATION_SEC = 26;

function mulberry32(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) | 0;
    let z = Math.imul(state ^ (state >>> 15), 1 | state);
    z = (z + Math.imul(z ^ (z >>> 7), 61 | z)) ^ z;
    return ((z ^ (z >>> 14)) >>> 0) / 4_294_967_296;
  };
}

function buildSpeechSamples(
  f0: number,
  spans: ReadonlyArray<readonly [number, number]>,
  seed: number,
): Float32Array {
  const n = SAMPLE_RATE * DURATION_SEC;
  const out = new Float32Array(n);
  const rand = mulberry32(seed);
  for (let i = 0; i < n; i += 1) {
    const t = i / SAMPLE_RATE;
    const floor = (rand() - 0.5) * 0.001;
    const active = spans.some(([a, b]) => t >= a && t < b);
    if (!active) {
      out[i] = floor;
      continue;
    }
    const wave =
      0.35 * Math.sin(2 * Math.PI * f0 * t) +
      0.25 * Math.sin(2 * Math.PI * (f0 * 2.13) * t) +
      0.15 * Math.sin(2 * Math.PI * (f0 * 3.47) * t) +
      (rand() - 0.5) * 0.16;
    const syllable = 0.55 + 0.45 * Math.sin(2 * Math.PI * 4.2 * t);
    out[i] = wave * syllable * 0.25 + floor;
  }
  return out;
}

function mixSamples(a: Float32Array, b: Float32Array): Float32Array {
  const out = new Float32Array(a.length);
  for (let i = 0; i < a.length; i += 1) {
    out[i] = Math.max(-0.98, Math.min(0.98, a[i] + b[i]));
  }
  return out;
}

function encodeWav(samples: Float32Array, sampleRate = SAMPLE_RATE): Buffer {
  const dataSize = samples.length * 2;
  const buf = Buffer.alloc(44 + dataSize);
  buf.write("RIFF", 0);
  buf.writeUInt32LE(36 + dataSize, 4);
  buf.write("WAVEfmt ", 8);
  buf.writeUInt32LE(16, 16);
  buf.writeUInt16LE(1, 20);
  buf.writeUInt16LE(1, 22);
  buf.writeUInt32LE(sampleRate, 24);
  buf.writeUInt32LE(sampleRate * 2, 28);
  buf.writeUInt16LE(2, 32);
  buf.writeUInt16LE(16, 34);
  buf.write("data", 36);
  buf.writeUInt32LE(dataSize, 40);
  for (let i = 0; i < samples.length; i += 1) {
    const clamped = Math.max(-1, Math.min(1, samples[i]));
    buf.writeInt16LE(Math.round(clamped * 32767), 44 + i * 2);
  }
  return buf;
}

function writeSyntheticProject(
  prefix: string,
  opts: { combined: boolean },
): { projectPath: string; bobSoloPath: string; workspaceDir: string } {
  const workspaceDir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  const registered = registerE2eCleanupWorkspace(workspaceDir);
  if (!registered) {
    fs.rmSync(workspaceDir, { recursive: true, force: true });
    throw new Error("E2E workspace cleanup registration unavailable");
  }
  fs.mkdirSync(path.join(workspaceDir, "raw"));
  const alice = buildSpeechSamples(
    190,
    [
      [1, 7],
      [14, 20],
    ],
    190,
  );
  const bobSolo = buildSpeechSamples(
    310,
    [
      [7.5, 13.5],
      [20.5, 25.5],
    ],
    310,
  );
  const bobTrackAudio = opts.combined ? mixSamples(alice, bobSolo) : bobSolo;
  fs.writeFileSync(
    path.join(workspaceDir, "raw", "alice.wav"),
    encodeWav(alice),
  );
  fs.writeFileSync(
    path.join(workspaceDir, "raw", "bob.wav"),
    encodeWav(bobTrackAudio),
  );
  const bobSoloPath = path.join(workspaceDir, "raw", "bob-solo.wav");
  fs.writeFileSync(bobSoloPath, encodeWav(bobSolo));

  const template = JSON.parse(
    fs.readFileSync(
      new URL("./fixtures/script-recording-identity.sharecut", import.meta.url),
      "utf8",
    ),
  );
  const makeTrack = (id: string, label: string, audioRel: string) => ({
    id,
    label,
    role: "dialogue",
    speaker: label,
    media: {
      path: audioRel,
      duration_sec: DURATION_SEC,
      sample_rate: SAMPLE_RATE,
      channels: 1,
    },
    room_tone: null,
    room_tone_origin: null,
    gate_fill: null,
    gain_db: 0.0,
    balance_basis: null,
    fader_db: 0.0,
    muted: false,
    transcript_gate: false,
    transcript_gate_scope: null,
    proxy: null,
    timeline_empty: false,
  });
  template.meta.name = opts.combined
    ? "Combined Call QA"
    : "Independent Call QA";
  template.meta.workspace_dir = workspaceDir;
  template.sources = [
    {
      id: "alice_src",
      path: "raw/alice.wav",
      speaker: "Alice",
      label: "Alice",
      offset_sec: 0.0,
      duration_sec: DURATION_SEC,
      sample_rate: SAMPLE_RATE,
      channels: 1,
      clipping_regions: [],
      clipping_truncated: false,
    },
    {
      id: "bob_src",
      path: "raw/bob.wav",
      speaker: "Bob",
      label: "Bob",
      offset_sec: 0.0,
      duration_sec: DURATION_SEC,
      sample_rate: SAMPLE_RATE,
      channels: 1,
      clipping_regions: [],
      clipping_truncated: false,
    },
  ];
  template.timeline.duration_sec = DURATION_SEC;
  template.timeline.tracks = [
    makeTrack("alice", "Alice", "raw/alice.wav"),
    makeTrack("bob", "Bob", "raw/bob.wav"),
  ];
  template.timeline.clips = [
    {
      id: "c-alice",
      track_id: "alice",
      source_id: "alice_src",
      source_start: 0.0,
      source_end: DURATION_SEC,
      timeline_start: 0.0,
      fade_in_ms: 0,
      fade_out_ms: 0,
      join_in_mode: "fade",
      mute_regions: [],
    },
    {
      id: "c-bob",
      track_id: "bob",
      source_id: "bob_src",
      source_start: 0.0,
      source_end: DURATION_SEC,
      timeline_start: 0.0,
      fade_in_ms: 0,
      fade_out_ms: 0,
      join_in_mode: "fade",
      mute_regions: [],
    },
  ];
  template.transcripts.per_track = [];

  const projectPath = path.join(workspaceDir, "episode.sharecut");
  fs.writeFileSync(projectPath, `${JSON.stringify(template, null, 2)}\n`);
  return { projectPath, bobSoloPath, workspaceDir };
}

test("Prepare topology card stays hidden on independent tracks, surfaces combined recordings with preview and Replace", async ({
  page,
}) => {
  const clean = writeSyntheticProject("sharecut-e2e-topo-clean-", {
    combined: false,
  });
  await switchE2eProject(clean.projectPath);
  const cleanTopology = page.waitForResponse(
    (res) =>
      res.url().includes("/api/project/topology") && res.status() === 200,
  );
  await openProject(page, clean.projectPath, { stage: "prepare" });
  await cleanTopology;
  await expect(page.locator("[data-topology-cards]")).toHaveCount(0);

  await page.goto("about:blank");
  const combined = writeSyntheticProject("sharecut-e2e-topo-comb-", {
    combined: true,
  });
  await switchE2eProject(combined.projectPath);
  await openProject(page, combined.projectPath, { stage: "prepare" });

  const cards = page.locator("[data-topology-cards]");
  await expect(cards).toBeVisible({ timeout: 20_000 });
  await expect(
    cards.getByRole("heading", { name: "Combined recording" }),
  ).toBeVisible();
  await expect(cards).toContainText("Bob");
  await expect(cards).toContainText("Alice");

  await expectPageAxeClean(page);

  // Decision preview toggles playback cleanly.
  const listenBtn = cards.getByRole("button", { name: "Listen" });
  await listenBtn.click();
  const stopBtn = cards.getByRole("button", { name: "Stop" });
  await expect(stopBtn).toBeVisible();
  await stopBtn.click();
  await expect(listenBtn).toBeVisible();

  // Replace with solo file swaps Bob's track media and clears the finding.
  const afterReplaceTopology = page.waitForResponse(
    (res) =>
      res.url().includes("/api/project/topology") && res.status() === 200,
  );
  const [chooser] = await Promise.all([
    page.waitForEvent("filechooser"),
    cards.getByRole("button", { name: "Replace with solo file" }).click(),
  ]);
  await chooser.setFiles(combined.bobSoloPath);
  await afterReplaceTopology;
  await expect(page.locator("[data-topology-cards]")).toHaveCount(0, {
    timeout: 20_000,
  });
});

test("Extract bleed runs from Commands palette cleanly on mixed tracks", async ({
  page,
}) => {
  const combined = writeSyntheticProject("sharecut-e2e-topo-extract-", {
    combined: true,
  });
  await switchE2eProject(combined.projectPath);
  await openProject(page, combined.projectPath, { stage: "prepare" });

  await expect(
    page.locator("[data-topology-cards]").getByRole("heading", {
      name: "Combined recording",
    }),
  ).toBeVisible({ timeout: 20_000 });

  const menu = await openProjectMenu(page);
  await menu.getByRole("menuitem", { name: /Commands and shortcuts/i }).click();
  const palette = page.getByRole("dialog", { name: /Commands and shortcuts/i });
  await expect(palette).toBeVisible();
  await palette
    .getByRole("combobox", { name: "Search commands" })
    .fill("Extract bleed");
  const afterExtractTopology = page.waitForResponse(
    (res) =>
      res.url().includes("/api/project/topology") && res.status() === 200,
  );
  await palette
    .getByRole("option", { name: /Extract bleed from mixed tracks/i })
    .click();

  await expect(
    page.getByRole("region", { name: "Status messages" }),
  ).toContainText(/Separated bleed from mixed tracks\./, { timeout: 30_000 });
  await afterExtractTopology;
  await expect(page.locator("[data-topology-cards]")).toHaveCount(0, {
    timeout: 20_000,
  });

  // Undo restores the track to its un-extracted state and brings back the finding.
  await page.getByRole("button", { name: /^Undo/ }).first().click();
  await expect(
    page.locator("[data-topology-cards]").getByRole("heading", {
      name: "Combined recording",
    }),
  ).toBeVisible({ timeout: 20_000 });
});
