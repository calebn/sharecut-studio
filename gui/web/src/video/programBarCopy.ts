import type { ProgramShotView, ProgramView } from "../types/project.generated";
import { formatTimeShort } from "../utils/time";
import { explainShotAngle } from "./programSwitchState";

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
  const why = explainShotAngle(
    shot.reason?.trim()
      ? shot.reason
      : shot.source === "pinned"
        ? "manual_pin"
        : "director_choice",
  ).title;
  const place = position
    ? `Switch ${String(position.index + 1)} of ${String(position.total)}`
    : "Switch";
  return [place, formatTimeShort(shot.start), camera, why].join(" · ");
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
