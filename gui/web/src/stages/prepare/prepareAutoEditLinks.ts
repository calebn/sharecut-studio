import {
  firstRestorableTrackAutoEditTrackId,
  primaryAutoEditSelection,
  primaryTrackAutoEditSelection,
} from "../../edit/trackAutoEdits";
import type { ProjectView } from "../../types/project";
import type { ReadyRowData } from "./ReadyList";

export {
  firstRestorableTrackAutoEditTrackId,
  primaryAutoEditSelection,
  primaryTrackAutoEditSelection,
};

/**
 * Enrich Prepare's completed "Clean and level" row with a link to inspect and
 * restore track-wide automatic edits in Edit when at least one restorable
 * record exists on a project track.
 */
export function enrichCleanRowWithAutoEditLink(
  rows: readonly ReadyRowData[],
  project: Pick<ProjectView, "applied_edits" | "tracks"> | null | undefined,
): ReadyRowData[] {
  const trackId = firstRestorableTrackAutoEditTrackId(project);
  if (!trackId) return [...rows];
  return rows.map((row) =>
    row.id === "clean" && row.state === "done" && !row.action
      ? {
          ...row,
          action: { label: "Inspect in Edit", run: "inspect-auto-edits" },
        }
      : row,
  );
}
