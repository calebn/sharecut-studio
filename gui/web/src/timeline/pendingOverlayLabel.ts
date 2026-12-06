import type { PendingEditView } from "../types/project";
import { isPendingProposalOp } from "../utils/edits";
import { pendingTypeLabel } from "../utils/pendingEditLabels";
import { formatTimeMs } from "../utils/time";

export function pendingOverlayLabel(edit: PendingEditView): string {
  if (edit.exact_range) {
    const islands = edit.exact_range.intervals
      .map((r) => `${formatTimeMs(r.start)} – ${formatTimeMs(r.end)}`)
      .join(" · ");
    return `${pendingTypeLabel(edit.type)} ${islands} · ${edit.exact_range.track_ids.join(", ")} · pending`;
  }
  const status = edit.reason?.includes(":suggest") ? "suggested" : "pending";
  if (edit.type === "add_chapter") {
    const title = edit.chapter_title ? ` “${edit.chapter_title}”` : "";
    const at =
      edit.timeline_start != null
        ? ` ${formatTimeMs(edit.timeline_start)}`
        : "";
    return `${pendingTypeLabel(edit.type)}${title}${at} · ${status}`;
  }
  if (isPendingProposalOp(edit.type) || edit.timebase === "timeline") {
    if (edit.timeline_start != null && edit.timeline_end != null) {
      if (Math.abs(edit.timeline_end - edit.timeline_start) < 1e-6) {
        return `${pendingTypeLabel(edit.type)} ${formatTimeMs(edit.timeline_start)} · ${status}`;
      }
      const duration = Math.max(0, edit.timeline_end - edit.timeline_start);
      return `${pendingTypeLabel(edit.type)} ${duration.toFixed(1)}s · ${status}`;
    }
    if (edit.why) {
      return `${pendingTypeLabel(edit.type)} · ${edit.why}`;
    }
    return `${pendingTypeLabel(edit.type)} · ${status}`;
  }
  if (edit.source_start == null || edit.source_end == null) {
    return `${pendingTypeLabel(edit.type)} · source bounds unavailable`;
  }
  const duration = Math.max(0, edit.source_end - edit.source_start);
  return `${pendingTypeLabel(edit.type)} ${duration.toFixed(1)}s · ${status}`;
}
