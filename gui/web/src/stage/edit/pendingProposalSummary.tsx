import type { PendingEditView } from "../../types/project";
import { formatTimeMs } from "../../utils/time";

function timelinePositionText(edit: PendingEditView): string {
  if (edit.timeline_start == null) {
    return "Unplaced";
  }
  const start = formatTimeMs(edit.timeline_start);
  if (
    edit.timeline_end == null ||
    Math.abs(edit.timeline_end - edit.timeline_start) < 1e-6
  ) {
    return start;
  }
  return `${start} – ${formatTimeMs(edit.timeline_end)}`;
}

export function PendingProposalSummary({ edit }: { edit: PendingEditView }) {
  const details: Array<readonly [string, string, boolean]> = [];
  if (edit.type === "add_chapter") {
    if (edit.chapter_title) {
      details.push(["Title", edit.chapter_title, false]);
    }
    if (edit.chapter_url) {
      details.push(["Link", edit.chapter_url, false]);
    }
  } else if (edit.type === "apply_ducking") {
    if (edit.ducking_depth_db != null) {
      details.push(["Depth", `${edit.ducking_depth_db} dB`, true]);
    }
    if (edit.ducking_region_count != null) {
      details.push(["Regions", String(edit.ducking_region_count), true]);
    }
    if (edit.point_count != null) {
      details.push(["Points", String(edit.point_count), true]);
    }
  } else if (edit.type === "set_envelope") {
    if (edit.point_count != null) {
      details.push(["Points", String(edit.point_count), true]);
    }
  }
  return (
    <div className="sys-decision-fields">
      <p className="sys-decision-why sys-mono">{timelinePositionText(edit)}</p>
      {details.map(([label, value, mono]) => (
        <div key={label} className="sys-decision-field">
          <span>{label}</span>
          <span className={mono ? "sys-mono" : undefined}>{value}</span>
        </div>
      ))}
    </div>
  );
}
