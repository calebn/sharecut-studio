import { useId } from "react";
import type { ReclaimBlockReason, SegmentTransportResponse } from "../api";
import {
  useVideoSegmentLanding,
  type VideoSegmentLandingModel,
} from "../hooks/useVideoSegmentLanding";
import { useModels } from "../models";
import { useDaw } from "../state/useDaw";
import {
  Button,
  InlineError,
  Pill,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import type { PillTone } from "../ui/pillClassName";

const SECTION_LABEL = "Video segment landing";

function formatByteCount(bytes: number): string {
  if (bytes >= 1_048_576) {
    return `${(bytes / 1_048_576).toFixed(1)} MiB`;
  }
  if (bytes >= 1024) {
    return `${Math.round(bytes / 1024)} KiB`;
  }
  return `${String(bytes)} B`;
}

function transportTone(result: SegmentTransportResponse): PillTone {
  if (result.allowed_to_send) return "ok";
  return "warning";
}

function transportLabel(result: SegmentTransportResponse): string {
  if (result.transport === "bucket_multipart") return "Bucket multipart";
  if (result.transport === "direct_datachannel") return "Direct data channel";
  return "Hold on device";
}

function blockingReasonLabel(reason: ReclaimBlockReason): string {
  switch (reason) {
    case "missing_file_ack":
      return "Waiting for file acknowledgement";
    case "not_host_landed":
      return "Not yet landed on host";
    case "land_failed":
      return "Segment landing failed";
    case "sha256_unverified":
      return "SHA-256 verification missing or mismatch";
    case "missing_landed_media_id":
      return "Missing landed media ID";
    case "sync_row_missing":
      return "Camera sync row missing";
    case "active_capture_segment":
      return "Segment is currently recording";
  }
}

export function VideoSegmentLandingPanelView({
  model,
}: {
  readonly model: VideoSegmentLandingModel;
}) {
  const takeInputId = useId();
  const segIndexInputId = useId();
  const {
    continuity,
    transportDraft,
    transportResult,
    reclaimDraft,
    reclaimResult,
  } = model;

  const busyReason = model.busy ? BUSY_REASON : undefined;
  const reclaimDisabledReason = model.busy
    ? BUSY_REASON
    : (model.reclaimValidationError ?? undefined);

  return (
    <section
      className="video-segment-landing-panel"
      aria-label={SECTION_LABEL}
      aria-busy={model.busy || model.loading || undefined}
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
            model.busy || model.loading
              ? "Refreshing segment landing state."
              : undefined
          }
          onClick={() => void model.refresh()}
        >
          Refresh
        </Button>
      </div>

      {model.cameras.length > 0 ? (
        <div className="video-segment-landing-section">
          <h4 className="video-segment-landing-section-title">Camera</h4>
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
                  disabledReason={busyReason}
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

      <div
        className="video-segment-landing-section"
        role="region"
        aria-label="Transport path check"
      >
        <h4 className="video-segment-landing-section-title">Transport path</h4>
        <div className="video-segment-landing-row">
          <SegmentedControl label="Upload destination" role="radiogroup">
            <ToggleButton
              quiet
              role="radio"
              aria-checked={!transportDraft.bucketConfigured}
              pressed={!transportDraft.bucketConfigured}
              disabledReason={busyReason}
              onClick={() =>
                model.updateTransportDraft({ bucketConfigured: false })
              }
            >
              Direct link
            </ToggleButton>
            <ToggleButton
              quiet
              role="radio"
              aria-checked={transportDraft.bucketConfigured}
              pressed={transportDraft.bucketConfigured}
              disabledReason={busyReason}
              onClick={() =>
                model.updateTransportDraft({ bucketConfigured: true })
              }
            >
              Bucket storage
            </ToggleButton>
          </SegmentedControl>
          <ToggleButton
            quiet
            pressed={transportDraft.relayPairDetected}
            disabledReason={busyReason}
            onClick={() =>
              model.updateTransportDraft({
                relayPairDetected: !transportDraft.relayPairDetected,
              })
            }
          >
            Relay ICE detected (TURN)
          </ToggleButton>
          <Button
            disabledReason={busyReason}
            onClick={() => void model.checkTransport()}
          >
            Check transport
          </Button>
        </div>
        {transportResult ? (
          <div className="video-segment-landing-result" role="status">
            <div className="video-segment-landing-row">
              <Pill tone={transportTone(transportResult)}>
                {transportLabel(transportResult)}
              </Pill>
              <span className="video-segment-landing-meta">
                {transportResult.host_notice}
              </span>
            </div>
            <p className="video-segment-landing-meta">
              {`Guest notice: ${transportResult.guest_message}`}
            </p>
          </div>
        ) : null}
      </div>

      <form
        className="video-segment-landing-section"
        aria-label="Keeper reclaim safety check"
        onSubmit={(event) => {
          event.preventDefault();
          void model.checkReclaim();
        }}
      >
        <h4 className="video-segment-landing-section-title">
          Keeper reclaim check
        </h4>
        <div className="video-segment-landing-fields">
          <label className="video-segment-landing-field" htmlFor={takeInputId}>
            Take ID
            <input
              id={takeInputId}
              className="video-segment-landing-input"
              type="text"
              value={reclaimDraft.takeId}
              onChange={(event) =>
                model.updateReclaimDraft({ takeId: event.target.value })
              }
            />
          </label>
          <label
            className="video-segment-landing-field"
            htmlFor={segIndexInputId}
          >
            Segment index
            <input
              id={segIndexInputId}
              className="video-segment-landing-input"
              type="number"
              min={0}
              step={1}
              value={reclaimDraft.segmentIndexText}
              onChange={(event) =>
                model.updateReclaimDraft({
                  segmentIndexText: event.target.value,
                })
              }
            />
          </label>
        </div>
        <div className="video-segment-landing-row">
          <ToggleButton
            quiet
            pressed={reclaimDraft.fileAckReceived}
            disabledReason={busyReason}
            onClick={() =>
              model.updateReclaimDraft({
                fileAckReceived: !reclaimDraft.fileAckReceived,
              })
            }
          >
            File acknowledged
          </ToggleButton>
          <ToggleButton
            quiet
            pressed={reclaimDraft.isActiveCapture}
            disabledReason={busyReason}
            onClick={() =>
              model.updateReclaimDraft({
                isActiveCapture: !reclaimDraft.isActiveCapture,
              })
            }
          >
            Active capture
          </ToggleButton>
          <Button type="submit" disabledReason={reclaimDisabledReason}>
            Check reclaim
          </Button>
        </div>
        {reclaimResult ? (
          <div className="video-segment-landing-result" role="status">
            <div className="video-segment-landing-row">
              <Pill tone={reclaimResult.reclaimable ? "ok" : "warning"}>
                {reclaimResult.reclaimable
                  ? "Safe to clear"
                  : "Reclaim blocked"}
              </Pill>
              <span className="video-segment-landing-meta">
                {`${formatByteCount(reclaimResult.reclaimable_bytes)} reclaimable`}
              </span>
            </div>
            {reclaimResult.blocking_reasons.length > 0 ? (
              <ul
                className="video-segment-landing-list"
                aria-label="Reclaim blocking reasons"
              >
                {reclaimResult.blocking_reasons.map((reason) => (
                  <li key={reason} className="video-segment-landing-meta">
                    {blockingReasonLabel(reason)}
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
      </form>

      <InlineError message={model.error} origin="action" />
    </section>
  );
}

function VideoSegmentLandingPanelHost({
  projectPath,
}: {
  readonly projectPath: string;
}) {
  const model = useVideoSegmentLanding({ enabled: true, projectPath });
  if (!model.visible) {
    if (!model.error) return null;
    return (
      <section
        className="video-segment-landing-panel"
        aria-label={SECTION_LABEL}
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
  return <VideoSegmentLandingPanelView model={model} />;
}

/**
 * Host-only `PODCAST_VIDEO`-gated Video Segment Landing, Continuity & Reclaim
 * panel (`VID-14` Slice 5): renders `null` with zero network calls when video is
 * disabled, for guests, on Home, or when `visible === false`.
 */
export function VideoSegmentLandingPanel() {
  const video = useModels().video;
  const guestMode = useDaw((s) => s.guestMode);
  const project = useDaw((s) => s.project);
  const projectPath = useDaw((s) => s.projectPath);
  return video &&
    guestMode === null &&
    project !== null &&
    projectPath !== "" ? (
    <VideoSegmentLandingPanelHost projectPath={projectPath} />
  ) : null;
}
