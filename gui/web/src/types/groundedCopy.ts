/** Wire shapes for transcript-grounded show-note bullets and approved-clip copy (#4459). */

import type { Served } from "./feedView";

export type GroundingIssueKind =
  | "unsupported_name"
  | "unsupported_number"
  | "unsupported_claim"
  | "timestamp_out_of_range"
  | "missing_evidence";

export type BulletKind = "bullet" | "link_callout";
export type ProposalStatus = "pending" | "accepted" | "rejected";

export type GroundingIssue = {
  kind: GroundingIssueKind;
  token: string;
  message: string;
};

export type ShowNoteBulletProposal = {
  id: string;
  kind: BulletKind;
  at_sec: number;
  clock: string;
  text: string;
  source_quote: string | null;
  status: ProposalStatus;
  grounding_issues: readonly GroundingIssue[];
  grounded: boolean;
  created_at: string;
  decided_at: string | null;
  author: string;
  /** The passage it is about was cut, so it is not in the show notes. */
  removed: boolean;
};

export type ClipCopyProposal = {
  id: string;
  clip_id: string;
  title: string;
  post: string;
  start_sec: number;
  end_sec: number;
  clock: string;
  status: ProposalStatus;
  grounding_issues: readonly GroundingIssue[];
  grounded: boolean;
  created_at: string;
  decided_at: string | null;
  author: string;
};

export type LinkCalloutHit = {
  at_sec: number;
  end_sec: number;
  clock: string;
  speaker: string;
  excerpt: string;
  matched_phrase: string;
};

export type ApprovedClipSummary = {
  id: string;
  start_sec: number;
  end_sec: number;
  clock: string;
  title_suggestion: string | null;
  speaker: string | null;
};

export type GroundedCopyList = {
  show_notes: readonly ShowNoteBulletProposal[];
  clip_copy: readonly ClipCopyProposal[];
  link_callouts_detected: readonly LinkCalloutHit[];
  approved_clips: readonly ApprovedClipSummary[];
  notes_pinned: boolean;
  intro_pinned: boolean;
};

export type GroundedCopyDecideSummary = {
  accepted_ids: readonly string[];
  rejected_ids: readonly string[];
  notes_pinned: boolean;
  intro_pinned: boolean;
  feed_notes_html: string;
};

export type GroundedCopyDecideResponse = {
  decision: GroundedCopyDecideSummary;
  groundedCopy: GroundedCopyList;
  feed: Served;
};

export type GroundedCopyCheckResponse = {
  checked: {
    show_notes: readonly ShowNoteBulletProposal[];
    clip_copy: readonly ClipCopyProposal[];
    ungrounded_count: number;
  };
  groundedCopy: GroundedCopyList;
};
