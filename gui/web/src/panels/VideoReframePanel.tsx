import {
  type CSSProperties,
  type KeyboardEvent,
  type ReactNode,
  useId,
  useMemo,
} from "react";
import type {
  CaptionFormat,
  CropReframeAspect,
  VideoManifestResponse,
} from "../api";
import { useCameraTimelines, useShownFiles } from "../hooks/useCameraTimelines";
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
import type { CameraTimeline } from "../video/cameraTimeline";
import { selectFrameSourceTier } from "../video/frameSourceTiers";
import { availableTiersFor, primaryQuickFp } from "../video/monitorHelpers";
import type { MonitorSlotMediaInput } from "../video/monitorSlotMedia";
import { extractEpisodeProgramShotIds } from "../video/programEpisodeState";
import {
  extractCaptionPreviewLines,
  splitHighlightWord,
} from "../video/videoReframeMath";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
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

const readPlayheadSec = () => useDawStore.getState().playheadSec;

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
  previewTimeline,
  previewError = null,
  emptyFallback,
}: {
  readonly model: VideoReframeModel;
  readonly previewManifest?: VideoManifestResponse | null;
  readonly previewTimeline?: CameraTimeline | null;
  readonly previewError?: string | null;
  readonly emptyFallback?: ReactNode;
}) {
  const shotInputId = useId();

  const previewEntry = useMemo<MonitorSlotMediaInput | undefined>(() => {
    if (!previewManifest) return undefined;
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
      quickFp: previewManifest.quick_fp,
      manifest: previewManifest,
      still: null,
      timeline: previewTimeline,
      tierDecision,
    };
  }, [previewManifest, previewTimeline]);

  const hasPreviewMedia =
    previewEntry !== undefined &&
    (previewEntry.tierDecision.tier === "full_res_still" ||
      previewEntry.tierDecision.tier === "proxy_540p" ||
      previewEntry.tierDecision.tier === "proxy_360p" ||
      previewEntry.tierDecision.tier === "proxy_1080p_local");

  const captionLines = useMemo(
    () =>
      extractCaptionPreviewLines(
        model.renderedCaptions?.text,
        model.captions.maxLines,
      ),
    [model.renderedCaptions?.text, model.captions.maxLines],
  );

  const handlePreviewKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const step = event.shiftKey ? 0.01 : 0.05;
    switch (event.key) {
      case "ArrowLeft":
        event.preventDefault();
        event.stopPropagation();
        model.nudgeCenter(-step, 0);
        break;
      case "ArrowRight":
        event.preventDefault();
        event.stopPropagation();
        model.nudgeCenter(step, 0);
        break;
      case "ArrowUp":
        event.preventDefault();
        event.stopPropagation();
        model.nudgeCenter(0, -step);
        break;
      case "ArrowDown":
        event.preventDefault();
        event.stopPropagation();
        model.nudgeCenter(0, step);
        break;
      case "+":
      case "=":
        event.preventDefault();
        event.stopPropagation();
        model.stepZoom(0.25);
        break;
      case "-":
      case "_":
        event.preventDefault();
        event.stopPropagation();
        model.stepZoom(-0.25);
        break;
      case "0":
        event.preventDefault();
        event.stopPropagation();
        model.resetFraming();
        break;
    }
  };

  if (!model.visible) {
    if (model.error) {
      return (
        <section
          className="video-reframe-panel"
          aria-label={SECTION_LABEL}
          aria-busy={model.loading || undefined}
        >
          <InlineError message={model.error} />
          <div className="video-reframe-toolbar">
            <Button
              disabledReason={model.loading ? "Refreshing cameras." : undefined}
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
          className="video-reframe-panel"
          aria-label={SECTION_LABEL}
          aria-busy="true"
        >
          <p className="video-reframe-meta" role="status">
            Checking cameras…
          </p>
        </section>
      );
    }
    return emptyFallback ? <>{emptyFallback}</> : null;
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
      aria-busy={model.busy || model.loading || undefined}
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
          <Button
            disabledReason={
              model.busy
                ? BUSY_REASON
                : model.loading
                  ? "Refreshing cameras."
                  : undefined
            }
            onClick={() => void model.refresh()}
          >
            Refresh
          </Button>
        </div>
      </div>

      <div
        className="video-reframe-preview"
        role="region"
        aria-label="Reframe crop preview"
        data-has-media={hasPreviewMedia ? "true" : undefined}
        style={
          { "--source-aspect": String(model.sourceAspect) } as CSSProperties
        }
      >
        {hasPreviewMedia ? (
          <VideoMonitorSlotMedia
            entry={previewEntry}
            fit="contain"
            lipOffsetMs={0}
          />
        ) : null}
        <div
          className="video-reframe-crop-focus"
          role="slider"
          aria-label="Crop frame controls"
          aria-roledescription="2D crop frame"
          aria-valuemin={0}
          aria-valuemax={1}
          aria-valuenow={model.framing.cx}
          aria-valuetext={`cx=${model.framing.cx.toFixed(2)}, cy=${model.framing.cy.toFixed(2)}, zoom=${model.framing.zoom.toFixed(2)}x`}
          aria-keyshortcuts="ArrowLeft ArrowRight ArrowUp ArrowDown Shift+ArrowLeft Shift+ArrowRight Shift+ArrowUp Shift+ArrowDown Equal Plus Minus 0"
          tabIndex={0}
          onKeyDown={handlePreviewKeyDown}
        >
          <div
            className="video-reframe-crop-box"
            style={cropBoxStyle(model.cropBox)}
          >
            {model.captions.enabled ? (
              <div
                className="video-reframe-caption-preview"
                data-caption-style={model.captions.styleId}
                data-highlight-active={
                  model.captions.highlightActiveWord ? "true" : "false"
                }
                data-max-lines={String(model.captions.maxLines)}
                style={
                  {
                    "--caption-max-lines": model.captions.maxLines,
                  } as CSSProperties
                }
              >
                {captionLines.map((line, idx) => {
                  if (model.captions.highlightActiveWord && idx === 0) {
                    const { active, rest } = splitHighlightWord(line);
                    if (active) {
                      return (
                        <span
                          key={`${idx}-${line}`}
                          className="video-reframe-caption-line"
                        >
                          <span className="video-reframe-caption-active">
                            {active}
                          </span>
                          {rest}
                        </span>
                      );
                    }
                  }
                  return (
                    <span
                      key={`${idx}-${line}`}
                      className="video-reframe-caption-line"
                    >
                      {line}
                    </span>
                  );
                })}
              </div>
            ) : null}
          </div>
        </div>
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
        {model.shotFraming !== undefined ? (
          <output className="video-reframe-readout">
            {model.shotFraming
              ? `Shot ${model.shotFraming.aspect} framing: cx=${model.shotFraming.cx.toFixed(2)} cy=${model.shotFraming.cy.toFixed(2)} zoom=${model.shotFraming.zoom.toFixed(2)}x`
              : `No ${model.aspect} framing on this shot. It uses the camera's.`}
          </output>
        ) : null}
      </div>

      {model.autoResult ? (
        <div className="video-reframe-row" role="status">
          <Pill tone={model.autoResult.split_recommended ? "warning" : "ok"}>
            {model.autoApplied ? "Auto-frame applied" : "Auto-frame preview"}
          </Pill>
          <span className="video-reframe-readout">
            {`${model.autoResult.face_frames}/${model.autoResult.sampled_frames} faces · confidence ${Math.round(model.autoResult.confidence * 100)}%`}
          </span>
          {model.autoResult.split_recommended ? (
            <Pill tone="warning">Split view suggested</Pill>
          ) : null}
        </div>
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

      <InlineError message={model.error ?? previewError} />
    </section>
  );
}

export type VideoReframePanelProps = {
  readonly initialCameraId?: string | null;
  readonly initialShotId?: string | null;
  readonly onSelectCamera?: (cameraId: string) => void;
  readonly onSelectShot?: (shotId: string) => void;
  readonly emptyFallback?: ReactNode;
};

function VideoReframePanelHost({
  projectPath,
  initialCameraId,
  initialShotId,
  onSelectCamera,
  onSelectShot,
  emptyFallback,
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
  const { timelines, error: previewError } = useCameraTimelines(
    model.visible && selectedQuickFp !== null,
    projectPath,
    model.cameras,
  );
  const shownFiles = useShownFiles(timelines, readPlayheadSec);
  const previewManifest = useVideoReframePreview({
    enabled: model.visible,
    projectPath,
    quickFp:
      (selectedCam && shownFiles[selectedCam.camera_id]) ?? selectedQuickFp,
  });
  return (
    <VideoReframePanelView
      model={model}
      previewManifest={previewManifest}
      previewError={previewError}
      previewTimeline={
        timelines && model.selectedCameraId !== null
          ? timelines[model.selectedCameraId]
          : null
      }
      emptyFallback={emptyFallback}
    />
  );
}

/**
 * Host-only Video Reframe & Captions panel: renders nothing when video is
 * disabled, for guests, on Home, or on audio-only episodes without `emptyFallback`.
 */
export function VideoReframePanel({
  initialCameraId,
  initialShotId,
  onSelectCamera,
  onSelectShot,
  emptyFallback,
}: VideoReframePanelProps = {}) {
  const hostPath = useHostVideoProjectPath();
  return hostPath !== null ? (
    <VideoReframePanelHost
      projectPath={hostPath}
      initialCameraId={initialCameraId}
      initialShotId={initialShotId}
      onSelectCamera={onSelectCamera}
      onSelectShot={onSelectShot}
      emptyFallback={emptyFallback}
    />
  ) : null;
}
