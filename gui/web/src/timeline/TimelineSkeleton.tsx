import { RULER_HEIGHT } from "../utils/layout";
import { useTimelineMetrics } from "./timelineMetrics";

/**
 * The timeline before a project loads. The view provides no metrics yet, so this
 * and any header column beside or inside it read the same ambient defaults.
 */
export function TimelineSkeleton() {
  const { markerLaneHeight } = useTimelineMetrics();
  return (
    <div className="timeline-skeleton" aria-hidden>
      {/* Ruler + marker room, as the header chrome beside it reserves. */}
      <div
        className="timeline-skeleton-chrome"
        style={{ height: RULER_HEIGHT + markerLaneHeight }}
      />
      {[0, 1, 2].map((i) => (
        <div key={i} className="lane-row timeline-skeleton-lane" />
      ))}
    </div>
  );
}
