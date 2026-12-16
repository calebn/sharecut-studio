import { formatClock, formatSeconds } from "../system/seconds";
import type { PendingEditView } from "../types/project";
import { isPendingProposalOp } from "../utils/edits";
import {
  pendingNoun,
  pendingSubject,
  plainReason,
} from "../utils/pendingEditLabels";

type Shape = {
  noun: string;
  measure: string | null;
  title: string | null;
  note: string | null;
  clock: boolean;
};

function shapeOf(edit: PendingEditView): Shape {
  const noun = pendingNoun(edit);
  const title = edit.chapter_title ? `“${edit.chapter_title}”` : null;
  if (edit.exact_range) {
    const islands = edit.exact_range.intervals
      .map((r) => `${formatClock(r.start)} – ${formatClock(r.end)}`)
      .join(" · ");
    return { noun, measure: islands, title, note: null, clock: true };
  }
  const onTimeline =
    edit.type === "add_chapter" ||
    edit.type === "split" ||
    isPendingProposalOp(edit.type) ||
    edit.timebase === "timeline";
  if (onTimeline) {
    if (edit.timeline_start != null && edit.timeline_end != null) {
      const duration = Math.max(0, edit.timeline_end - edit.timeline_start);
      const clock =
        edit.type === "add_chapter" ||
        Math.abs(edit.timeline_end - edit.timeline_start) < 1e-6;
      const measure = clock
        ? formatClock(edit.timeline_start, edit.type === "add_chapter")
        : formatSeconds(duration);
      return { noun, measure, title, note: null, clock };
    }
    return { noun, measure: null, title, note: edit.why ?? null, clock: false };
  }
  if (edit.source_start == null || edit.source_end == null) {
    return {
      noun,
      measure: null,
      title,
      note: "source bounds unavailable",
      clock: false,
    };
  }
  return {
    noun,
    measure: formatSeconds(Math.max(0, edit.source_end - edit.source_start)),
    title,
    note: null,
    clock: false,
  };
}

const present = (parts: readonly (string | null)[]) =>
  parts.filter((part): part is string => Boolean(part));

function capitalized(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function pendingOverlayLabel(edit: PendingEditView): string {
  const { noun, measure, title, note } = shapeOf(edit);
  const head = present([capitalized(noun), title, measure]).join(" ");
  return note ? `${head} · ${note}` : head;
}

export const PENDING_EDGE_HINT =
  "Drag to adjust. Press Enter or Space to select, then I to open the inspector and use Source start or Source end for keyboard adjustment.";

export function pendingOverlayName(edit: PendingEditView): string {
  const { measure, title, clock } = shapeOf(edit);
  const subject = present([
    capitalized(pendingSubject(edit)),
    title,
    measure,
  ]).join(" ");
  const detail = edit.chapter_title
    ? null
    : plainReason(edit.reason, edit.kind, { author: false });
  const at = edit.timeline_start ?? edit.source_start;
  return present([
    subject,
    detail,
    at == null || clock ? null : formatClock(at, true),
  ]).join(", ");
}
