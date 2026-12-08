import type { ReviewRole } from "./roles.generated";

export const STAGE_IDS = [
  "record",
  "prepare",
  "edit",
  "review",
  "deliver",
] as const;

export type StageId = (typeof STAGE_IDS)[number];

/** Review is the Queue alone; comments are queue items for every role. */
export const REVIEW_SECTIONS = ["queue"] as const;

export type ReviewSection = (typeof REVIEW_SECTIONS)[number];

/** Phone Edit shows the lanes or the Script, never both. */
export type EditSurface = "lanes" | "text";

export const STAGE_SHEETS = ["history", "mix", "tools", "invite"] as const;

export type StageSheet = (typeof STAGE_SHEETS)[number];

/** The Invite sheet's groups, in order. */
export type InviteGroup = "review" | "record" | "listen";

/** What a stage remembers while another stage is up. */
export type StageView = {
  zoomPxPerSec: number;
  scrollLeft: number;
  userZoomed: boolean;
  /** Scroll offsets of a stage's panes, by pane key. */
  panelScroll: Record<string, number>;
};

export type StageRole = "host" | ReviewRole;

/** The Deliver outputs, in rail order. */
export const OUTPUT_IDS = [
  "episode",
  "chapters",
  "listen",
  "feed",
  "clips",
] as const;

export type OutputId = (typeof OUTPUT_IDS)[number];

/** Deliver's view state for the open project: memory only, never synced. */
export type DeliverView = {
  open: OutputId | null;
  openedBy: "person" | "default" | null;
  expanded: { transcript: boolean; daw: boolean };
  /** Null until the person toggles Readiness; then their choice wins. */
  readinessOpen: boolean | null;
  /** Bumped to ask the wide layout to focus the bench heading. */
  benchFocus: number;
  /** Bumped to ask the wide layout to focus the open output's row. */
  rowFocus: number;
};
