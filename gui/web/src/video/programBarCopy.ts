import type { ProgramShotView, ProgramView } from "../types/project.generated";
import { formatTimeShort } from "../utils/time";
import { cameraName } from "./programEpisodeState";
import { explainShotAngle, shotReason } from "./programSwitchState";

const plural = (n: number, one: string, many: string) =>
  `${String(n)} ${n === 1 ? one : many}`;

export function reviewLine(
  video: Pick<ProgramView, "cameras">,
  shot: ProgramShotView,
  position: { readonly index: number; readonly total: number } | null,
  speakerName: string | null,
): string {
  const at = video.cameras.findIndex((cam) => cam.id === shot.cam);
  const label = video.cameras[at]?.label.trim() || `Camera ${String(at + 1)}`;
  const camera =
    speakerName && speakerName !== label ? `${label} (${speakerName})` : label;
  const why = explainShotAngle(shotReason(shot)).title;
  const place = position
    ? `Switch ${String(position.index + 1)} of ${String(position.total)}`
    : "Switch";
  return [place, formatTimeShort(shot.start), camera, why].join(" · ");
}

const HELD = {
  pin: "pinned",
  reviewed: "reviewed",
  comment: "held by a comment",
} as const;

export function cameraNameOf(
  video: Pick<ProgramView, "cameras">,
  cameraId: string | null,
): string {
  const at = video.cameras.findIndex((cam) => cam.id === cameraId);
  const camera = video.cameras[at];
  return camera ? cameraName(camera, at) : "No camera";
}

export function shotName(
  video: Pick<ProgramView, "cameras">,
  shot: ProgramShotView,
): string {
  const others = shot.also.length;
  const camera = cameraNameOf(video, shot.cam);
  return [
    others > 0
      ? `${camera} and ${plural(others, "more camera", "more cameras")}`
      : camera,
    `${formatTimeShort(shot.start)} to ${formatTimeShort(shot.end)}`,
    ...(shot.locked_by ? [HELD[shot.locked_by]] : []),
  ].join(", ");
}

export function summaryText(total: number): string {
  return `Director made ${plural(total, "switch", "switches")}`;
}

export function directorStateText(
  video: Pick<ProgramView, "mode" | "shots">,
): string {
  const pinned = video.shots.filter((shot) => shot.source === "pinned").length;
  const base = video.mode === "auto" ? "Director on" : "Director off";
  if (pinned > 0) {
    return `${base} · ${plural(pinned, "pinned shot", "pinned shots")}`;
  }
  return video.mode === "auto" ? `${base} · no switches yet` : base;
}
