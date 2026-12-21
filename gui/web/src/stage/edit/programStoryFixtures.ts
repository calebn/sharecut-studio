import {
  emptyProgramSession,
  type ProgramSession,
} from "../../state/programSessionSlice";
import { episode, MIRA, TOMAS } from "../../test/episodeFixture";
import {
  programCamera,
  programShot,
  programView,
} from "../../test/programFixtures";
import type { ProjectView } from "../../types/project";
import type { ProgramView } from "../../types/project.generated";

export const STORY_PATH = "/episodes/after-hours/episode.sharecut";

const CAMERAS = [
  programCamera("cam-1", {
    label: "Cam 1",
    wide: true,
    follows_track_id: MIRA,
  }),
  programCamera("cam-2", { label: "Cam 2", follows_track_id: TOMAS }),
];

export const DIRECTED = programView({
  mode: "auto",
  cameras: CAMERAS,
  shots: [
    programShot("shot-1", 0, 8, "cam-1", { reason: "default_wide" }),
    programShot("shot-2", 8, 20, "cam-2", { reason: "active_speaker" }),
    programShot("shot-3", 20, 31, "cam-1", { reason: "cut_lead" }),
  ],
});

export const FRESH = programView({ mode: "manual", cameras: CAMERAS });

export const REVIEWED = programView({
  mode: "auto",
  cameras: CAMERAS,
  shots: DIRECTED.shots.map((shot) => ({ ...shot, reviewed: true })),
});

export const PINNED_ONLY = programView({
  mode: "manual",
  cameras: CAMERAS,
  shots: [programShot("shot-1", 0, 8, "cam-2", { source: "pinned" })],
});

export function withVideo(video: ProgramView): ProjectView {
  return { ...episode(), video };
}

export function sessionWith(patch: Partial<ProgramSession> = {}) {
  return { ...emptyProgramSession(STORY_PATH), ...patch };
}
