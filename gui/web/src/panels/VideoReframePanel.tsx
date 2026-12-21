import { type CSSProperties, useId, useMemo } from "react";
import type {
  CaptionFormat,
  CropReframeAspect,
  VideoManifestResponse,
} from "../api";
import {
  MAX_CAPTION_LINES,
  MAX_ZOOM,
  MIN_CAPTION_LINES,
  MIN_ZOOM,
  type NormalizedFrameBox,
  useVideoReframe,
  type VideoReframeModel,
} from "../hooks/useVideoReframe";
import { useVideoReframePreview } from "../hooks/useVideoReframePreview";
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
import { selectFrameSourceTier } from "../video/frameSourceTiers";
import { availableTiersFor, primaryQuickFp } from "../video/monitorHelpers";
import type { MonitorSlotMediaInput } from "../video/monitorSlotMedia";
import { extractEpisodeProgramShotIds } from "../video/programEpisodeState";
import { VideoMonitorSlotMedia } from "./VideoMonitorSlotMedia";

const SECTION_LABEL = "Video reframe and captions";
const ASPECT_OPTIONS: readonly CropReframeAspect[] = [
  "16:9",
  "9:16",
  "1:1",
  "4:5",
];
const STYLE_OPTIONS: readonly {
  readonly id: string;
  readonly label: string;
}[] = [
  { id: "default", label: "Default" },
  { id: "bold", label: "Bold" },
  { id: "clean", label: "Clean" },
];
const FORMAT_OPTIONS: readonly {
  readonly id: CaptionFormat;
  readonly label: string;
}[] = [
  { id: "ass", label: "ASS" },
  { id: "srt", label: "SRT" },
  { id: "vtt", label: "VTT" },
];
const WIRE_ASPECT_REASON = "4:5 framing applies via Auto-reframe or Captions.";

function cropBoxStyle(box: NormalizedFrameBox): CSSProperties {
  return {
    "--crop-left": `${(box.x * 100).toFixed(2)}%`,
    "--crop-top": `${(box.y * 100).toFixed(2)}%`,
    "--crop-width": `${(box.w * 100).toFixed(2)}%`,
    "--crop-height": `${(box.h * 100).toFixed(2)}%`,
  } as CSSProperties;
}

