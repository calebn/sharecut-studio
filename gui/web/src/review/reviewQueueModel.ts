import type { OfflineConflict } from "../services/offlineQueue/offlineStore";
import {
  attentionRegionLabel,
  conflictAdvice,
} from "../stage/frame/attentionLabel";
import type { DecisionKind } from "../system/decisionKinds";
import { KIND_META } from "../system/decisionKinds";
import { hasCutsSaved } from "../system/seconds";
import { verbOf } from "../system/verbDisplay";
import type { VerbId } from "../system/verbs";
import { DocumentCommand } from "../types/documentCommands.generated";
import { TRANSCRIPT_REFINE_REFUSAL } from "../utils/apiError";
import { plural } from "../utils/format";
import { formatSpan } from "../utils/formatSpan";
import { type ConflictSuggestion, suggestionOf } from "./conflictRows";
import { unionSeconds } from "./rangeUnion";

export type ReviewResult = "applied" | "kept";

export type ReviewIntent = {
  ids: readonly string[];
  result: ReviewResult;
  waive?: { note?: string };
  /** The corrected text of an unsure word; same as its own text means Looks right. */
  text?: string;
  /** Sent by a group verb, which never cuts through unsure words. */
  group?: true;
  /** Replace anyway: a held pickup goes ahead over the speech it removes. */
  override?: true;
};

export type ReviewItem = {
  id: string;
  kind: DecisionKind;
  /** Seconds into the episode. */
  at: number;
  /** Seconds the item removes when applied. Zero for comments and checks. */
  savedSeconds: number;
  /** The timeline ranges it removes, so edits that cut the same moment on two tracks count once. */
  spans?: readonly (readonly [start: number, end: number])[];
  unsure?: boolean;
  /** A staged record session waiting to be placed: its verb is Insert or Replace. */
  pickup?: { kind: "insert" | "replace"; number: number };
  /** The server will not apply it yet. */
  blocked?: boolean;
  running?: boolean;
  /** Only the host can settle it, so a guest sees it held with no verb. */
  hostOnly?: boolean;
  suggested?: "cut" | "shorten" | "lower" | "leave";
  /** Why the cut needs a listen before it goes ahead; absent for a clean cut with no flags. Higher `rank` is riskier. */
  risk?: { rank: 1 | 2 | 3; reason: string };
  /** Whose audio the edit changes; absent for comments, checks and sessions. */
  speaker?: { id: string; label: string };
  /** The refine check: the only one that Cut anyway and the last unsure word resolve. */
  transcript?: boolean;
  result?: ReviewResult;
  /** A guest's own suggestion: it sits in the "Your suggestions" group, whatever its kind. */
  mine?: true;
  agent?: { slug: string; name: string };
};

export const YOUR_SUGGESTIONS = "Your suggestions";

export type ReviewFilter = "all" | "suggestions" | "comments" | "checks";

export type BulkAction = {
  verb: VerbId;
  ids: readonly string[];
  savedSeconds: number;
};

export type ReviewGroup = {
  kind: DecisionKind;
  label: string;
  items: readonly ReviewItem[];
  /** Null when the kind has no bulk verb or nothing in it may be bulk-applied. */
  bulk: BulkAction | null;
  /** Items in the group that stay for individual decisions (unsure, blocked). */
  held: number;
  byAgent?: readonly { slug: string; name: string; ids: readonly string[] }[];
};

function agentBatches(items: readonly ReviewItem[]): ReviewGroup["byAgent"] {
  const bySlug = new Map<
    string,
    { slug: string; name: string; ids: string[] }
  >();
  for (const { agent, id, running } of items) {
    if (agent && !running) {
      let batch = bySlug.get(agent.slug);
      if (!batch) {
        batch = { ...agent, ids: [] };
        bySlug.set(agent.slug, batch);
      }
      batch.ids.push(id);
    }
  }
  return bySlug.size === 0 ? undefined : [...bySlug.values()];
}

const kind = (
  group: string,
  filter: Exclude<ReviewFilter, "all">,
  gated = false,
  bulk = gated,
) => ({ group, filter, gated, bulk });

