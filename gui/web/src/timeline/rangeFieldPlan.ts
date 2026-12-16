import { timelineEndSec } from "../edit/pickupTarget";
import {
  clampSpan,
  resolveSelectionRange,
  resolveTranscriptLaneTarget,
} from "../edit/rangeSelection";
import { isRangeSelection } from "../state/selection";
import type { DawStore, RangeDraft } from "../state/types";
import { useDaw } from "../state/useDaw";
import type { ProjectView, Selection } from "../types/project";

/** A picked track can be removed before adoption, so only tracks still in the project count. */
export function chosenScope(
  project: { tracks: readonly { id: string }[] },
  chosen: readonly string[] | null,
): readonly string[] {
  if (!chosen) return [];
  const live = new Set(project.tracks.map((track) => track.id));
  return chosen.filter((id) => live.has(id));
}

export type RangeFieldInputs = {
  project: ProjectView | null;
  selection: Selection;
  rangeArmed: boolean;
  rangeBusy: boolean;
  sessionRegion: DawStore["sessionRegion"];
  rangeDraft: RangeDraft | null;
  agentRangeScope: readonly string[] | null;
};

export type RangeFieldFlags = {
  sheet?: boolean;
  always?: boolean;
  showNumeric?: boolean;
};

export function planRangeFields(
  state: RangeFieldInputs,
  { sheet = false, always = false, showNumeric = true }: RangeFieldFlags = {},
) {
  const { project, selection, rangeArmed, rangeDraft, sessionRegion } = state;
  const rawRange = project
    ? resolveSelectionRange(project, selection)
    : { targets: [], reason: null };
  const resolution =
    project &&
    selection?.kind === "transcriptRange" &&
    rawRange.targets.length === 0 &&
    resolveTranscriptLaneTarget(project, selection)
      ? {
          ...rawRange,
          reason: "Select a range with a duration to use range actions.",
        }
      : rawRange;
  const target =
    resolution.targets.length === 1 ? resolution.targets[0]! : null;
  if (
    !project ||
    (!rangeArmed &&
      !target &&
      selection?.kind !== "transcriptRange" &&
      !sessionRegion)
  ) {
    return { show: false as const };
  }
  const chooser = resolution.targets.length > 1;
  const timelineEnd = timelineEndSec(project);
  const drafting =
    rangeArmed && rangeDraft != null && !isRangeSelection(selection);
  const draftSpan = drafting ? clampSpan(rangeDraft, timelineEnd) : null;
  const span = target
    ? { start: target.intervals[0]!.start, end: target.intervals.at(-1)!.end }
    : draftSpan;
  const single = target ? target.intervals.length === 1 : span !== null;
  const inSec = span?.start ?? 0;
  const outSec = span?.end ?? 0;
  const scope =
    target?.track_ids ??
    (drafting && rangeDraft
      ? chosenScope(project, rangeDraft.trackIds)
      : chosenScope(project, state.agentRangeScope));
  const editable = showNumeric && span !== null && (always || drafting);
  const agent = Boolean(
    showNumeric && sessionRegion && (rangeArmed || !target),
  );
  const unresolved = Boolean(
    !state.rangeBusy &&
      selection?.kind === "transcriptRange" &&
      !target &&
      resolution.reason &&
      resolution.targets.length === 0,
  );
  const show = Boolean(
    chooser || editable || agent || unresolved || (sheet && state.rangeBusy),
  );
  if (!show) return { show: false as const };
  return {
    show: true as const,
    project,
    selection,
    sessionRegion,
    rangeDraft,
    resolution,
    target,
    chooser,
    timelineEnd,
    drafting,
    draftSpan,
    single,
    inSec,
    outSec,
    scope,
    editable,
    agent,
    unresolved,
  };
}

/** True when ``RangeFields`` will render controls rather than ``null``. */
export function useRangeFieldsVisible(
  flags: RangeFieldFlags = {},
  selectionOverride?: Selection,
): boolean {
  const { sheet = false, always = false, showNumeric = true } = flags;
  const state = useDaw((s) => ({
    project: s.project,
    selection:
      selectionOverride !== undefined ? selectionOverride : s.selection,
    rangeArmed: s.rangeArmed,
    rangeBusy: s.rangeBusy,
    sessionRegion: s.sessionRegion,
    rangeDraft: s.rangeDraft,
    agentRangeScope: s.agentRangeScope,
  }));
  return planRangeFields(state, { sheet, always, showNumeric }).show;
}
