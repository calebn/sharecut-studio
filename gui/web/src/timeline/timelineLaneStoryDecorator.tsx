import type { Decorator } from "@storybook/react-vite";
import { MarkerLanePreviewShell } from "./MarkerLanePreviewShell";
import type { MarkerRows } from "./timelineMetrics";

function previewLabel(label: unknown, fallback: string): string {
  return typeof label === "string" && label.trim() ? label : fallback;
}

function laneTrackIds(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((id): id is string => typeof id === "string" && id !== "")
    : [];
}

/**
 * Production lane shell for prop-only overlay stories at desktop or phone
 * width. Story parameters: `lanePreviewLabel` (landmark name), `phoneWidth`
 * (360px lanes) and `laneTrackIds` (one `lane-row` per id with
 * `data-track-id`, the story inside the first).
 */
export const timelineLaneStoryDecorator: Decorator = (Story, context) => {
  const { lanePreviewLabel, phoneWidth } = context.parameters;
  const label = previewLabel(lanePreviewLabel, "Timeline lane preview");
  const width = phoneWidth ? "360px" : "40rem";
  const ids = laneTrackIds(context.parameters.laneTrackIds);
  const [firstId, ...restIds] = ids.length > 0 ? ids : [undefined];
  return (
    <main className="timeline-area" aria-label={label}>
      <div className="lane-row" data-track-id={firstId} style={{ width }}>
        <div className="lane-inner" style={{ width: "100%" }}>
          <Story />
        </div>
      </div>
      {restIds.map((id) => (
        <div
          key={id}
          className="lane-row"
          data-track-id={id}
          style={{ width }}
        />
      ))}
    </main>
  );
};

const ALL_MARKER_ROWS: MarkerRows = {
  chapters: true,
  social: true,
  comments: true,
  clipping: true,
};

/**
 * Marker-row shell: the row sits above the lanes (no `.lane-row`), with the
 * marker CSS vars `TimelineView` sets live, sized from the story's `rows` arg.
 */
export const timelineMarkerStoryDecorator: Decorator = (Story, context) => {
  const rows =
    (context.parameters.markerRows as MarkerRows | undefined) ??
    (context.args.rows as MarkerRows | undefined) ??
    ALL_MARKER_ROWS;
  return (
    <MarkerLanePreviewShell
      label={previewLabel(
        context.parameters.lanePreviewLabel,
        "Marker lane preview",
      )}
      rows={rows}
    >
      <Story />
    </MarkerLanePreviewShell>
  );
};