const QUEUE_KIND: Readonly<Record<DecisionKind, ReturnType<typeof kind>>> = {
  check: kind("Checks", "checks"),
  "unsure-word": kind("Unsure words", "checks"),
  comment: kind("Comments", "comments"),
  pickup: kind("Pickups", "suggestions"),
  proposal: kind("Proposals", "suggestions"),
  filler: kind("Fillers", "suggestions", true),
  pause: kind("Pauses", "suggestions", true),
  repeat: kind("Repeats", "suggestions", true),
  "false-start": kind("False starts", "suggestions", true),
  sound: kind("Sounds", "suggestions", true),
  suggestion: kind("Other suggestions", "suggestions", true, false),
};

const KIND_ORDER = Object.keys(QUEUE_KIND) as DecisionKind[];

export const holdsGateKind = (item: ReviewItem) => QUEUE_KIND[item.kind].gated;

const isLeave = (item: ReviewItem) =>
  item.suggested === "leave" && !item.pickup;

/** "Leave" for a leave suggestion: label only, the verb is still keep. */
export const itemVerbLabel = (item: ReviewItem): string | undefined =>
  isLeave(item) ? "Leave" : undefined;

export function itemVerb(item: ReviewItem): VerbId {
  if (item.pickup) return item.pickup.kind;
  switch (item.suggested) {
    case "cut":
    case "shorten":
    case "lower":
      return item.suggested;
    case "leave":
      return "keep";
    default:
      return KIND_META[item.kind].verb;
  }
}

/** The verb the items share, or Approve when they differ (cut with shorten). */
function groupVerbOf(items: readonly ReviewItem[]): VerbId {
  const first = items[0] && itemVerb(items[0]);
  return first && items.every((item) => itemVerb(item) === first)
    ? first
    : "approve";
}

const isDecided = (item: ReviewItem) => item.result !== undefined;

/** Items still waiting on a decision. */
export const undecidedOf = (items: readonly ReviewItem[]): number =>
  items.filter((item) => !isDecided(item)).length;

/**
 * Unsure words (a word decision), blocked cuts (the server refuses them) and
 * leave-alone items are never bulk-applied. Cut quality does not matter: harsh,
 * join-risk and listen-one-by-one items group like the rest, since edits are
 * non-destructive and can be fixed up afterwards.
 */
function bulkEligible(item: ReviewItem): boolean {
  return (
    QUEUE_KIND[item.kind].bulk &&
    !item.unsure &&
    !item.blocked &&
    !item.running &&
    itemVerb(item) !== "keep" &&
    itemVerb(item) !== "lower" &&
    !isDecided(item)
  );
}

const byTime = (a: ReviewItem, b: ReviewItem) =>
  a.at - b.at || a.id.localeCompare(b.id);

/** Riskiest first inside a group, then by time. */
const byRisk = (a: ReviewItem, b: ReviewItem) =>
  (b.risk?.rank ?? 0) - (a.risk?.rank ?? 0) || byTime(a, b);

/**
 * Overlapping cuts on two tracks remove one moment, so ranges are merged rather than summed.
 * An item with no usable range falls back to its own seconds.
 */
export function sumSaved(items: readonly ReviewItem[]): number {
  const ranges: (readonly [number, number])[] = [];
  let loose = 0;
  for (const item of items) {
    const usable = (item.spans ?? []).filter(
      ([start, end]) =>
        Number.isFinite(start) && Number.isFinite(end) && end > start,
    );
    if (usable.length) ranges.push(...usable);
    else if (Number.isFinite(item.savedSeconds)) loose += item.savedSeconds;
  }
  return loose + unionSeconds(ranges);
}

/** Groups of undecided items in queue order: kind order, then time. */
export function groupQueue(items: readonly ReviewItem[]): ReviewGroup[] {
  const yours: ReviewItem[] = [];
  const byKind = new Map<DecisionKind, ReviewItem[]>();
  for (const item of items) {
    if (isDecided(item)) continue;
    if (item.mine) {
      yours.push(item);
      continue;
    }
    let list = byKind.get(item.kind);
    if (!list) {
      list = [];
      byKind.set(item.kind, list);
    }
    list.push(item);
  }
  const groups = KIND_ORDER.flatMap((kind) => {
    const bucket = byKind.get(kind);
    if (!bucket || bucket.length === 0) return [];
    const inKind = bucket.sort(byRisk);
    const eligible = inKind.filter(bulkEligible);
    const eligibleSet = new Set(eligible);
    const byAgent = kind === "proposal" ? agentBatches(inKind) : undefined;
    return [
      {
        kind,
        label: QUEUE_KIND[kind].group,
        items: inKind,
        ...(byAgent ? { byAgent } : {}),
        held: QUEUE_KIND[kind].bulk
          ? inKind.filter(
              (i) =>
                !eligibleSet.has(i) &&
                !i.hostOnly &&
                !i.running &&
                itemVerb(i) !== "keep" &&
                itemVerb(i) !== "lower",
            ).length
          : 0,
        bulk:
          eligible.length === 0
            ? null
            : {
                verb: groupVerbOf(eligible),
                ids: eligible.map((item) => item.id),
                savedSeconds: sumSaved(eligible),
              },
      },
    ];
  });
  return yours.length === 0
    ? groups
    : [
        ...groups,
        {
          kind: "suggestion",
          label: YOUR_SUGGESTIONS,
          items: yours.sort(byTime),
          held: 0,
          bulk: null,
        },
      ];
}

