import { JobProgressRow } from "../../feedback/JobProgressRow";
import type { DebleedJob } from "../../hooks/useDebleedJob";
import type { ReviewContent } from "../../review/ReviewQueue";
import { type ReviewEntry, reviewIdOf } from "../../review/reviewItems";
import { useDawStore } from "../../state/dawStore";
import type { PipelineJobSnapshot } from "../../types/pipeline";
import type { PendingEditView } from "../../types/project";
import {
  debleedEndReason,
  debleedTitle,
  heldCopy,
  RUN_WOULD_REPLACE_FIXES,
  RUNNING_HELD_CODE,
} from "../../utils/debleedCopy";
import { type HeldCut, heldReasonText } from "../../utils/pendingReviewPass";
import { pipelineProgressPercent } from "../../utils/pipelineProgress";

type LedgerEdit = {
  id: string;
  label?: string | null;
  applied?: boolean;
  review_required?: boolean;
};

export function addUnappliedHeld(
  held: HeldCut[],
  ledger: readonly LedgerEdit[],
  ids: readonly string[],
  reason: string,
): void {
  for (const edit of ledger)
    if (
      ids.includes(edit.id) &&
      !held.some((h) => h.id === edit.id) &&
      !edit.applied &&
      edit.review_required
    )
      held.push({ id: edit.id, label: edit.label ?? "A suggestion", reason });
}

export const UNSURE_REASON = "unsure_word";

export type Held = {
  reason: string;
  range: string;
  code?: string;
  retry?: boolean;
};

export const rangeOf = (e: PendingEditView) =>
  JSON.stringify([e.timeline_start, e.timeline_end, e.timeline_spans]);

export function heldAfter(
  prev: ReadonlyMap<string, Held>,
  ids: readonly string[],
  held: readonly HeldCut[],
  ledger: readonly PendingEditView[],
): ReadonlyMap<string, Held> {
  const next = new Map(prev);
  for (const id of ids) next.delete(reviewIdOf(id));
  for (const h of held) {
    if (h.code === RUNNING_HELD_CODE) continue;
    const edit = ledger.find((e) => e.id === h.id);
    next.set(reviewIdOf(h.id), {
      reason: h.reason,
      range: edit ? rangeOf(edit) : "",
      code: h.code,
      retry: edit?.type === "command",
    });
  }
  return next;
}

const noted = (content: ReviewContent, note: string): ReviewContent => ({
  ...content,
  card: { ...content.card, notes: [...(content.card.notes ?? []), note] },
});

export function withHeld(
  { item, content }: ReviewEntry,
  held: Held | undefined,
): ReviewEntry {
  if (!held || (held.reason === UNSURE_REASON && !item.unsure))
    return { item, content };
  const { reason, code, retry } = held;
  if (retry) return { item, content: noted(content, heldCopy(code, reason)) };
  return {
    item:
      reason === UNSURE_REASON
        ? { ...item, unsure: true }
        : { ...item, blocked: true },
    content: {
      ...content,
      card: { ...content.card, why: heldReasonText(reason) },
    },
  };
}

/** A run that failed before it took its item leaves the reason on that card. */
export function withFailedRun(
  entry: ReviewEntry,
  job: PipelineJobSnapshot | null,
): ReviewEntry {
  const id = job?.status === "error" ? job.item_id : undefined;
  if (!job || !id || entry.item.id !== reviewIdOf(id)) return entry;
  const reason =
    job.kind === "pipeline" && job.error_code === "actor_not_permitted"
      ? RUN_WOULD_REPLACE_FIXES
      : heldCopy(job.error_code, job.error ?? job.message);
  return { item: entry.item, content: noted(entry.content, reason) };
}

export function withDebleed(
  entry: ReviewEntry,
  { live, ended }: DebleedJob,
): ReviewEntry {
  const { item, content } = entry;
  const isEntry = (itemId: string | undefined) =>
    !!itemId && item.id === reviewIdOf(itemId);
  if (ended && isEntry(ended.item_id)) {
    const reason = debleedEndReason(ended);
    return reason ? { item, content: noted(content, reason) } : entry;
  }
  if (!live || !isEntry(live.item_id)) return entry;
  const title = debleedTitle(live);
  const percent = pipelineProgressPercent(live);
  return {
    item: { ...item, running: true },
    content: {
      ...content,
      row: {
        ...content.row,
        value: percent === null ? "Running" : `${percent}%`,
      },
      card: {
        ...content.card,
        running: true,
        keepDisabledReason: "Stop it first",
        children: (
          <JobProgressRow
            title={title}
            job={live}
            stopLabel="Stop"
            startingCopy=""
            cancellingCopy="Stopping. Bleed removal may need to finish its current step."
            onCancelFailed={(message) =>
              useDawStore.getState().announceStatus(message, { tone: "error" })
            }
          />
        ),
      },
    },
  };
}
