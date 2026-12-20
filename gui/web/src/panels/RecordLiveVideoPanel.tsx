import {
  type LocalLiveVideoMode,
  type ParticipantAdmissionReason,
  type RecordLiveVideoModel,
  type UseRecordLiveVideoOptions,
  useRecordLiveVideo,
} from "../record";
import { InlineError, Pill, SegmentedControl, ToggleButton } from "../ui";
import type { PillTone } from "../ui/pillClassName";

const SECTION_LABEL = "Live room video";

const MODE_OPTIONS: readonly {
  readonly id: LocalLiveVideoMode;
  readonly label: string;
}[] = [
  { id: "camera_on", label: "Camera on" },
  { id: "audio_only", label: "Audio only" },
];

function admissionReasonLabel(
  reason: Exclude<ParticipantAdmissionReason, "ok">,
): string {
  switch (reason) {
    case "participant_cap_reached":
      return "4-person video limit";
    case "video_consent_required":
      return "Needs video consent";
    case "camera_disabled":
      return "Camera off";
    case "insufficient_uplink_budget":
      return "Bandwidth saved for audio";
    case "pressure_audio_fallback":
      return "System load";
    case "offline":
      return "Connection lost";
    case "capability_disabled":
      return "Video disabled";
  }
}

function formatByteCount(bytes: number): string {
  if (bytes >= 1_048_576) {
    return `${(bytes / 1_048_576).toFixed(1)} MiB`;
  }
  if (bytes >= 1024) {
    return `${Math.round(bytes / 1024)} KiB`;
  }
  return `${String(bytes)} B`;
}

function roomStatusTone(model: RecordLiveVideoModel): PillTone {
  if (model.roomPlan?.liveVideoEnabled) return "ok";
  return "warning";
}

function roomStatusLabel(model: RecordLiveVideoModel): string {
  if (!model.roomPlan?.liveVideoEnabled) return "Audio only";
  return `${String(model.roomPlan.height)}p${String(model.roomPlan.fps)}`;
}

export function RecordLiveVideoBody({
  model,
  headingLevel = 3,
}: {
  readonly model: RecordLiveVideoModel;
  readonly headingLevel?: 2 | 3;
}) {
  const { roomPlan, tilePlan, preflight, preflightWarnings, backlog } = model;
  const reservedKbps = roomPlan
    ? Math.round(roomPlan.reservedAudioAndKeeperBps / 1000)
    : 0;
  const lockedReason = model.audioOnlyLocked
    ? "Host enforced audio-priority mode."
    : undefined;

  return (
    <section className="record-live-video-panel" aria-label={SECTION_LABEL}>
      <div className="record-live-video-header">
        <div className="record-live-video-row">
          {headingLevel === 2 ? (
            <h2 className="record-live-video-title">{SECTION_LABEL}</h2>
          ) : (
            <h3 className="record-live-video-title">{SECTION_LABEL}</h3>
          )}
          <Pill tone={roomStatusTone(model)}>{roomStatusLabel(model)}</Pill>
          {roomPlan ? (
            <Pill tone="neutral">{`${String(reservedKbps)} kbps audio reserved`}</Pill>
          ) : null}
        </div>
        <SegmentedControl label="Room camera mode" role="radiogroup">
          {MODE_OPTIONS.map((option) => (
            <ToggleButton
              key={option.id}
              quiet
              role="radio"
              aria-checked={model.localMode === option.id}
              pressed={model.localMode === option.id}
              disabledReason={lockedReason}
              onClick={() => model.setLocalMode(option.id)}
            >
              {option.label}
            </ToggleButton>
          ))}
        </SegmentedControl>
      </div>

      {preflightWarnings.length > 0 ? (
        <div role="status" aria-label="Guest video preflight notices">
          <ul className="record-live-video-warnings">
            {preflightWarnings.map((warning) => (
              <li key={warning.code} className="record-live-video-warning">
                {warning.message}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {preflight ? (
        <p className="record-live-video-meta">
          {`Preflight ${preflight.tier} · recommended ${preflight.recommendedRung} · audio reserve protected`}
        </p>
      ) : null}

      {tilePlan ? (
        <div
          className="record-live-video-grid"
          role="region"
          aria-label="Room participant tiles"
        >
          {tilePlan.videoTiles.map((tile) => (
            <article
              key={tile.id}
              className={[
                "record-live-tile",
                tile.staticSpeakingBorder ? "record-live-tile--speaking" : "",
                tile.autoplayPulse ? "record-live-tile--pulse" : "",
              ]
                .filter(Boolean)
                .join(" ")}
            >
              <p className="record-live-tile-name">{tile.displayName}</p>
              <div className="record-live-video-row">
                <Pill tone="ok">{tile.aspectRatio}</Pill>
                {tile.staticSpeakingBorder ? (
                  <Pill tone="neutral">Speaking</Pill>
                ) : null}
              </div>
            </article>
          ))}
          {tilePlan.audioTiles.map((tile) => (
            <article
              key={tile.id}
              className={[
                "record-live-tile",
                "record-live-tile--audio",
                tile.staticSpeakingBorder ? "record-live-tile--speaking" : "",
              ]
                .filter(Boolean)
                .join(" ")}
            >
              <p className="record-live-tile-name">{tile.displayName}</p>
              <Pill tone="warning">{admissionReasonLabel(tile.reason)}</Pill>
            </article>
          ))}
        </div>
      ) : null}

      {backlog ? (
        <div
          className="record-live-video-backlog"
          role="region"
          aria-label="Saved on this device"
        >
          <p className="record-live-video-title">Saved on this device</p>
          <p className="record-live-video-meta">
            {`${formatByteCount(backlog.deviceResidentBytes)} on device · ${formatByteCount(backlog.pendingAckBytes)} pending upload · ${String(model.landedSegmentCount)} landed · ${String(model.reclaimableSegmentCount)} reclaimable`}
          </p>
        </div>
      ) : null}

      <InlineError message={model.error} origin="state" />
    </section>
  );
}

export type RecordLiveVideoPanelProps = UseRecordLiveVideoOptions & {
  /** Heading level inside the host (`h3`) or page-level guest room (`h2`). */
  readonly headingLevel?: 2 | 3;
};

/**
 * `PODCAST_VIDEO`-gated Record Room Live Video panel (`VID-16` Slice 1):
 * renders `null` when video is disabled or the room lacks the `video`
 * capability, keeping audio-only recording rooms completely unchanged.
 */
export function RecordLiveVideoPanel({
  headingLevel = 3,
  ...options
}: RecordLiveVideoPanelProps) {
  const model = useRecordLiveVideo(options);
  if (!model.visible) {
    return null;
  }
  return <RecordLiveVideoBody model={model} headingLevel={headingLevel} />;
}
