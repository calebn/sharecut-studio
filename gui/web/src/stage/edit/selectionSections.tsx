import type { InspectorSection } from "../../system/InspectorSheet";
import { useRangeFieldsVisible } from "../../timeline/rangeFieldPlan";
import type { Selection } from "../../types/project";
import { useAppliedMuteSections } from "./appliedMuteSections";
import { useBleedSections } from "./bleedSections";
import { useChapterSections } from "./chapterSections";
import { useClipSections } from "./clipSections";
import { useCommentSections } from "./commentSections";
import { useOverlaySections } from "./overlaySections";
import { usePendingSections } from "./pendingSections";
import { rangeSection } from "./rangeSection";
import { useSeamSections } from "./seamSections";
import { useShotSections } from "./shotSections";
import { useSocialSections } from "./socialSections";
import { useTrackSections } from "./trackSections";
import { useWordSections } from "./wordSections";

export function useSelectionSections(
  selection: Selection,
  rangeActionsInSheet = false,
  barShown = false,
): readonly InspectorSection[] | null {
  const showRange = useRangeFieldsVisible({ sheet: true }, selection);
  const word = useWordSections(selection);
  const seam = useSeamSections(selection);
  const appliedMute = useAppliedMuteSections(selection);
  const bleed = useBleedSections(selection);
  const clip = useClipSections(selection);
  const comment = useCommentSections(selection);
  const pending = usePendingSections(selection, barShown);
  const track = useTrackSections(selection);
  const chapter = useChapterSections(selection);
  const social = useSocialSections(selection);
  const shot = useShotSections(selection);
  const overlay = useOverlaySections(selection);
  if (word) return word;
  const rest =
    seam ??
    appliedMute ??
    bleed ??
    clip ??
    comment ??
    pending ??
    track ??
    chapter ??
    social ??
    shot ??
    overlay;
  if (!rest) return null;
  return rangeActionsInSheet && showRange ? [rangeSection, ...rest] : rest;
}
