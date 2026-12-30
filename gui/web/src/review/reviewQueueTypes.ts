import type { DecisionCardProps } from "../system/DecisionCard";
import type { QueueRowProps } from "../system/QueueRow";
import type { TakeSwitcherProps } from "../system/TakeSwitcher";
import type { ModelNeeded } from "../utils/apiError";
import type { BulkProgress } from "./ReviewGroupHeader";
import type { ReviewDetailKind } from "./reviewCompleteness";
import type {
  ReviewAttention,
  ReviewFilter,
  ReviewGroup,
  ReviewItem,
  ReviewSort,
} from "./reviewQueueModel";

export type UnsureContext = {
  readonly before: readonly string[];
  readonly focus: string;
  readonly after: readonly string[];
};

export type ReviewContent = {
  row: Pick<
    QueueRowProps,
    "snippet" | "time" | "value" | "author" | "unread" | "offline"
  >;
  check?: { title: string; detail?: string; actionLabel: string };
  /** A held pickup: the line that asks before it goes ahead anyway. */
  confirm?: { message: string };
  /** A replace pickup with several takes: the switcher's data. The stage adds `onSelect`. */
  takes?: Omit<TakeSwitcherProps, "onSelect">;
  card: Pick<
    DecisionCardProps,
    | "title"
    | "time"
    | "speaker"
    | "suggestedBy"
    | "notes"
    | "excerpt"
    | "waveform"
    | "why"
    | "comment"
    | "change"
    | "running"
    | "children"
    | "keepDisabledReason"
  > & {
    unsure?: {
      word: string;
      guess: string;
      disabledReason?: string;
      id?: string;
      editorIdentity?: NonNullable<
        DecisionCardProps["unsure"]
      >["editorIdentity"];
      step?: { index: number; total: number };
      context?: UnsureContext;
    };
  };
};

export type QueueJob = {
  title: string;
  progress?: number;
  error?: string;
  gated?: boolean;
  /** The model the run stopped on: its Model need row shows here and the run resumes when it lands. */
  needs?: ModelNeeded;
};

export type ReviewQueueProps = {
  items: readonly ReviewItem[];
  content: (item: ReviewItem) => ReviewContent;
  selectedId: string | null;
  filter: ReviewFilter;
  /** The person whose edits show; absent or null for everyone. */
  speaker?: string | null;
  /** By kind (default) or by where each edit sits in the episode. */
  sort?: ReviewSort;
  /** The pipeline job finding suggestions, or the error of the one that failed. */
  job?: QueueJob;
  bulkRunning?: BulkProgress;
  /** A guest has no Find more. */
  guest?: boolean;
  /** Without it the queue is comments only: no bulk verbs, Cut or Keep, swipes. */
  canDecide?: boolean;
  emptyInCard?: boolean;
  state?: "ready" | "loading" | "error";
  detailKind?: ReviewDetailKind;
  assistantsApply?: { onOpenSettings: () => void };
  /** A share guest's edits that did not apply. */
  attention?: ReviewAttention;
  onFilter: (filter: ReviewFilter) => void;
  /** Without it the queue shows no speaker chips. */
  onSpeaker?: (speaker: string | null) => void;
  /** Without it the queue shows no sort control. */
  onSort?: (sort: ReviewSort) => void;
  onSelect: (id: string) => void;
  /** Opens the transcript check from the gated Find more alert and moves focus to it. */
  onOpenCheck?: () => void;
  /** A comment row was activated by click or Enter: audition its clip. */
  onPlayComment?: (id: string) => void;
  onVerb?: (id: string) => void;
  onKeep?: (id: string) => void;
  onBulk?: (group: ReviewGroup) => void;
  /** The top row's batch: every kind's clean cuts at once. */
  onBulkIds?: (ids: readonly string[]) => void;
  onFindMore?: () => void;
  /** Why Find more cannot start now. */
  findMoreDisabled?: string;
  onRetry?: () => void;
};