/**
 * The one batch across every kind that needs no listen: eligible for a bulk verb,
 * no join risk, a clean cut and no flags. Null when there is none, or when every
 * eligible item is clean, since the group verbs then already cover it.
 */
export function lowRiskBulk(items: readonly ReviewItem[]): BulkAction | null {
  const eligible = items.filter(bulkEligible);
  const clean = eligible.filter((item) => !item.risk).sort(byTime);
  return clean.length === 0 || clean.length === eligible.length
    ? null
    : {
        verb: groupVerbOf(clean),
        ids: clean.map((item) => item.id),
        savedSeconds: sumSaved(clean),
      };
}

export function decidedItems(items: readonly ReviewItem[]): ReviewItem[] {
  return items.filter(isDecided).sort(byTime);
}

/** How the queue is ordered: by kind (riskiest first inside each) or by where the edit sits in the episode. */
export type ReviewSort = "kind" | "time";

/** The undecided items in episode order, for the queue sorted by time. */
export function timeQueue(items: readonly ReviewItem[]): ReviewItem[] {
  return items.filter((item) => !isDecided(item)).sort(byTime);
}

/** Every id in queue order (kind, riskiest first, then time; or time alone), decided ones included, so a decided item keeps its place. */
export function fullOrder(
  items: readonly ReviewItem[],
  sort: ReviewSort = "kind",
): ReviewItem[] {
  if (sort === "time") return [...items].sort(byTime);
  return [...items].sort(
    (a, b) =>
      KIND_ORDER.indexOf(a.kind) - KIND_ORDER.indexOf(b.kind) || byRisk(a, b),
  );
}

/** `speaker` narrows edits to one person's; items with no speaker stay visible. */
export function filterItems(
  items: readonly ReviewItem[],
  filter: ReviewFilter,
  speaker: string | null = null,
): ReviewItem[] {
  return items.filter(
    (item) =>
      (filter === "all" || QUEUE_KIND[item.kind].filter === filter) &&
      (speaker === null || !item.speaker || item.speaker.id === speaker),
  );
}

export type SpeakerChip = { id: string; label: string; open: number };

/** The people with an open edit, in order of first appearance; fewer than two means no filter is worth showing. */
export function speakersOf(items: readonly ReviewItem[]): SpeakerChip[] {
  const found = new Map<string, SpeakerChip>();
  for (const item of items) {
    if (!item.speaker) continue;
    const chip = found.get(item.speaker.id) ?? {
      id: item.speaker.id,
      label: item.speaker.label,
      open: 0,
    };
    if (!isDecided(item)) chip.open += 1;
    found.set(chip.id, chip);
  }
  const people = [...found.values()].filter((chip) => chip.open > 0);
  return people.length < 2 ? [] : people;
}

export const kindInFilter = (kind: DecisionKind, filter: ReviewFilter) =>
  filter === "all" || QUEUE_KIND[kind].filter === filter;

/** Where a comment pick lands: decided rows are left alone; a filter hiding comments resets to All. */
export function landPlan(
  items: readonly ReviewItem[],
  id: string,
  filter: ReviewFilter,
): { select: boolean; resetFilter: boolean } {
  if (items.find((i) => i.id === id)?.result) {
    return { select: false, resetFilter: false };
  }
  return { select: true, resetFilter: !kindInFilter("comment", filter) };
}

export function filterCounts(
  items: readonly ReviewItem[],
  speaker: string | null = null,
): Record<ReviewFilter, number> {
  const open = filterItems(
    items.filter((item) => !isDecided(item)),
    "all",
    speaker,
  );
  return {
    all: open.length,
    suggestions: filterItems(open, "suggestions").length,
    comments: filterItems(open, "comments").length,
    checks: filterItems(open, "checks").length,
  };
}

