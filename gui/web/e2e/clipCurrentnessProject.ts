import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { registerE2eCleanupWorkspace } from "./cleanupManifest";
import { relocateWorkspaceDir } from "./liveProject";
import { silenceWav } from "./shareableProject";

export const CLIP_EXPORTS = [
  { id: "clips/old_c1.wav", name: "old_c1.wav", seconds: 0.1 },
  { id: "clips/current_c1.wav", name: "current_c1.wav", seconds: 0.2 },
] as const;

export const RECORDED_EXPORT = CLIP_EXPORTS[1];

function recordHeldAudio(workspaceDir: string) {
  const file = path.join(workspaceDir, "export", RECORDED_EXPORT.id);
  const savedAt = 1_700_000_000;
  fs.utimesSync(file, savedAt, savedAt);
  const hostRecording = createHash("sha256")
    .update('["host", "raw/host.wav"]')
    .digest("hex");
  fs.writeFileSync(
    path.join(workspaceDir, "artifacts/export_held_audio.json"),
    JSON.stringify({
      version: 1,
      files: {
        [RECORDED_EXPORT.id]: {
          stamp: [fs.statSync(file).size, savedAt * 1e9],
          heard: { [hostRecording]: [[0.05, 2.65]] },
        },
      },
    }),
  );
}

export function createClipCurrentnessProject(prefix: string) {
  const workspaceDir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  let registered = false;
  try {
    registered = registerE2eCleanupWorkspace(workspaceDir);
    if (!registered)
      throw new Error("E2E workspace cleanup registration unavailable");
    const projectPath = path.join(workspaceDir, "episode.sharecut");
    fs.copyFileSync(
      new URL("./fixtures/clip-currentness.sharecut", import.meta.url),
      projectPath,
    );
    relocateWorkspaceDir(projectPath, workspaceDir);
    for (const directory of ["raw", "artifacts", "export/clips"])
      fs.mkdirSync(path.join(workspaceDir, directory), { recursive: true });
    fs.writeFileSync(path.join(workspaceDir, "raw/host.wav"), silenceWav(8));
    fs.writeFileSync(
      path.join(workspaceDir, "artifacts/premix.wav"),
      silenceWav(8),
    );
    for (const file of CLIP_EXPORTS)
      fs.writeFileSync(
        path.join(workspaceDir, "export", file.id),
        silenceWav(file.seconds, 16000),
      );
    recordHeldAudio(workspaceDir);
    return { projectPath, workspaceDir };
  } catch (error) {
    if (!registered) fs.rmSync(workspaceDir, { recursive: true, force: true });
    throw error;
  }
}
