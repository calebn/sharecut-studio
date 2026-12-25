import type { ReactNode } from "react";
import {
  useVideoSegmentLanding,
  type VideoSegmentLandingModel,
} from "../hooks/useVideoSegmentLanding";
import {
  Button,
  InlineError,
  Pill,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";

const SECTION_LABEL = "Video segment landing";

export type VideoSegmentLandingPanelProps = {
  readonly initialCameraId?: string | null;
  readonly onSelectCamera?: (cameraId: string) => void;
  readonly onOpenMonitor?: (cameraId: string) => void;
  readonly onOpenReframe?: (cameraId: string) => void;
  readonly emptyFallback?: ReactNode;
};

export function VideoSegmentLandingPanelView({
  model,
  onOpenMonitor,
  onOpenReframe,
}: {
  readonly model: VideoSegmentLandingModel;
  readonly onOpenMonitor?: (cameraId: string) => void;
  readonly onOpenReframe?: (cameraId: string) => void;
}) {
  const { continuity } = model;

  return (
    <section
      className="video-segment-landing-panel"
      aria-label={SECTION_LABEL}
      aria-busy={model.loading || undefined}
    >
      <div className="video-segment-landing-header">
        <div className="video-segment-landing-row">
          <h3 className="video-segment-landing-title">{SECTION_LABEL}</h3>
          {continuity ? (
            continuity.spans.length === 0 ? (
              <Pill tone="neutral">No segments</Pill>
            ) : (
              <Pill tone={continuity.has_gaps ? "warning" : "ok"}>
                {continuity.has_gaps ? "Gaps found" : "Continuous"}
              </Pill>
            )
          ) : null}
        </div>
        <Button
          disabledReason={
            model.loading ? "Refreshing segment landing state." : undefined
          }
          onClick={() => void model.refresh()}
        >
          Refresh
        </Button>
      </div>

      {model.cameras.length > 0 ? (
        <div className="video-segment-landing-section">
          <div className="video-segment-landing-header">
            <h4 className="video-segment-landing-section-title">Camera</h4>
            {model.selectedCameraId && (onOpenMonitor || onOpenReframe) ? (
              <div className="video-segment-landing-row">
                {onOpenMonitor ? (
                  <Button
                    onClick={() => {
                      if (model.selectedCameraId) {
                        onOpenMonitor(model.selectedCameraId);
                      }
                    }}
                  >
                    Open in Monitor
                  </Button>
                ) : null}
                {onOpenReframe ? (
                  <Button
                    onClick={() => {
                      if (model.selectedCameraId) {
                        onOpenReframe(model.selectedCameraId);
                      }
                    }}
                  >
                    Reframe
                  </Button>
                ) : null}
              </div>
            ) : null}
          </div>
          <SegmentedControl label="Camera selection" role="radiogroup">
            {model.cameras.map((cam) => {
              const label = cam.label.trim() || cam.camera_id;
              const selected = model.selectedCameraId === cam.camera_id;
              return (
                <ToggleButton
                  key={cam.camera_id}
                  quiet
                  role="radio"
                  aria-checked={selected}
                  pressed={selected}
                  onClick={() => model.selectCamera(cam.camera_id)}
                >
                  {label}
                </ToggleButton>
              );
            })}
          </SegmentedControl>
        </div>
      ) : null}

      {continuity ? (
        <div
          className="video-segment-landing-section"
          role="region"
          aria-label="Segment continuity summary"
        >
          <h4 className="video-segment-landing-section-title">
            Segment continuity
          </h4>
          <p className="video-segment-landing-meta">
            {`${String(continuity.spans.length)} segments · ${continuity.total_playable_duration_sec.toFixed(1)}s playable · ${String(continuity.rung_transition_count)} rung changes · missing: ${continuity.missing_segment_indices.length > 0 ? continuity.missing_segment_indices.join(", ") : "none"}`}
          </p>
          {continuity.rung_sequence.length > 0 ? (
            <p className="video-segment-landing-meta">
              {`Rungs: ${continuity.rung_sequence.join(" -> ")}`}
            </p>
          ) : null}
          {continuity.spans.length > 0 ? (
            <ul
              className="video-segment-landing-list"
              aria-label="Landed camera segments"
            >
              {continuity.spans.map((span) => (
                <li
                  key={`${span.media_id}-${String(span.segment_index)}`}
                  className="video-segment-landing-card"
                >
                  <div className="video-segment-landing-row">
                    <Pill tone="neutral">{`#${String(span.segment_index)}`}</Pill>
                    <span className="video-segment-landing-meta">
                      {`${span.rung_id} (${String(span.width)}x${String(span.height)} @ ${String(span.fps)}fps)`}
                    </span>
                  </div>
                  <div className="video-segment-landing-row">
                    {span.is_rung_transition ? (
                      <Pill tone="audition">Rung change</Pill>
                    ) : null}
                    {span.gap_before_sec > 0 ? (
                      <Pill tone="warning">
                        {`Gap ${span.gap_before_sec.toFixed(2)}s`}
                      </Pill>
                    ) : null}
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <p className="video-segment-landing-empty">
              No video segments landed for this camera yet.
            </p>
          )}
        </div>
      ) : null}

      <InlineError message={model.error} origin="action" />
    </section>
  );
}

function VideoSegmentLandingPanelHost({
  projectPath,
  initialCameraId,
  onSelectCamera,
  onOpenMonitor,
  onOpenReframe,
  emptyFallback,
}: VideoSegmentLandingPanelProps & {
  readonly projectPath: string;
}) {
  const model = useVideoSegmentLanding({
    enabled: true,
    projectPath,
    initialCameraId,
    onSelectCamera,
  });
  if (!model.visible) {
    if (model.error) {
      return (
        <section
          className="video-segment-landing-panel"
          aria-label={SECTION_LABEL}
          aria-busy={model.loading || undefined}
        >
          <InlineError message={model.error} origin="action" />
          <div className="video-segment-landing-row">
            <Button
              disabledReason={
                model.loading ? "Refreshing segment landing state." : undefined
              }
              onClick={() => void model.refresh()}
            >
              Retry
            </Button>
          </div>
        </section>
      );
    }
    if (model.loading && emptyFallback) {
      return (
        <section
          className="video-segment-landing-panel"
          aria-label={SECTION_LABEL}
          aria-busy="true"
        >
          <p className="video-segment-landing-meta" role="status">
            Checking cameras…
          </p>
        </section>
      );
    }
    return emptyFallback ? <>{emptyFallback}</> : null;
  }
  return (
    <VideoSegmentLandingPanelView
      model={model}
      onOpenMonitor={onOpenMonitor}
      onOpenReframe={onOpenReframe}
    />
  );
}

/**
 * Host-only `PODCAST_VIDEO`-gated video segment continuity viewer (`VID-14`
 * Slice 5/7): renders `null` with zero network calls when video is disabled,
 * for guests, on Home, or when `visible === false` without `emptyFallback`.
 */
export function VideoSegmentLandingPanel({
  initialCameraId,
  onSelectCamera,
  onOpenMonitor,
  onOpenReframe,
  emptyFallback,
}: VideoSegmentLandingPanelProps = {}) {
  const hostPath = useHostVideoProjectPath();
  return hostPath !== null ? (
    <VideoSegmentLandingPanelHost
      projectPath={hostPath}
      initialCameraId={initialCameraId}
      onSelectCamera={onSelectCamera}
      onOpenMonitor={onOpenMonitor}
      onOpenReframe={onOpenReframe}
      emptyFallback={emptyFallback}
    />
  ) : null;
}
