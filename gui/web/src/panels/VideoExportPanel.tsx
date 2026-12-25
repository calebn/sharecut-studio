import { type ReactNode, useId, useMemo, useState } from "react";
import type {
  VideoDeliverReadinessStatus,
  VideoHandoffFormat,
  VideoPresetId,
} from "../api";
import { episodeDurationSec as getEpisodeDurationSec } from "../audio/proxyMath";
import { JobProgressRow } from "../feedback/JobProgressRow";
import { useVideoExport, type VideoExportModel } from "../hooks/useVideoExport";
import { useDawStore } from "../state/dawStore";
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
import {
  extractSocialClipOptions,
  formatSocialPlayheadRange,
  type VideoExportSocialClipOption,
} from "../video/videoExportDraft";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { VideoFrameRateField } from "./VideoFrameRateField";

const SECTION_LABEL = "Video export";

const EXPORT_PRESET_OPTIONS: readonly {
  readonly id: VideoPresetId;
  readonly label: string;
}[] = [
  { id: "youtube_4k", label: "YouTube 4K (3840x2160)" },
  { id: "youtube_1080p", label: "YouTube 1080p (1920x1080)" },
  { id: "social_vertical", label: "Social vertical (9:16)" },
  { id: "social_square", label: "Social square (1:1)" },
  { id: "social_portrait", label: "Social portrait (4:5)" },
];

const SOCIAL_PRESET_OPTIONS: readonly {
  readonly id: VideoPresetId;
  readonly label: string;
}[] = [
  { id: "social_vertical", label: "Vertical (9:16)" },
  { id: "social_square", label: "Square (1:1)" },
  { id: "social_portrait", label: "Portrait (4:5)" },
];

const HANDOFF_FORMAT_OPTIONS: readonly {
  readonly id: VideoHandoffFormat;
  readonly label: string;
}[] = [
  { id: "otio", label: "OTIO (.otio)" },
  { id: "fcpxml", label: "FCPXML (.fcpxml)" },
];

function WarningList({
  label,
  warnings,
}: {
  readonly label: string;
  readonly warnings: readonly string[];
}) {
  if (warnings.length === 0) return null;
  return (
    <ul className="video-export-list" aria-label={label}>
      {warnings.map((warning) => (
        <li key={warning}>{`Warning: ${warning}`}</li>
      ))}
    </ul>
  );
}

function statusTone(status: VideoDeliverReadinessStatus | undefined): PillTone {
  if (status === "ready") return "ok";
  if (status === "warning" || status === "blocked") return "warning";
  return "neutral";
}

function statusLabel(status: VideoDeliverReadinessStatus | undefined): string {
  if (status === "ready") return "Ready";
  if (status === "warning") return "Warning";
  if (status === "blocked") return "Blocked";
  return "Checking";
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 MB";
  const gb = bytes / (1024 * 1024 * 1024);
  if (gb >= 1) return `${gb.toFixed(1)} GB`;
  const mb = bytes / (1024 * 1024);
  return `${Math.max(1, Math.round(mb))} MB`;
}

export type VideoExportPanelProps = {
  readonly socialClipOptions?: readonly VideoExportSocialClipOption[];
  readonly getPlayheadSec?: () => number;
  readonly episodeDurationSec?: number | null;
  /** The show's captions are on, so an export of the episode burns them in. */
  readonly captionsOn?: boolean;
  readonly emptyFallback?: ReactNode;
};

