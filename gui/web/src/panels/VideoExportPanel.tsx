import { type ReactNode, useId, useMemo, useState } from "react";
import type {
  SocialVideoClipsRenderResponse,
  VideoDeliverReadinessStatus,
  VideoExportReadinessResponse,
  VideoHandoffFormat,
  VideoPresetId,
} from "../api";
import { episodeDurationSec as getEpisodeDurationSec } from "../audio/proxyMath";
import { JobProgressRow } from "../feedback/JobProgressRow";
import { usePressedButtonFocus } from "../hooks/usePressedButtonFocus";
import { useVideoExport, type VideoExportModel } from "../hooks/useVideoExport";
import { formatBytes } from "../models";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import {
  Button,
  InlineError,
  Pill,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import { BUSY_REASON, useDisabledReasonNote } from "../ui/disabledReason";
import type { PillTone } from "../ui/pillClassName";
import { plural } from "../utils/format";
import { formatSpanShort, formatTimeShort } from "../utils/time";
import { exportedName, exportedVideoAction } from "../video/exportedVideo";
import { timeFieldText } from "../video/timeField";
import {
  extractSocialClipOptions,
  formatSocialPlayheadRange,
  type VideoExportSocialClipOption,
} from "../video/videoExportDraft";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { VideoFrameRateField } from "./VideoFrameRateField";

const SECTION_LABEL = "Video export";
const NONE_APPROVED =
  "No clip is approved yet. Press Use clip on the ones you want in Deliver.";
const CHECKING = "Checking if the video can be exported.";

type PresetOption = { readonly id: VideoPresetId; readonly label: string };

const CLIP_PRESET_OPTIONS: readonly PresetOption[] = [
  { id: "social_vertical", label: "Vertical (9:16)" },
  { id: "social_square", label: "Square (1:1)" },
  { id: "social_portrait", label: "Portrait (4:5)" },
];

const EPISODE_PRESET_OPTIONS: readonly PresetOption[] = [
  { id: "youtube_4k", label: "YouTube 4K" },
  { id: "youtube_1080p", label: "YouTube 1080p" },
  ...CLIP_PRESET_OPTIONS,
];

const HANDOFF_FORMAT_OPTIONS: readonly {
  readonly id: VideoHandoffFormat;
  readonly label: string;
}[] = [
  { id: "otio", label: "DaVinci Resolve (.otio)" },
  { id: "fcpxml", label: "Final Cut Pro (.fcpxml)" },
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
  if (status === "warning") return "Ready, with a warning";
  if (status === "blocked") return "Not ready";
  return "Checking";
}

/** `Length 1:00:00 · about 3.4 GB · 120.0 GB free` */
function sizeLine(readiness: VideoExportReadinessResponse): string {
  const bytes = readiness.estimated_output_bytes ?? 0;
  return [
    `Length ${formatTimeShort(readiness.duration_sec ?? 0)}`,
    ...(bytes > 0 ? [`about ${formatBytes(bytes)}`] : []),
    `${formatBytes(readiness.available_disk_bytes ?? 0)} free`,
  ].join(" · ");
}

/** What a finished export made, with the way to its file. */
function ExportedLine({
  projectPath,
  file,
  notes = [],
  spoken = false,
}: {
  readonly projectPath: string;
  readonly file: {
    readonly relpath: string;
    readonly bytes_written: number;
    readonly duration_sec: number;
  } | null;
  readonly notes?: readonly (string | false)[];
  /** Say it to a screen reader. A video says it is done by itself. */
  readonly spoken?: boolean;
}) {
  if (!file && !spoken) return null;
  const name = file && exportedName(file.relpath);
  const action = file && exportedVideoAction(projectPath, file.relpath);
  const text = file && (
    <p className="video-export-meta">
      {[
        `Exported ${name} (${formatBytes(file.bytes_written)}, ${formatTimeShort(file.duration_sec)}).`,
        ...notes.filter(Boolean),
      ].join(" ")}
    </p>
  );
  return (
    <div className="video-export-row">
      {spoken ? <div role="status">{text}</div> : text}
      {action ? (
        <Button
          aria-label={`${action.label}: ${name}`}
          onClick={() => void action.run()}
        >
          {action.label}
        </Button>
      ) : null}
    </div>
  );
}

const clipCount = (count: number) => `${count} ${plural(count, "clip")}`;

/** What an export of all approved clips made, with the way to the files. */
function ExportedClips({
  projectPath,
  done,
}: {
  readonly projectPath: string;
  readonly done: SocialVideoClipsRenderResponse;
}) {
  const { clips } = done;
  const action = exportedVideoAction(
    projectPath,
    ...clips.map((clip) => clip.video_relpath),
  );
  const sum = (of: "bytes_written" | "duration_sec") =>
    clips.reduce((total, clip) => total + clip[of], 0);
  return (
    <div className="video-export-row">
      <p className="video-export-meta">
        {`${done.summary} ${formatTimeShort(sum("duration_sec"))} in all, ${formatBytes(sum("bytes_written"))}.`}
      </p>
      {action ? (
        <Button
          aria-label={`${action.label}: ${clipCount(clips.length)}`}
          onClick={() => void action.run()}
        >
          {action.label}
        </Button>
      ) : null}
    </div>
  );
}

/** What there is to export, for *clips* that are all approved. */
function allClipsLine(clips: readonly VideoExportSocialClipOption[]): string {
  const total = clips.reduce((sum, c) => sum + c.endSec - c.startSec, 0);
  return `${clips.length} approved ${plural(clips.length, "clip")}, ${formatTimeShort(total)} in all. Each file is named after its clip.`;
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
  projectPath,
  socialClipOptions,
  getPlayheadSec,
  episodeDurationSec,
  captionsOn = false,
}: {
  readonly model: VideoExportModel;
  readonly projectPath: string;
} & VideoExportPanelProps) {
  const presetSelectId = useId();
  const outputNameInputId = useId();
  const socialClipNameInput = useId();
  const socialStartInput = useId();
  const socialEndInput = useId();
  const socialPresetSelectId = useId();

  const [cancelFailed, setCancelFailed] = useState<{
    jobId: string;
    message: string;
  }>();
  const { readiness, draft, renderJob, lastRender, lastHandoff } = model;
  const clip = model.lastSocialRender;
  const ideas = socialClipOptions ?? [];
  const approved = ideas.filter((idea) => idea.approved);
  const allClips = draft.allClips && ideas.length > 0;
  const noneApproved = approved.length === 0 ? NONE_APPROVED : null;
  const clipError = allClips ? noneApproved : model.socialClipError;
  const onClickCapture = usePressedButtonFocus(model.busy || model.loading);
  const blockers = readiness?.blockers ?? [];
  const warnings = readiness?.warnings ?? [];
  const readinessBlockedReason =
    readiness?.status === "blocked"
      ? (blockers[0] ??
        "This episode can't be exported yet. Press Check again.")
      : undefined;
  // What stops the episode may not be in a clip, and the host refuses a clip that has it.
  const ofEpisode = readiness?.episode_blockers ?? [];
  const clipBlockedReason =
    ofEpisode.length > 0
      ? blockers.find((blocker) => !ofEpisode.includes(blocker))
      : readinessBlockedReason;
  const exportDisabledReason = model.busy
    ? BUSY_REASON
    : (model.outputNameError ?? readinessBlockedReason);
  const clipDisabledReason = model.busy
    ? BUSY_REASON
    : (clipError ?? clipBlockedReason);
  const { note: outputNameNote, describedBy: byOutputName } =
    useDisabledReasonNote(model.outputNameError, "video-export-meta");
  const { note: clipNote, describedBy: byClipError } = useDisabledReasonNote(
    clipError,
    "video-export-meta",
  );

  return (
    <section
      className="video-export-panel"
      aria-label={SECTION_LABEL}
      aria-busy={model.loading || undefined}
      onClickCapture={onClickCapture}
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
            model.busy ? BUSY_REASON : model.loading ? CHECKING : undefined
          }
          onClick={() => void model.refresh()}
        >
          Check again
        </Button>
      </div>

      {readiness ? (
        <div className="video-export-section">
          <p className="video-export-meta">{sizeLine(readiness)}</p>
          {blockers.length > 0 ? (
            <>
              <p className="video-export-meta">To export, fix this:</p>
              <ul
                className="video-export-list"
                aria-label="To export, fix this"
              >
                {blockers.map((blocker) => (
                  <li key={blocker}>{blocker}</li>
                ))}
              </ul>
            </>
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

      <div className="video-export-section">
        <h4 className="video-export-section-title">Whole episode</h4>
        <div className="video-export-row">
          <label className="video-export-field" htmlFor={presetSelectId}>
            <span>Format</span>
            <select
              id={presetSelectId}
              className="video-export-input"
              value={draft.presetId}
              onChange={(event) =>
                model.setPresetId(event.target.value as VideoPresetId)
              }
            >
              {EPISODE_PRESET_OPTIONS.map((option) => (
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
            <span>File name</span>
            <input
              id={outputNameInputId}
              className="video-export-input"
              type="text"
              placeholder={`${draft.presetId}.mp4`}
              value={draft.outputName}
              onChange={(event) => model.setOutputName(event.target.value)}
            />
          </label>
          <Button
            disabledReason={exportDisabledReason}
            {...byOutputName}
            onClick={() => void model.renderExport()}
          >
            Export video
          </Button>
        </div>
        {outputNameNote}
        {captionsOn ? (
          <p className="video-export-meta">
            Captions are on, so the episode video has them in the picture. Turn
            them off in Reframe.
          </p>
        ) : null}
        <ExportedLine
          projectPath={projectPath}
          file={
            lastRender && { ...lastRender, relpath: lastRender.output_relpath }
          }
          notes={[
            lastRender?.master_audio_muxed === false && "It has no sound.",
          ]}
        />
        {/* Always here, so that a screen reader hears it fill. */}
        <div role="status">
          <WarningList
            label="Exported video warnings"
            warnings={lastRender?.warnings ?? []}
          />
        </div>
      </div>

      <div className="video-export-section">
        <h4 className="video-export-section-title">
          Send to another video editor
        </h4>
        <div className="video-export-row">
          <SegmentedControl label="Video editor" role="radiogroup">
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
            Export the edit
          </Button>
        </div>
        <ExportedLine
          spoken
          projectPath={projectPath}
          file={
            lastHandoff && {
              ...lastHandoff,
              relpath: lastHandoff.output_relpath,
            }
          }
        />
      </div>

      <form
        className="video-export-section"
        aria-label="Clip"
        onSubmit={(event) => {
          event.preventDefault();
          void (allClips ? model.renderAllClips() : model.renderSocialClip());
        }}
      >
        <h4 className="video-export-section-title">Clip</h4>
        {ideas.length > 0 ? (
          <SegmentedControl label="Clips to export" role="radiogroup">
            {[false, true].map((all) => (
              <ToggleButton
                key={String(all)}
                role="radio"
                aria-checked={allClips === all}
                pressed={allClips === all}
                onClick={() => model.setAllClips(all)}
              >
                {all ? "All approved clips" : "One clip"}
              </ToggleButton>
            ))}
          </SegmentedControl>
        ) : null}
        {allClips && approved.length > 0 ? (
          <p className="video-export-meta">{allClipsLine(approved)}</p>
        ) : null}
        {!allClips && ideas.length > 0 ? (
          <div
            className="video-export-clips"
            role="group"
            aria-label="Clip ideas"
          >
            {ideas.map((idea) => (
              <Button
                key={idea.id}
                type="button"
                onClick={() => {
                  model.setSocialClipName(idea.name);
                  model.setSocialStartText(timeFieldText(idea.startSec));
                  model.setSocialEndText(timeFieldText(idea.endSec));
                }}
              >
                <span>{`${idea.label}, ${formatSpanShort({ start: idea.startSec, end: idea.endSec })}`}</span>
                {idea.approved ? <Pill tone="ok">Approved</Pill> : null}
              </Button>
            ))}
          </div>
        ) : null}
        <div className="video-export-row">
          {allClips ? null : (
            <>
              <label
                className="video-export-field"
                htmlFor={socialClipNameInput}
              >
                <span>Clip name</span>
                <input
                  id={socialClipNameInput}
                  className="video-export-input"
                  type="text"
                  value={draft.socialClipName}
                  onChange={(event) =>
                    model.setSocialClipName(event.target.value)
                  }
                />
              </label>
              <label className="video-export-field" htmlFor={socialStartInput}>
                <span>Start</span>
                <input
                  id={socialStartInput}
                  className="video-export-input"
                  type="text"
                  autoComplete="off"
                  value={draft.socialStartText}
                  onChange={(event) =>
                    model.setSocialStartText(event.target.value)
                  }
                />
              </label>
              <label className="video-export-field" htmlFor={socialEndInput}>
                <span>End</span>
                <input
                  id={socialEndInput}
                  className="video-export-input"
                  type="text"
                  autoComplete="off"
                  value={draft.socialEndText}
                  onChange={(event) =>
                    model.setSocialEndText(event.target.value)
                  }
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
            </>
          )}
          <label className="video-export-field" htmlFor={socialPresetSelectId}>
            <span>Shape</span>
            <select
              id={socialPresetSelectId}
              className="video-export-input"
              value={draft.socialPresetId}
              onChange={(event) =>
                model.setSocialPresetId(event.target.value as VideoPresetId)
              }
            >
              {CLIP_PRESET_OPTIONS.map((option) => (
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
          {allClips ? null : (
            <ToggleButton
              pressed={draft.socialWriteSidecar}
              onClick={() =>
                model.setSocialWriteSidecar(!draft.socialWriteSidecar)
              }
            >
              Save the clip's details (.json) too
            </ToggleButton>
          )}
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
          <Button
            type="submit"
            disabledReason={clipDisabledReason}
            {...byClipError}
          >
            {!allClips
              ? "Export clip"
              : approved.length > 0
                ? `Export ${clipCount(approved.length)}`
                : "Export clips"}
          </Button>
        </div>
        {clipNote}
        <ExportedLine
          projectPath={projectPath}
          file={clip && { ...clip, relpath: clip.video_relpath }}
          notes={[
            clip?.captions_burned_in === true && "It has captions.",
            clip?.master_audio_muxed === false && "It has no sound.",
            clip?.sidecar_relpath != null &&
              `Its details are in ${exportedName(clip.sidecar_relpath)}.`,
          ]}
        />
        {model.lastAllClips ? (
          <ExportedClips projectPath={projectPath} done={model.lastAllClips} />
        ) : null}
        <div role="status">
          <WarningList
            label="Exported clip warnings"
            warnings={(clip ?? model.lastAllClips)?.warnings ?? []}
          />
        </div>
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
              disabledReason={model.loading ? CHECKING : undefined}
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
            Checking if the video can be exported…
          </p>
        </section>
      );
    }
    return emptyFallback ? <>{emptyFallback}</> : null;
  }
  return (
    <VideoExportPanelView
      model={model}
      projectPath={projectPath}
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
