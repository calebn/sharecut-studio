import {
  canApplyPass12,
  canEditEnvelopes,
  canRetimePendingEdit,
} from "../shareMode";
import type { DawState } from "../state/types";
import type { ProjectView } from "../types/project";
import { isPendingProposalOp } from "../utils/edits";
import type { NudgeField } from "./nudge";

type Access = Pick<
  DawState,
  | "projectPath"
  | "guestMode"
  | "shareCapabilities"
  | "shareAuthor"
  | "frozenReview"
  | "joinMutationInFlight"
>;

export function mayNudge(s: Access, project: ProjectView, field: NudgeField) {
  switch (field.kind) {
    case "fade":
    case "trim":
      return (
        canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities) &&
        !s.joinMutationInFlight
      );
    case "pending": {
      const edit = project.pending_edits.find((e) => e.id === field.editId);
      return (
        edit != null &&
        !edit.exact_range &&
        edit.type !== "split" &&
        edit.timebase !== "timeline" &&
        !isPendingProposalOp(edit.type) &&
        canRetimePendingEdit(
          s.projectPath,
          s.shareCapabilities,
          s.shareAuthor,
          edit.author,
          s.frozenReview,
        )
      );
    }
    case "envelope-time":
    case "envelope-level":
      return canEditEnvelopes(s.projectPath, s.guestMode, s.shareCapabilities);
  }
}