export function VideoExportPanelView({
  model,
  socialClipOptions,
  getPlayheadSec,
  episodeDurationSec,
  captionsOn = false,
}: {
  readonly model: VideoExportModel;
} & VideoExportPanelProps) {
  const presetSelectId = useId();
  const outputNameInputId = useId();
  const socialClipIdInput = useId();
  const socialStartInput = useId();
  const socialEndInput = useId();
  const socialPresetSelectId = useId();

  const [cancelFailed, setCancelFailed] = useState<{
    jobId: string;
    message: string;
  }>();
  const { readiness, draft, renderJob } = model;
  const blockers = readiness?.blockers ?? [];
  const warnings = readiness?.warnings ?? [];
  const readinessBlockedReason =
    readiness?.status === "blocked"
      ? (blockers[0] ?? "Export readiness is blocked.")
      : undefined;
  // What stops the episode may not be in a clip, and the host refuses a clip that has it.
  const ofEpisode = readiness?.episode_blockers ?? [];
  const clipBlockedReason =
    ofEpisode.length > 0
      ? blockers.find((blocker) => !ofEpisode.includes(blocker))
      : readinessBlockedReason;
  const exportRenderDisabledReason = model.busy
    ? BUSY_REASON
    : readinessBlockedReason;
  const socialDisabledReason = model.busy
    ? BUSY_REASON
    : (model.socialRangeError ?? undefined);
  const socialRenderDisabledReason = socialDisabledReason ?? clipBlockedReason;

  return (
    <section
      className="video-export-panel"
      aria-label={SECTION_LABEL}
      aria-busy={model.busy || model.loading || undefined}
    >
      <div className="video-export-header">
        <div className="video-export-row">
          <h3 className="video-export-title">{SECTION_LABEL}</h3>
          <Pill tone={statusTone(readiness?.status)}>
            {statusLabel(readiness?.status)}
          </Pill>
        </div>
        <Button
          disabledReason={
            model.busy
              ? BUSY_REASON
              : model.loading
                ? "Checking export readiness."
                : undefined
          }
          onClick={() => void model.refresh()}
        >
          Refresh readiness
        </Button>
      </div>

      {readiness ? (
        <div className="video-export-section" aria-label="Export readiness">
          <p className="video-export-meta">
            {`Duration: ${(readiness.duration_sec ?? 0).toFixed(1)}s · Audio: ${readiness.master_audio_present ? "Current mix" : "No audible track"} · Unsynced cameras: ${readiness.unsynced_cameras ?? 0} · Missing media: ${readiness.missing_media_count ?? 0}`}
          </p>
          <p className="video-export-meta">
            {`Encoder: ${readiness.encoder_tier ?? "none"}${readiness.encoder_name ? ` (${readiness.encoder_name})` : ""} · Estimated output: ${formatBytes(readiness.estimated_output_bytes ?? 0)} · Available disk: ${formatBytes(readiness.available_disk_bytes ?? 0)}`}
          </p>
          {blockers.length > 0 ? (
            <ul className="video-export-list" aria-label="Export blockers">
              {blockers.map((blocker) => (
                <li key={blocker}>{`Blocker: ${blocker}`}</li>
              ))}
            </ul>
          ) : null}
          <WarningList label="Export warnings" warnings={warnings} />
        </div>
      ) : null}

      {renderJob ? (
        <JobProgressRow
          title="Exporting video"
          job={renderJob}
          cancellingCopy="Cancelling…"
          onCancelFailed={(message) =>
            setCancelFailed({ jobId: renderJob.id, message })
          }
        />
      ) : null}

      <div className="video-export-section" aria-label="Full video export plan">
        <h4 className="video-export-section-title">Video export plan</h4>
        <div className="video-export-row">
          <label className="video-export-field" htmlFor={presetSelectId}>
            <span>Export preset</span>
            <select
              id={presetSelectId}
              className="video-export-input"
              value={draft.presetId}
              onChange={(event) =>
                model.setPresetId(event.target.value as VideoPresetId)
              }
            >
              {EXPORT_PRESET_OPTIONS.map((option) => (
                <option key={option.id} value={option.id}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <VideoFrameRateField
            label="Frame rate"
            presetId={draft.presetId}
            cameraFps={readiness?.camera_fps}
          />
          <label className="video-export-field" htmlFor={outputNameInputId}>
            <span>Output filename</span>
            <input
              id={outputNameInputId}
              className="video-export-input"
              type="text"
              placeholder="episode.mp4 (optional)"
              value={draft.outputName}
              onChange={(event) => model.setOutputName(event.target.value)}
            />
          </label>
          <Button
            disabledReason={model.busy ? BUSY_REASON : undefined}
            onClick={() => void model.runExportPlan()}
          >
            Plan video export
          </Button>
          <Button
            disabledReason={exportRenderDisabledReason}
            onClick={() => void model.renderExport()}
          >
            Render video
          </Button>
        </div>
        {captionsOn ? (
          <p className="video-export-meta">
            Captions are on, so the episode video has them in the picture. Turn
            them off in Reframe.
          </p>
        ) : null}
        {model.lastPlan ? (
          <p className="video-export-meta" role="status">
            {`Planned ${model.lastPlan.preset_id} (${model.lastPlan.width}x${model.lastPlan.height} @ ${model.lastPlan.fps.fps} fps, ${model.lastPlan.active_encoder.encoder_name}): ${model.lastPlan.total_chunks} chunks (${model.lastPlan.cached_chunks} cached, ${model.lastPlan.chunks_to_render} to render).`}
          </p>
        ) : null}
        {model.lastRender ? (
          <p className="video-export-meta" role="status">
            {`Rendered ${model.lastRender.preset_id} to ${model.lastRender.output_relpath} (${formatBytes(model.lastRender.bytes_written)}, ${model.lastRender.duration_sec.toFixed(1)}s, ${model.lastRender.chunks_rendered}/${model.lastRender.total_chunks} rendered, ${model.lastRender.cache_hits} cached, ${model.lastRender.encoder_used}, ${model.lastRender.master_audio_muxed ? "master audio muxed" : "no master audio"}).`}
          </p>
        ) : null}
        {model.lastRender ? (
          <div role="status">
            <WarningList
              label="Rendered video warnings"
              warnings={model.lastRender.warnings}
            />
          </div>
        ) : null}
      </div>

      <div className="video-export-section" aria-label="NLE handoff export">
        <h4 className="video-export-section-title">NLE handoff</h4>
        <div className="video-export-row">
          <SegmentedControl label="Handoff format" role="radiogroup">
            {HANDOFF_FORMAT_OPTIONS.map((option) => (
              <ToggleButton
                key={option.id}
                role="radio"
                aria-checked={draft.handoffFormat === option.id}
                pressed={draft.handoffFormat === option.id}
                onClick={() => model.setHandoffFormat(option.id)}
              >
                {option.label}
              </ToggleButton>
            ))}
          </SegmentedControl>
          <Button
            disabledReason={model.busy ? BUSY_REASON : undefined}
            onClick={() => void model.runHandoffExport()}
          >
            Export NLE handoff
          </Button>
        </div>
        {model.lastHandoff ? (
          <p className="video-export-meta" role="status">
            {`Exported ${model.lastHandoff.format.toUpperCase()} to ${model.lastHandoff.output_relpath} (${model.lastHandoff.video_clip_count} video, ${model.lastHandoff.audio_clip_count} audio, ${model.lastHandoff.marker_count} markers, ${model.lastHandoff.bytes_written} bytes).`}
          </p>
        ) : null}
      </div>

      <form
        className="video-export-section"
        aria-label="Social clip plan"
        onSubmit={(event) => {
          event.preventDefault();
          void model.runSocialClipPlan();
        }}
      >
        <h4 className="video-export-section-title">Social video clip</h4>
        {socialClipOptions && socialClipOptions.length > 0 ? (
          <div
            className="video-export-clips"
            role="group"
            aria-label="Episode social clips"
          >
            {socialClipOptions.map((clip) => (
              <Button
                key={clip.id}
                type="button"
                onClick={() => {
                  model.setSocialClipId(clip.id);
                  model.setSocialStartText(clip.startSec.toFixed(1));
                  model.setSocialEndText(clip.endSec.toFixed(1));
                }}
              >
                <span>{`${clip.label} (${clip.startSec.toFixed(1)}–${clip.endSec.toFixed(1)}s)`}</span>
                {clip.approved ? <Pill tone="ok">Approved</Pill> : null}
              </Button>
            ))}
          </div>
        ) : null}
        <div className="video-export-row">
          <label className="video-export-field" htmlFor={socialClipIdInput}>
            <span>Clip ID</span>
            <input
              id={socialClipIdInput}
              className="video-export-input"
              type="text"
              value={draft.socialClipId}
              onChange={(event) => model.setSocialClipId(event.target.value)}
            />
          </label>
          <label className="video-export-field" htmlFor={socialStartInput}>
            <span>Start (s)</span>
            <input
              id={socialStartInput}
              className="video-export-input"
              type="number"
              min="0"
              step="0.1"
              value={draft.socialStartText}
              onChange={(event) => model.setSocialStartText(event.target.value)}
            />
          </label>
          <label className="video-export-field" htmlFor={socialEndInput}>
            <span>End (s)</span>
            <input
              id={socialEndInput}
              className="video-export-input"
              type="number"
              min="0"
              step="0.1"
              value={draft.socialEndText}
              onChange={(event) => model.setSocialEndText(event.target.value)}
            />
          </label>
          {getPlayheadSec ? (
            <Button
              type="button"
              onClick={() => {
                const range = formatSocialPlayheadRange(
                  getPlayheadSec(),
                  undefined,
                  episodeDurationSec,
                );
                model.setSocialStartText(range.startText);
                model.setSocialEndText(range.endText);
              }}
            >
              Use playhead
            </Button>
          ) : null}
          <label className="video-export-field" htmlFor={socialPresetSelectId}>
            <span>Social aspect</span>
            <select
              id={socialPresetSelectId}
              className="video-export-input"
              value={draft.socialPresetId}
              onChange={(event) =>
                model.setSocialPresetId(event.target.value as VideoPresetId)
              }
            >
              {SOCIAL_PRESET_OPTIONS.map((option) => (
                <option key={option.id} value={option.id}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <VideoFrameRateField
            label="Clip frame rate"
            presetId={draft.socialPresetId}
            cameraFps={readiness?.camera_fps}
          />
        </div>
        <div className="video-export-row">
          <ToggleButton
            pressed={draft.socialWriteSidecar}
            onClick={() =>
              model.setSocialWriteSidecar(!draft.socialWriteSidecar)
            }
          >
            Write clip sidecar
          </ToggleButton>
          <ToggleButton
            pressed={draft.socialBurnCaptions}
            onClick={() =>
              model.setSocialBurnCaptions(!draft.socialBurnCaptions)
            }
          >
            Burn captions
          </ToggleButton>
          {draft.socialBurnCaptions && (
            <ToggleButton
              pressed={draft.socialMarkWord}
              onClick={() => model.setSocialMarkWord(!draft.socialMarkWord)}
            >
              Mark the word being said
            </ToggleButton>
          )}
          <Button type="submit" disabledReason={socialDisabledReason}>
            Plan social clip
          </Button>
          <Button
            type="button"
            disabledReason={socialRenderDisabledReason}
            onClick={() => void model.renderSocialClip()}
          >
            Render social clip
          </Button>
        </div>
        {model.lastSocialClip ? (
          <p className="video-export-meta" role="status">
            {`Social clip ${model.lastSocialClip.clip_id} (${model.lastSocialClip.plan.sidecar.aspect}, captions: ${model.lastSocialClip.plan.sidecar.captions_format}, ${model.lastSocialClip.sidecar_written ? "sidecar written" : "preview plan"}): ${model.lastSocialClip.video_relpath} · ${model.lastSocialClip.sidecar_relpath}`}
          </p>
        ) : null}
        {model.lastSocialRender ? (
          <p className="video-export-meta" role="status">
            {`Rendered social clip ${model.lastSocialRender.clip_id} to ${model.lastSocialRender.video_relpath}${model.lastSocialRender.sidecar_relpath ? ` · ${model.lastSocialRender.sidecar_relpath}` : ""} (${formatBytes(model.lastSocialRender.bytes_written)}, ${model.lastSocialRender.duration_sec.toFixed(1)}s, ${model.lastSocialRender.encoder_used}, captions: ${model.lastSocialRender.captions_burned_in ? "burned in" : "off"}, ${model.lastSocialRender.master_audio_muxed ? "master audio muxed" : "no master audio"}).`}
          </p>
        ) : null}
        {model.lastSocialRender ? (
          <div role="status">
            <WarningList
              label="Rendered clip warnings"
              warnings={model.lastSocialRender.warnings}
            />
          </div>
        ) : null}
      </form>

      <InlineError
        message={
          renderJob && cancelFailed?.jobId === renderJob.id
            ? cancelFailed.message
            : model.error
        }
      />
    </section>
  );
}

function VideoExportPanelHost({
  projectPath,
  emptyFallback,
}: {
  readonly projectPath: string;
  readonly emptyFallback?: ReactNode;
}) {
  const project = useDaw((s) => s.project);
  const socialClipOptions = useMemo(
    () => extractSocialClipOptions(project?.social_clips),
    [project?.social_clips],
  );
  const epDurationSec = useMemo(
    () => getEpisodeDurationSec(project),
    [project],
  );
  const model = useVideoExport({
    enabled: true,
    projectPath,
    // Lower thirds, which readiness looks at, only show in the history.
    readinessKey: JSON.stringify([
      project?.video?.outputs ?? null,
      project?.video?.captions.enabled ?? false,
      project?.history?.edit_head_id ?? project?.history?.head_id ?? null,
    ]),
  });
  if (!model.visible) {
    if (model.error) {
      return (
        <section className="video-export-panel" aria-label={SECTION_LABEL}>
          <InlineError message={model.error} />
          <div className="video-export-row">
            <Button
              disabledReason={
                model.loading ? "Checking export readiness." : undefined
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
        <section className="video-export-panel" aria-label={SECTION_LABEL}>
          <p className="video-export-meta" role="status">
            Checking export readiness…
          </p>
        </section>
      );
    }
    return emptyFallback ? <>{emptyFallback}</> : null;
  }
  return (
    <VideoExportPanelView
      model={model}
      socialClipOptions={socialClipOptions}
      getPlayheadSec={() => useDawStore.getState().playheadSec}
      episodeDurationSec={epDurationSec}
      captionsOn={project?.video?.captions.enabled}
    />
  );
}

/**
 * Host-only Video Export, Handoff & Social Clip panel: renders nothing when
 * video is disabled, for guests, on Home, or when readiness.visible === false
 * without `emptyFallback`.
 */
export function VideoExportPanel({
  emptyFallback,
}: VideoExportPanelProps = {}) {
  const hostPath = useHostVideoProjectPath();
  return hostPath !== null ? (
    <VideoExportPanelHost
      projectPath={hostPath}
      emptyFallback={emptyFallback}
    />
  ) : null;
}
