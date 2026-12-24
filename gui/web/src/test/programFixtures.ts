import type {
  ProgramCameraView,
  ProgramShotView,
  ProgramView,
} from "../types/project.generated";
import { USUAL_VIDEO_COLORS } from "../video/videoColors";

export function programCamera(
  id: string,
  overrides: Partial<ProgramCameraView> = {},
): ProgramCameraView {
  return {
    id,
    label: id,
    follows_track_id: `track-${id}`,
    wide: false,
    synced: true,
    media_ids: [],
    synced_media_ids: [],
    framing_default: null,
    ...overrides,
  };
}

export function programShot(
  id: string,
  start: number,
  end: number,
  cam: string,
  overrides: Partial<ProgramShotView> = {},
): ProgramShotView {
  return {
    id,
    start,
    end,
    cam,
    also: [],
    layout: 1,
    source: "auto",
    reviewed: false,
    reason: null,
    locked_by: null,
    held_by_comment: null,
    framing: [],
    ...overrides,
  };
}

export function programView(overrides: Partial<ProgramView> = {}): ProgramView {
  const shots = overrides.shots ?? [];
  return {
    mode: "manual",
    director: {},
    switch_count: shots.filter((shot) => shot.source === "auto").length,
    summary: "",
    cameras: [programCamera("camA"), programCamera("camB")],
    shots,
    unreviewed_ids: shots
      .filter((s) => s.source === "auto" && !s.reviewed)
      .map((s) => s.id),
    captions: { enabled: false, style_id: null, max_lines: 2 },
    colors: USUAL_VIDEO_COLORS,
    font: "inter",
    outputs: [],
    ...overrides,
  };
}