/** Only applied items count: kept and undecided ones save nothing. */
function secondsSaved(items: readonly ReviewItem[]): number {
  return sumSaved(items.filter((item) => item.result === "applied"));
}

/** "6 of 14 decided · saves 7.8 s" */
export function progressLine(items: readonly ReviewItem[]): string {
  const decided = items.filter(isDecided).length;
  const saved = secondsSaved(items);
  const base =
    items.length > 0 && decided === items.length
      ? "All decided"
      : `${decided} of ${items.length} decided`;
  return hasCutsSaved(saved) ? `${base} · saves ${formatSpan(saved)}` : base;
}

/** "2 of 5 resolved" for a queue that is only comments. */
export function commentLine(items: readonly ReviewItem[]): string {
  return `${items.filter(isDecided).length} of ${items.length} resolved`;
}

/** "Cut 0.8 s", "Looks right", "Kept", "Left alone" for a leave. */
export function resultText(item: ReviewItem): string {
  if (item.pickup)
    return item.result === "kept"
      ? `Skipped Session ${item.pickup.number}`
      : `Added Session ${item.pickup.number}`;
  if (item.kind === "check")
    return item.result === "kept" ? "Not checked" : "Checked";
  if (isLeave(item) && item.result === "kept") return "Left alone";
  if (item.result === "kept") return "Kept";
  if (item.kind === "comment") return "Resolved";
  const verb = itemVerb(item);
  const word =
    verb === KIND_META[item.kind].verb
      ? (KIND_META[item.kind].verbLabel ?? verbOf(verb).label)
      : verbOf(verb).label;
  return hasCutsSaved(item.savedSeconds)
    ? `${word} ${formatSpan(item.savedSeconds)}`
    : word;
}

/** The Undo toast text for one decision or a bulk. */
export function decisionMessage(
  items: readonly ReviewItem[],
  ids: readonly string[],
  result: ReviewResult,
): string {
  const pickedSet = new Set(ids);
  const picked = items.filter((item) => pickedSet.has(item.id));
  const first = picked[0];
  if (!first) return "Done";
  if (picked.length === 1) return resultText({ ...first, result });
  if (result === "kept") return `Kept ${picked.length}`;
  const label = `${verbOf(groupVerbOf(picked)).label} ${picked.length}`;
  const saved = sumSaved(picked);
  return hasCutsSaved(saved) ? `${label} · saves ${formatSpan(saved)}` : label;
}

/** The Needs attention group's id, so the Save dot's "See why" can focus it. */
export const REVIEW_ATTENTION_ID = "review-needs-attention";

/** Asks a phone Review stage to open its queue sheet, where the Needs attention group lives. */
export const OPEN_REVIEW_ATTENTION_EVENT = "sharecut:open-review-attention";

export type AttentionRow = {
  id: string;
  title: string;
  /** The advice line; empty when the Cut anyway prompt takes its place. */
  detail: string;
  /** The reason of a host refusal by the transcript-refine gate, settled by a waiver. */
  refineReason?: string;
  /** An outcome that may have applied, so History says what happened. */
  inspectHistory?: boolean;
  /** A guest cut a newer host edit overlaps; shown as three actions once they are wired. */
  suggestion?: ConflictSuggestion;
  /** Text typed into a refused edit, kept here so it can be copied. */
  typed?: string;
};

type ReturnedPostRow = {
  id: string;
  what: string;
  reason: string;
  text: string;
  /** A comment can go back into the comment field; a reply has no field of its own to return to. */
  canPutBack: boolean;
};

export type GuestPostsAttention = {
  waiting: { comments: number; replies: number };
  returned: readonly ReturnedPostRow[];
  onCopy: (id: string) => void;
  onDismiss: (id: string) => void;
  /** Absent while the comment field holds words of its own. */
  onPutBack?: (id: string) => void;
};