export function VideoReframePanelView({
  model,
  previewManifest = null,
}: {
  readonly model: VideoReframeModel;
  readonly previewManifest?: VideoManifestResponse | null;
}) {
  const shotInputId = useId();

  const selectedCam = model.cameras.find(
    (cam) => cam.camera_id === model.selectedCameraId,
  );
  const selectedQuickFp = selectedCam ? primaryQuickFp(selectedCam) : null;
  const previewEntry = useMemo<MonitorSlotMediaInput | undefined>(() => {
    if (!previewManifest) return undefined;
    const fp = selectedQuickFp ?? previewManifest.quick_fp;
    if (!fp) return undefined;
    const availableTiers = availableTiersFor(previewManifest, false);
    const tierDecision = selectFrameSourceTier({
      mode: "reframing",
      deviceClass: "desktop",
      isTunnelOrShare: false,
      hasCameraMedia: true,
      online: true,
      hostLocal1080pOptIn: false,
      availableTiers,
    });
    return {
      quickFp: fp,
      manifest: previewManifest,
      still: null,
      tierDecision,
    };
  }, [previewManifest, selectedQuickFp]);

  const hasPreviewMedia =
    previewEntry !== undefined &&
    (previewEntry.tierDecision.tier === "full_res_still" ||
      previewEntry.tierDecision.tier === "proxy_540p" ||
      previewEntry.tierDecision.tier === "proxy_360p" ||
      previewEntry.tierDecision.tier === "proxy_1080p_local");

  if (!model.visible) {
    return model.error ? (
      <section className="video-reframe-panel" aria-label={SECTION_LABEL}>
        <InlineError message={model.error} />
      </section>
    ) : null;
  }

  const noCameraReason = model.selectedCameraId
    ? undefined
    : "Select a camera first.";
  const framingDisabledReason = model.busy
    ? BUSY_REASON
    : (noCameraReason ??
      (model.wireAspectSupported ? undefined : WIRE_ASPECT_REASON));
  const autoDisabledReason = model.busy ? BUSY_REASON : noCameraReason;
  const shotDisabledReason = model.busy
    ? BUSY_REASON
    : !model.selectedShotId.trim()
      ? "Enter a shot ID first."
      : model.wireAspectSupported
        ? undefined
        : WIRE_ASPECT_REASON;

  return (
    <section
      className="video-reframe-panel"
      aria-label={SECTION_LABEL}
      aria-busy={model.busy || undefined}
    >
      <div className="video-reframe-header">
        <h3 className="video-reframe-title">{SECTION_LABEL}</h3>
        <div className="video-reframe-toolbar">
          {model.cameras.length > 0 ? (
            <SegmentedControl label="Reframe camera">
              {model.cameras.map((cam) => (
                <ToggleButton
                  key={cam.camera_id}
                  quiet
                  pressed={model.selectedCameraId === cam.camera_id}
                  onClick={() => model.setSelectedCameraId(cam.camera_id)}
                >
                  {cam.label.trim() || cam.camera_id}
                </ToggleButton>
              ))}
            </SegmentedControl>
          ) : null}
          <SegmentedControl label="Reframe aspect">
            {ASPECT_OPTIONS.map((ratio) => (
              <ToggleButton
                key={ratio}
                quiet
                pressed={model.aspect === ratio}
                onClick={() => model.setAspect(ratio)}
              >
                {ratio}
              </ToggleButton>
            ))}
          </SegmentedControl>
        </div>
      </div>

      <div
        className="video-reframe-preview"
        role="region"
        aria-label="Reframe crop preview"
        data-has-media={hasPreviewMedia ? "true" : undefined}
      >
        {hasPreviewMedia ? (
          <VideoMonitorSlotMedia
            entry={previewEntry}
            fit="contain"
            lipOffsetMs={0}
          />
        ) : null}
        <div
          className="video-reframe-crop-box"
          style={cropBoxStyle(model.cropBox)}
        />
      </div>

      <div className="video-reframe-row">
        <output className="video-reframe-readout" aria-live="polite">
          {`cx=${model.framing.cx.toFixed(2)} cy=${model.framing.cy.toFixed(2)} zoom=${model.framing.zoom.toFixed(2)}x`}
        </output>
        <Button
          disabledReason={
            model.framing.cx <= 0 ? "At left frame edge." : undefined
          }
          onClick={() => model.nudgeCenter(-0.05, 0)}
        >
          Nudge left
        </Button>
        <Button
          disabledReason={
            model.framing.cx >= 1 ? "At right frame edge." : undefined
          }
          onClick={() => model.nudgeCenter(0.05, 0)}
        >
          Nudge right
        </Button>
        <Button
          disabledReason={
            model.framing.cy <= 0 ? "At top frame edge." : undefined
          }
          onClick={() => model.nudgeCenter(0, -0.05)}
        >
          Nudge up
        </Button>
        <Button
          disabledReason={
            model.framing.cy >= 1 ? "At bottom frame edge." : undefined
          }
          onClick={() => model.nudgeCenter(0, 0.05)}
        >
          Nudge down
        </Button>
        <Button
          disabledReason={
            model.framing.zoom <= MIN_ZOOM ? "At minimum 1.0x zoom." : undefined
          }
          onClick={() => model.stepZoom(-0.25)}
        >
          Zoom out
        </Button>
        <Button
          disabledReason={
            model.framing.zoom >= MAX_ZOOM ? "At maximum 4.0x zoom." : undefined
          }
          onClick={() => model.stepZoom(0.25)}
        >
          Zoom in
        </Button>
        <Button onClick={() => model.resetFraming()}>Reset framing</Button>
      </div>

      <div className="video-reframe-row">
        <Button
          variant="primary"
          disabledReason={framingDisabledReason}
          onClick={() => void model.saveCameraReframe()}
        >
          Save camera framing
        </Button>
        <Button
          disabledReason={model.busy ? BUSY_REASON : noCameraReason}
          onClick={() => void model.clearCameraReframe()}
        >
          Clear camera framing
        </Button>
        <Button
          disabledReason={autoDisabledReason}
          onClick={() => void model.runAutoReframe(false)}
        >
          Preview auto-frame
        </Button>
        <Button
          disabledReason={framingDisabledReason}
          onClick={() => void model.runAutoReframe(true)}
        >
          Apply auto-frame
        </Button>
      </div>

      <div className="video-reframe-row">
        <label className="video-reframe-field" htmlFor={shotInputId}>
          <span>Shot ID</span>
          <input
            id={shotInputId}
            className="video-reframe-input"
            type="text"
            value={model.selectedShotId}
            onChange={(event) => model.setSelectedShotId(event.target.value)}
          />
        </label>
        <Button
          disabledReason={shotDisabledReason}
          onClick={() => void model.saveShotReframe()}
        >
          Save shot framing
        </Button>
        <Button
          disabledReason={shotDisabledReason}
          onClick={() => void model.clearShotReframe()}
        >
          Clear shot framing
        </Button>
      </div>

      {model.autoResult ? (
        <div className="video-reframe-row" role="status">
          <Pill tone={model.autoResult.split_recommended ? "warning" : "ok"}>
            {model.autoResult.applied
              ? "Auto-frame applied"
              : "Auto-frame preview"}
          </Pill>
          <span className="video-reframe-readout">
            {`${model.autoResult.face_frames}/${model.autoResult.sampled_frames} faces · confidence ${Math.round(model.autoResult.confidence * 100)}%`}
          </span>
          {model.autoResult.split_recommended ? (
            <Pill tone="warning">Split view suggested</Pill>
          ) : null}
        </div>
      ) : null}

      {model.lastUpdate ? (
        <p className="video-reframe-readout" role="status">
          {model.lastUpdate.cleared
            ? `Cleared ${model.lastUpdate.target_kind} ${model.lastUpdate.target_id} framing.`
            : `Saved ${model.lastUpdate.target_kind} ${model.lastUpdate.target_id} framing (${model.lastUpdate.aspect ?? model.aspect}).`}
        </p>
      ) : null}

      <div
        className="video-reframe-subpanel"
        role="group"
        aria-label="Program captions"
      >
        <div className="video-reframe-row">
          <ToggleButton
            pressed={model.captions.enabled}
            onClick={() => model.setCaptionsEnabled(!model.captions.enabled)}
          >
            {model.captions.enabled ? "Captions on" : "Captions off"}
          </ToggleButton>
          <SegmentedControl label="Caption style">
            {STYLE_OPTIONS.map((style) => (
              <ToggleButton
                key={style.id}
                quiet
                pressed={model.captions.styleId === style.id}
                onClick={() => model.setCaptionsStyleId(style.id)}
              >
                {style.label}
              </ToggleButton>
            ))}
          </SegmentedControl>
          <Button
            disabledReason={
              model.captions.maxLines <= MIN_CAPTION_LINES
                ? "Minimum 1 caption line."
                : undefined
            }
            onClick={() => model.stepCaptionsMaxLines(-1)}
          >
            -1 line
          </Button>
          <output className="video-reframe-readout" aria-live="polite">
            {`${model.captions.maxLines} lines`}
          </output>
          <Button
            disabledReason={
              model.captions.maxLines >= MAX_CAPTION_LINES
                ? "Maximum 4 caption lines."
                : undefined
            }
            onClick={() => model.stepCaptionsMaxLines(1)}
          >
            +1 line
          </Button>
        </div>

        <div className="video-reframe-row">
          <SegmentedControl label="Caption format">
            {FORMAT_OPTIONS.map((fmt) => (
              <ToggleButton
                key={fmt.id}
                quiet
                pressed={model.captions.fmt === fmt.id}
                onClick={() => model.setCaptionsFormat(fmt.id)}
              >
                {fmt.label}
              </ToggleButton>
            ))}
          </SegmentedControl>
          <ToggleButton
            pressed={model.captions.highlightActiveWord}
            onClick={() =>
              model.setHighlightActiveWord(!model.captions.highlightActiveWord)
            }
          >
            Highlight active word
          </ToggleButton>
          <Button
            disabledReason={model.busy ? BUSY_REASON : undefined}
            onClick={() => void model.saveCaptionsConfig()}
          >
            Save caption settings
          </Button>
          <Button
            variant="primary"
            disabledReason={model.busy ? BUSY_REASON : undefined}
            onClick={() => void model.renderCaptions()}
          >
            Render captions
          </Button>
        </div>

        {model.savedCaptions ? (
          <p className="video-reframe-readout" role="status">
            {`Saved captions (${model.savedCaptions.enabled ? "on" : "off"}, ${model.savedCaptions.style_id ?? "default"}, ${model.savedCaptions.max_lines} lines).`}
          </p>
        ) : null}

        {model.renderedCaptions ? (
          <div className="video-reframe-subpanel" role="status">
            <span className="video-reframe-readout">
              {`Rendered ${model.renderedCaptions.fmt.toUpperCase()} (${model.renderedCaptions.cue_count} cues, ${model.renderedCaptions.word_count} words, digest ${model.renderedCaptions.captions_digest.slice(0, 8)})`}
            </span>
            <pre className="video-reframe-output">
              {model.renderedCaptions.text}
            </pre>
          </div>
        ) : null}
      </div>

      <InlineError message={model.error} />
    </section>
  );
}

