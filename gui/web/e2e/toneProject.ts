import fs from "node:fs";
import path from "node:path";
import { createScriptRecordingIdentityProject } from "./scriptRecordingIdentityProject";
import { toneWav } from "./toneWav";

export const TONE_PROJECT_SEC = 10;

export function createToneProject(prefix: string) {
  const created = createScriptRecordingIdentityProject(prefix);
  const project = JSON.parse(fs.readFileSync(created.projectPath, "utf8"));
  project.timeline.clips = [
    {
      id: "tone",
      track_id: "host",
      source_id: "primary",
      source_start: 0,
      source_end: TONE_PROJECT_SEC,
      timeline_start: 0,
      fade_in_ms: 0,
      fade_out_ms: 0,
      join_in_mode: "fade",
      mute_regions: [],
    },
  ];
  project.timeline.duration_sec = TONE_PROJECT_SEC;
  fs.writeFileSync(created.projectPath, JSON.stringify(project));
  fs.writeFileSync(
    path.join(created.workspaceDir, "raw", "primary.wav"),
    toneWav(TONE_PROJECT_SEC),
  );
  return created;
}
