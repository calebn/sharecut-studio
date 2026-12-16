import type { ClipRow } from "../../types/project";
import { sourceMiniMapMetrics } from "./sourceMiniMapMetrics";

/** 40 px source overview bar highlighting a clip's active slice of its recording. */
export function ClipSourceMiniMap({
  clip,
}: {
  clip: Pick<ClipRow, "source_start" | "source_end" | "source_duration_sec">;
}) {
  const metrics = sourceMiniMapMetrics(clip);
  if (!metrics) return null;
  return (
    <div className="clip-source-minimap">
      <div
        className="clip-source-minimap-track"
        role="img"
        aria-label={metrics.summary}
      >
        {metrics.endSec > metrics.startSec ? (
          <span
            className="clip-source-minimap-used"
            style={{
              left: `${metrics.leftPct}%`,
              width: `${metrics.widthPct}%`,
            }}
          />
        ) : null}
      </div>
      <div className="clip-source-minimap-caption">
        <span>Used source</span>
        <span className="clip-source-minimap-range">{metrics.rangeText}</span>
      </div>
    </div>
  );
}