export type VideoReframePanelProps = {
  readonly initialCameraId?: string | null;
  readonly initialShotId?: string | null;
  readonly onSelectCamera?: (cameraId: string) => void;
  readonly onSelectShot?: (shotId: string) => void;
};

function VideoReframePanelHost({
  projectPath,
  initialCameraId,
  initialShotId,
  onSelectCamera,
  onSelectShot,
}: VideoReframePanelProps & {
  readonly projectPath: string;
}) {
  const project = useDaw((s) => s.project);
  const shotIds = useMemo(
    () => extractEpisodeProgramShotIds(project),
    [project],
  );
  const model = useVideoReframe({
    enabled: true,
    projectPath,
    shotIds,
    initialCameraId,
    initialShotId,
    onSelectCamera,
    onSelectShot,
  });
  const selectedCam = model.cameras.find(
    (cam) => cam.camera_id === model.selectedCameraId,
  );
  const selectedQuickFp = selectedCam ? primaryQuickFp(selectedCam) : null;
  const previewManifest = useVideoReframePreview({
    enabled: model.visible,
    projectPath,
    quickFp: selectedQuickFp,
  });
  return (
    <VideoReframePanelView model={model} previewManifest={previewManifest} />
  );
}

/**
 * Host-only Video Reframe & Captions panel: renders nothing when video is
 * disabled, for guests, on Home, or on audio-only episodes.
 */
export function VideoReframePanel({
  initialCameraId,
  initialShotId,
  onSelectCamera,
  onSelectShot,
}: VideoReframePanelProps = {}) {
  const video = useModels().video;
  const guestMode = useDaw((s) => s.guestMode);
  const project = useDaw((s) => s.project);
  const projectPath = useDaw((s) => s.projectPath);
  return video &&
    guestMode === null &&
    project !== null &&
    projectPath !== "" ? (
    <VideoReframePanelHost
      projectPath={projectPath}
      initialCameraId={initialCameraId}
      initialShotId={initialShotId}
      onSelectCamera={onSelectCamera}
      onSelectShot={onSelectShot}
    />
  ) : null;
}
