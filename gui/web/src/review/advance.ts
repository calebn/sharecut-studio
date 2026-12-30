import {
  decisionMessage,
  filterItems,
  fullOrder,
  type ReviewFilter,
  type ReviewItem,
  type ReviewResult,
  type ReviewSort,
} from "./reviewQueueModel";

type Direction = "forward" | "backward";

/**
 * The undecided item after (or before) `id` among the visible ones, wrapping.
 * `id` itself is the last candidate, so a lone undecided item stays selected.
 * A decided `id` keeps its place in the order.
 */
export function stepUndecided(
  items: readonly ReviewItem[],
  id: string | null,
  direction: Direction,
  filter: ReviewFilter = "all",
  speaker: string | null = null,
  sort: ReviewSort = "kind",
): string | null {
  const visible = new Set(
    filterItems(items, filter, speaker).map((item) => item.id),
  );
  const order = fullOrder(items, sort);
  const at = order.findIndex((item) => item.id === id);
  const walk =
    direction === "forward"
      ? [...order.slice(at + 1), ...order.slice(0, Math.max(at, 0) + 1)]
      : [
          ...order.slice(0, at === -1 ? order.length : at).reverse(),
          ...order.slice(at === -1 ? order.length : at).reverse(),
        ];
  return (
    walk.find((item) => item.result === undefined && visible.has(item.id))
      ?.id ?? null
  );
}

export type DecisionPlan = {
  items: ReviewItem[];
  /** The next undecided item, or null when nothing visible is left. */
  selectedId: string | null;
  /** Every id the step decided, the transcript check included. */
  decidedIds: string[];
  message: string;
};

type PlanOptions = {
  filter?: ReviewFilter;
  speaker?: string | null;
  sort?: ReviewSort;
  /** Cut anyway: the transcript check counts as checked. */
  waive?: boolean;
};

/**
 * Decides `ids` and picks the next item in one synchronous step, before any
 * request is sent, so the card can change within 100 ms. The transcript check
 * is decided with the last unsure word or with Cut anyway; other checks stay.
 */
export function planDecision(
  items: readonly ReviewItem[],
  ids: readonly string[],
  result: ReviewResult,
  {
    filter = "all",
    speaker = null,
    sort = "kind",
    waive = false,
  }: PlanOptions = {},
): DecisionPlan {
  const settled = new Set(ids);
  let wordsLeft = false;
  let closesUnsureWord = false;
  const transcriptCheckIds: string[] = [];

  for (let i = 0; i < items.length; i += 1) {
    const item = items[i]!;
    if (item.kind === "unsure-word") {
      if (item.result === undefined && !settled.has(item.id)) {
        wordsLeft = true;
      }
      if (settled.has(item.id)) {
        closesUnsureWord = true;
      }
    } else if (
      item.kind === "check" &&
      item.result === undefined &&
      item.transcript
    ) {
      transcriptCheckIds.push(item.id);
    }
  }

  const checks =
    waive || (closesUnsureWord && !wordsLeft) ? transcriptCheckIds : [];
  const checkSet = new Set<string>();
  const decidedIds = [...ids];
  for (let i = 0; i < checks.length; i += 1) {
    const id = checks[i]!;
    if (!settled.has(id)) {
      decidedIds.push(id);
      checkSet.add(id);
    }
  }

  const next = items.map((item) => {
    if (settled.has(item.id)) {
      return { ...item, result };
    }
    if (checkSet.has(item.id)) {
      return {
        ...item,
        result: waive ? ("kept" as const) : ("applied" as const),
      };
    }
    return item;
  });

  const order = fullOrder(items, sort);
  let lastId: string | null = null;
  for (let i = order.length - 1; i >= 0; i -= 1) {
    const item = order[i]!;
    if (settled.has(item.id)) {
      lastId = item.id;
      break;
    }
  }

  return {
    items: next,
    selectedId: stepUndecided(next, lastId, "forward", filter, speaker, sort),
    decidedIds,
    message: decisionMessage(items, ids, result),
  };
}