/** Offline edits that did not apply or have not been sent, shown as Check rows above the groups. */
export type ReviewAttention = {
  /** Edits queued but not yet applied. */
  pending: number;
  /** Why the waiting edits do not go out yet, when the host is what holds them. */
  pendingNote?: string;
  guest?: boolean;
  rows: readonly AttentionRow[];
  unreadable: boolean;
  dismissFailed: boolean;
  /** Reading or clearing the saved edits is under way. */
  checking: boolean;
  canDismiss: boolean;
  /** The host's project, set so a refine-gate refusal can be waived from its row. */
  refineWaiverProject?: string;
  posts?: GuestPostsAttention;
  onDismissAll: () => void;
  onRetry: () => void;
  onSendNow?: () => void;
  onInspectHistory?: () => void;
  onCopyTyped?: (text: string) => void;
  /**
   * What the three buttons of a cut suggestion row do. A row with a suggestion shows them only
   * when this is set, so no button is ever shown without something behind it.
   */
  suggestionActions?: {
    onHear: (row: AttentionRow) => void;
    hearBlocked?: string;
    /** Settles when the row is cleared or kept, so the queue can place focus. */
    onSuggestAgain: (row: AttentionRow) => void | Promise<void>;
    onDrop: (row: AttentionRow) => void | Promise<void>;
  };
};

const COMMAND_NOUNS: Readonly<Record<string, string>> = {
  ApproveEdits: "Your approval",
  RejectEdits: "Your rejection",
  AddComment: "Your comment",
  AddReply: "Your reply",
  DeleteComment: "Your comment removal",
  CutRange: "Your cut",
  MoveClips: "Your move",
};

/** The queued command in plain words; the wire name never reaches the screen. */
export const commandNoun = (type: string): string =>
  COMMAND_NOUNS[type] ?? "Your change";

/** The words a person typed into a listing value or a track's name, which a refusal would lose. */
function typedTextOf({ kind, command }: OfflineConflict): string | undefined {
  if (kind !== "refused") return undefined;
  const { type, payload } = command;
  const typed =
    type === DocumentCommand.SetFeedField
      ? payload.value
      : type === DocumentCommand.SetTrackMeta
        ? (payload.label ?? payload.speaker)
        : undefined;
  return typeof typed === "string" ? typed : undefined;
}

export const attentionRowsOf = (
  conflicts: readonly OfflineConflict[],
  guest: boolean,
): AttentionRow[] =>
  conflicts.map((conflict) => {
    const refineGate =
      !guest &&
      conflict.kind === "refused" &&
      conflict.reason === TRANSCRIPT_REFINE_REFUSAL;
    return {
      id: conflict.command.command_id,
      title: `${commandNoun(conflict.command.type)}: ${conflict.reason}`,
      detail: refineGate ? "" : conflictAdvice(conflict, guest),
      refineReason: refineGate ? conflict.reason : undefined,
      inspectHistory:
        (!guest &&
          conflict.kind === "unknown" &&
          conflict.recovery === "inspect-history") ||
        undefined,
      suggestion: suggestionOf(conflict),
      typed: typedTextOf(conflict),
    };
  });

export const pendingLabelOf = (pending: number): string =>
  `${pending} ${plural(pending, "edit")} waiting to send`;

export const waitingPostsOf = (
  posts: GuestPostsAttention | undefined,
): number => (posts ? posts.waiting.comments + posts.waiting.replies : 0);

export const waitingPostsLabelOf = (waiting: {
  comments: number;
  replies: number;
}): string => {
  const parts = [
    waiting.comments > 0
      ? `${waiting.comments} ${plural(waiting.comments, "comment")}`
      : "",
    waiting.replies > 0
      ? `${waiting.replies} ${plural(waiting.replies, "reply", "replies")}`
      : "",
  ].filter(Boolean);
  return `${parts.join(" and ")} waiting to send`;
};

export const attentionVisible = (
  attention: ReviewAttention | undefined,
  filter: ReviewFilter,
): attention is ReviewAttention =>
  !!attention &&
  (filter === "all" || filter === "checks") &&
  (attention.pending > 0 ||
    waitingPostsOf(attention.posts) > 0 ||
    (attention.posts?.returned.length ?? 0) > 0 ||
    attention.rows.length > 0 ||
    attention.unreadable ||
    attention.dismissFailed);

export const attentionLabelOf = (attention: ReviewAttention): string =>
  attentionRegionLabel({
    pending: attention.pending,
    guest: attention.guest,
    waitingPosts: waitingPostsOf(attention.posts),
    returnedPosts: attention.posts?.returned.length ?? 0,
    conflictCount: attention.rows.length,
    unreadable: attention.unreadable,
    dismissFailed: attention.dismissFailed,
  });

export const dismissHeld = (attention: ReviewAttention): boolean =>
  attention.unreadable || attention.dismissFailed || attention.checking;
