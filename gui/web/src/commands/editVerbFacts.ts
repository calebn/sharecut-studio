import { getClipboard } from "../edit/clipboard";
import {
  type EditFacts,
  type EditRole,
  editFacts,
} from "../edit/editSelection";
import { makeRangeTarget, rangeIsCurrent } from "../edit/rangeSelection";
import { type Seam, seamById } from "../edit/seam";
import { tappedWordOf } from "../edit/tappedWord";
import { canManageProjects, rangeEditMode } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { selectedClipIdsOf } from "../state/selection";
import type { ProjectView, Selection } from "../types/project";
import { speakerLaneMoveTarget } from "../utils/speakerSplit";
import { COMMANDS } from "./catalog";
import { buildCommandContext, evaluateWhen } from "./context";
import { REMOVE_ONE_TRACK } from "./projectMedia";
import type { ExecuteResult } from "./types";

export type VerbArg = string | undefined;
export type DawState = ReturnType<typeof useDawStore.getState>;

export const OK: ExecuteResult = { status: "ok" };
export const HEAR_PAD_SEC = 1;
export const MARKER_HEAR_SEC = 3;
export const SMOOTH_ONE_TRACK = "Select one track to smooth its joins";
export const LEVEL_ONE_TRACK = "Select one track to set its level";
export const SAVING_SHOT = "Saving…";
export const RESTORE_IGNORED_LABEL = "Restore ignored words";
export const SPEAKER_HOST_ONLY =
  "Only the host can move a reply between speaker tracks";
export const STALE_RANGE = "Selected audio changed. Select the range again.";

export function disabled(reason: string): ExecuteResult {
  return { status: "disabled", reason };
}

function editRoleOf(
  s: Pick<DawState, "projectPath" | "shareCapabilities" | "frozenReview">,
): EditRole {
  if (canManageProjects(s.projectPath)) return "host";
  return rangeEditMode(s.projectPath, s.shareCapabilities, s.frozenReview) ===
    "none"
    ? "readOnly"
    : "editor";
}

export function editFactsOf(
  s: Pick<
    DawState,
    | "selection"
    | "project"
    | "projectPath"
    | "shareCapabilities"
    | "frozenReview"
    | "tappedWord"
  >,
): EditFacts | null {
  if (!s.project) return null;
  return editFacts(s.selection, s.project, {
    role: editRoleOf(s),
    clipboardHasAudio: getClipboard() != null,
    tappedWord: tappedWordOf(s) !== null,
    canApply:
      rangeEditMode(s.projectPath, s.shareCapabilities, s.frozenReview) ===
      "edit",
  });
}

export function currentEditFacts(
  s: DawState = useDawStore.getState(),
): EditFacts | null {
  return editFactsOf(s);
}

export function currentSeam(): Seam | null {
  const { project, selection } = useDawStore.getState();
  return project && selection?.kind === "seam"
    ? seamById(project, selection.id)
    : null;
}

export function selectedPendingId(
  s: Pick<DawState, "selection">,
): string | null {
  return s.selection?.kind === "pending" ? s.selection.id : null;
}

export async function withFacts(
  run: (facts: EditFacts) => Promise<ExecuteResult> | ExecuteResult,
): Promise<ExecuteResult> {
  const facts = currentEditFacts();
  if (!facts) return disabled("No project loaded");
  return run(facts);
}

export function singleClipTarget(project: ProjectView, selection: Selection) {
  const ids = selectedClipIdsOf(selection);
  if (ids.length !== 1) return null;
  const clip = Object.values(project.clips.tracks)
    .flat()
    .find((entry) => entry.id === ids[0]);
  return clip
    ? makeRangeTarget(
        project,
        [{ start: clip.timeline_start, end: clip.timeline_end }],
        [clip.track_id],
      )
    : null;
}

export function splitPlan(
  facts: EditFacts,
  selection: Selection,
  project: ProjectView,
  playheadSec: number,
): { atTime: number; extraAtTimes: number[]; trackIds?: string[] } | string {
  if (facts.kind === "words" || facts.kind === "range") {
    if (!facts.span) return "This selection has no place on the timeline";
    const trackIds = [...facts.span.trackIds];
    const edges = [facts.span.start, facts.span.end];
    return {
      atTime: edges[0]!,
      extraAtTimes: edges[1]! > edges[0]! ? [edges[1]!] : [],
      ...(trackIds.length ? { trackIds } : {}),
    };
  }
  if (facts.kind === "clip") {
    const ids = new Set(selectedClipIdsOf(selection));
    const clips = Object.values(project.clips.tracks)
      .flat()
      .filter((clip) => ids.has(clip.id));
    const inside = clips.filter(
      (clip) =>
        playheadSec > clip.timeline_start && playheadSec < clip.timeline_end,
    );
    if (!inside.length) return "Move the playhead onto the clip to split it";
    return {
      atTime: playheadSec,
      extraAtTimes: [],
      trackIds: [...new Set(inside.map((clip) => clip.track_id))],
    };
  }
  return { atTime: playheadSec, extraAtTimes: [] };
}

export function trackRemoveReason(facts: EditFacts): string | null {
  const def = COMMANDS["track.remove"];
  if (!def) return null;
  const gate = evaluateWhen(def.when, buildCommandContext());
  if (!gate.ok) return gate.reason;
  return facts.count > 1 ? REMOVE_ONE_TRACK : null;
}

export function moveTrackReason(up: boolean): string | null {
  const commandId = up ? "track.moveUp" : "track.moveDown";
  const def = COMMANDS[commandId];
  const gate = def
    ? evaluateWhen(def.when, buildCommandContext())
    : { ok: false as const, reason: `Unknown command: ${commandId}` };
  if (gate.ok) return null;
  if (gate.reason === "Already at top") return "This track is already first.";
  if (gate.reason === "Already at bottom") return "This track is already last.";
  return gate.reason;
}

export function moveToSpeakerReason(
  project: ProjectView,
  target: ReturnType<typeof speakerLaneMoveTarget>,
  rangeTarget: Parameters<typeof rangeIsCurrent>[1] | null,
  s: Pick<DawState, "projectPath" | "rangeBusy" | "joinMutationInFlight">,
  busyReason: string,
): string | null {
  if (!target) return null;
  if (rangeTarget && !rangeIsCurrent(project, rangeTarget)) return STALE_RANGE;
  if (!canManageProjects(s.projectPath)) return SPEAKER_HOST_ONLY;
  if (s.rangeBusy || s.joinMutationInFlight) return busyReason;
  return null;
}
