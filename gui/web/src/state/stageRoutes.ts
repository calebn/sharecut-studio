import type { PresenceMobileMode, PresenceTab } from "../types/session";
import {
  type EditSurface,
  type ReviewSection,
  STAGE_IDS,
  type StageId,
  type StageRole,
  type StageSheet,
} from "../types/stage";
import { canEditStage, isHostRole } from "../utils/can";
import type { ShellBreakpoint } from "./types";

/** No capability gates stage access, so it stays a role table; `can.test.ts` pins edit membership to the generated table, review and deliver are not pinned. */
const STAGES_BY_ROLE: Readonly<Record<StageRole, readonly StageId[]>> = {
  host: STAGE_IDS,
  editor: ["edit", "review", "deliver"],
  commenter: ["review"],
  viewer: ["review"],
};

/** Stages a person may open: the host all five, a guest only what their link allows. */
export function stagesForRole(role: StageRole): readonly StageId[] {
  return STAGES_BY_ROLE[role];
}

/** The role a share link's mode gives; no mode is the host. */
export function stageRoleOf(guestMode: string | null): StageRole {
  switch (guestMode) {
    case null:
      return "host";
    case "edit":
      return "editor";
    case "comment":
      return "commenter";
    default:
      return "viewer";
  }
}

/** The phone Listen layout (the dock under a Script) hosts Review: a Viewer or Commenter on the phone shell or a handheld phone held sideways. */
export function listensOn(
  shell: ShellBreakpoint,
  role: StageRole,
  handheld: boolean,
): boolean {
  return (
    (shell === "phone" || handheld) && !isHostRole(role) && !canEditStage(role)
  );
}

export function usesListenLayout(
  shell: ShellBreakpoint,
  guestMode: string | null,
  handheld: boolean,
): boolean {
  return listensOn(shell, stageRoleOf(guestMode), handheld);
}

export type LandingInput = {
  role: StageRole;
  trackCount: number;
  /** A pipeline or agent job is running. */
  jobBusy: boolean;
  pendingReviewCount: number;
  lastStage: StageId | null;
};

/**
 * The stage a project opens on (open-questions Q2): a guest by role, then the
 * stage the host needs next (Prepare while there is nothing to edit or a job
 * runs, Review while anything is undecided), then the stage last used, then Edit.
 */
export function landingStage(input: LandingInput): StageId {
  const allowed = stagesForRole(input.role);
  if (canEditStage(input.role)) return "edit";
  const [onlyAllowed] = allowed;
  if (allowed.length === 1 && onlyAllowed !== undefined) return onlyAllowed;
  if (input.trackCount === 0 || input.jobBusy) return "prepare";
  if (input.pendingReviewCount > 0) return "review";
  if (input.lastStage && allowed.includes(input.lastStage)) {
    return input.lastStage;
  }
  return "edit";
}

export type StageTarget = {
  stage: StageId;
  section?: ReviewSection;
  sheet?: StageSheet;
};

/** Wire `tab` values and where they land in the stage shell. */
export const STAGE_FOR_TAB: Record<PresenceTab, StageTarget> = {
  transcript: { stage: "edit" },
  history: { stage: "edit", sheet: "history" },
  impact: { stage: "review", section: "queue" },
  // Older clients in a follow session still send `tighten`; it lands on Queue.
  tighten: { stage: "review", section: "queue" },
  // What a guest publishes for its Queue; comments are queue items for every role.
  comments: { stage: "review", section: "queue" },
  pipeline: { stage: "prepare" },
};

/** The wire `tab` for a stage; Record and Deliver have none. The server validates it (`commands.py:150`), so the Queue is `impact` on the wire. */
export function tabForStage(
  stage: StageId,
  reviewTab: "impact" | "comments" = "impact",
): PresenceTab | null {
  switch (stage) {
    case "edit":
      return "transcript";
    case "prepare":
      return "pipeline";
    case "review":
      return reviewTab;
    default:
      return null;
  }
}

/** The wire `mobile_mode`, kept so older clients still follow. */
export function mobileModeForStage(
  stage: StageId,
  editSurface: EditSurface,
): PresenceMobileMode {
  switch (stage) {
    case "edit":
      return editSurface === "text" ? "text" : "timeline";
    case "review":
      return "listen";
    default:
      return "more";
  }
}
