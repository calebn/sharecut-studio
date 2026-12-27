import {
  type CSSProperties,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type {
  CaptionFormat,
  CropReframeAspect,
  VideoManifestResponse,
} from "../api";
import { useRestoreButtonFocus } from "../hooks/useRestoreButtonFocus";
import {
  useVideoReframe,
  type VideoReframeModel,
} from "../hooks/useVideoReframe";
import { useVideoReframePreview } from "../hooks/useVideoReframePreview";
import { useGrab } from "../system/useGrab";
import type { ProgramShotView } from "../types/project.generated";
import {
  Button,
  InlineError,
  Pill,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { plural } from "../utils/format";
import { isOff } from "../utils/isOff";
import { formatSpanShort, spanLabels } from "../utils/time";
import { cropPlace, toastCopy } from "../utils/toastCatalog";
import { cameraName } from "../video/cameraNames";
import {
  CAPTION_STYLES,
  canMarkWord,
  MAX_CAPTION_LINES,
  MIN_CAPTION_LINES,
} from "../video/captionPreview";
import { selectFrameSourceTier } from "../video/frameSourceTiers";
import { availableTiersFor } from "../video/monitorHelpers";
import type { MonitorSlotMediaInput } from "../video/monitorSlotMedia";
import {
  type CropSharpness,
  MAX_ZOOM,
  MIN_ZOOM,
  type NormalizedFrameBox,
} from "../video/videoReframeMath";
import { FaceModelNeed } from "./FaceModelNeed";
import { ReframeCaptionFile } from "./ReframeCaptionFile";
import { ReframeCaptionPicture } from "./ReframeCaptionPicture";
import { useHostVideoProjectPath } from "./useHostVideoProjectPath";
import { VideoColorsField } from "./VideoColorsField";
import { VideoFontField } from "./VideoFontField";
import { VideoMonitorSlotMedia } from "./VideoMonitorSlotMedia";

const SECTION_LABEL = "Video reframe and captions";
const ASPECT_OPTIONS: readonly CropReframeAspect[] = [
  "16:9",
  "9:16",
  "1:1",
  "4:5",
];
const FORMAT_OPTIONS: readonly {
  readonly id: CaptionFormat;
  readonly label: string;
}[] = [
  { id: "ass", label: "ASS" },
  { id: "srt", label: "SRT" },
  { id: "vtt", label: "VTT" },
];
const NO_MARK_REASON = "SRT and VTT files can't mark a word. Choose ASS.";
const FOUR_FIVE_REASON = "4:5 uses the 9:16 crop. Change that one instead.";

/** Why no shot can be framed, or undefined when one can. */
function noShotReason(model: VideoReframeModel): string | undefined {
  if (model.shotFraming !== undefined) return undefined;
  return model.playheadShot
    ? "The shot at the playhead is from another camera. Pick a shot here."
    : "No shot at the playhead. Pick a shot here or move the playhead.";
}

function dragHint(
  model: VideoReframeModel,
  shotLabel: string | undefined,
  canMove: boolean,
): string {
  if (!canMove) return "The crop fills the picture. Zoom in to drag it.";
  if (!model.wireAspectSupported) {
    return `Dragging moves this preview only. ${FOUR_FIVE_REASON}`;
  }
  const dragging = model.dragTarget.from !== null;
  const start = dragging ? "Let go" : "Drag";
  const others = "the camera's shots that have no crop of their own";
  if (shotLabel === undefined) return `${start} to frame ${others}.`;
  const shot = dragging ? `the shot ${shotLabel}` : "this shot";
  return `${start} to frame ${shot}. Hold Shift to frame ${others}.`;
}

function sharpnessLine({ crop, target, enlarged, soft }: CropSharpness) {
  const exportSize = `for a ${target.width} × ${target.height} export`;
  return soft
    ? `Soft: enlarged ${Number(enlarged.toFixed(1))} times ${exportSize}`
    : `Sharp: ${crop.width} × ${crop.height} pixels ${exportSize}`;
}

function cropBoxStyle(box: NormalizedFrameBox): CSSProperties {
  return {
    "--crop-left": `${(box.x * 100).toFixed(2)}%`,
    "--crop-top": `${(box.y * 100).toFixed(2)}%`,
    "--crop-width": `${(box.w * 100).toFixed(2)}%`,
    "--crop-height": `${(box.h * 100).toFixed(2)}%`,
  } as CSSProperties;
}

type CropStep = {
  readonly label: string;
  /** Why it can go no further. */
  readonly limit: string | undefined;
  readonly step: () => void;
};

/** Two buttons that step a value. One that reaches its limit gives the focus to the other. */
function StepPair({
  less,
  more,
  children,
}: {
  readonly less: CropStep;
  readonly more: CropStep;
  readonly children?: ReactNode;
}) {
  const lessRef = useRef<HTMLButtonElement>(null);
  const moreRef = useRef<HTMLButtonElement>(null);
  const steppedRef = useRef<HTMLButtonElement | null>(null);
  useLayoutEffect(() => {
    const stepped = steppedRef.current;
    steppedRef.current = null;
    if (!stepped || !isOff(stepped)) return;
    const active = document.activeElement;
    if (active !== stepped && active !== document.body) return;
    (stepped === lessRef.current ? moreRef : lessRef).current?.focus();
  });
  const button = (
    { label, limit, step }: CropStep,
    ref: RefObject<HTMLButtonElement | null>,
  ) => (
    <Button
      ref={ref}
      disabledReason={limit}
      onClick={() => {
        steppedRef.current = ref.current;
        step();
      }}
    >
      {label}
    </Button>
  );
  return (
    <>
      {button(less, lessRef)}
      {children}
      {button(more, moreRef)}
    </>
  );
}

export function VideoReframePanelView({
  projectPath,
  model,
  previewManifest = null,
  emptyFallback,
}: {
  readonly projectPath: string;
  readonly model: VideoReframeModel;
  readonly previewManifest?: VideoManifestResponse | null;
  readonly emptyFallback?: ReactNode;
}) {
  const shotSelectId = useId();
  const hintId = useId();
  const pictureRef = useRef<HTMLDivElement>(null);
  const [captionMissed, setCaptionMissed] = useState(false);
  const shiftRef = useRef(false);
  const canMoveCrop = model.cropBox.w < 1 || model.cropBox.h < 1;
  const grab = useGrab<null>({
    axis: "both",
    canGrab: (_grip, event) => canMoveCrop && event.button === 0,
    onStart: () => {
      model.startCropDrag();
      return undefined;
    },
    onMove: (_grip, { dx, dy }) => {
      const picture = pictureRef.current?.getBoundingClientRect();
      if (!picture?.width || !picture.height) return;
      model.moveCropDrag(dx / picture.width, dy / picture.height);
    },
    onEnd: (_grip, committed) => {
      const saveTo = shiftRef.current ? "camera" : "shot";
      void model.endCropDrag(committed ? saveTo : null);
    },
  });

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
      timeline: model.previewTimeline,
      tierDecision,
    };
  }, [previewManifest, model.previewTimeline]);

  const hasPreviewMedia =
    previewEntry !== undefined &&
    (previewEntry.tierDecision.tier === "full_res_still" ||
      previewEntry.tierDecision.tier === "proxy_540p" ||
      previewEntry.tierDecision.tier === "proxy_360p" ||
      previewEntry.tierDecision.tier === "proxy_1080p_local");

  const shotShown =
    model.shots.find((shot) => shot.id === model.selectedShotId) ??
    model.playheadShot;
  const captionsFromSec = shotShown?.start ?? 0;

  const shotLabels = useMemo(() => spanLabels(model.shots), [model.shots]);
  const labelOf = (shot: ProgramShotView) =>
    shotLabels.get(shot) ?? formatSpanShort(shot);

  const [working, setWorking] = useState(false);
  const pressedRef = useRef<HTMLElement | null>(null);
  const refreshRef = useRef<HTMLButtonElement>(null);
  useRestoreButtonFocus(working, pressedRef, refreshRef);
  /** Runs what `button` starts, and gives it the focus back. Retry goes, so Refresh gets it. */
  const work = (button: HTMLElement | null, action: () => Promise<void>) => {
    pressedRef.current = button;
    setWorking(true);
    void action().finally(() => setWorking(false));
  };

  const handlePreviewKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (grab.dragging()) {
      event.preventDefault();
      event.stopPropagation();
      return;
    }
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
              ref={refreshRef}
              disabledReason={model.loading ? "Refreshing cameras." : undefined}
              onClick={() => work(null, model.refresh)}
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
  const fourFiveReason = model.wireAspectSupported
    ? undefined
    : FOUR_FIVE_REASON;
  /** Not each step of a drag: the saved crop is spoken once, when it is let go. */
  const spoken = model.dragTarget.from ?? model.framing;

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
                  {cameraName(cam, model.cameras)}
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
            ref={refreshRef}
            disabledReason={
              model.busy
                ? BUSY_REASON
                : model.loading
                  ? "Refreshing cameras."
                  : undefined
            }
            onClick={() => work(null, model.refresh)}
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
          <VideoMonitorSlotMedia entry={previewEntry} fit="contain" />
        ) : null}
        <div
          ref={pictureRef}
          className="video-reframe-crop-focus"
          role="slider"
          aria-label="Crop frame controls"
          aria-roledescription="crop frame"
          aria-valuemin={0}
          aria-valuemax={1}
          aria-valuenow={spoken.cx}
          aria-describedby={hintId}
          aria-valuetext={toastCopy(
            "framing.crop",
            spoken.cx,
            spoken.cy,
            spoken.zoom,
          )}
          aria-keyshortcuts="ArrowLeft ArrowRight ArrowUp ArrowDown Shift+ArrowLeft Shift+ArrowRight Shift+ArrowUp Shift+ArrowDown Equal Plus Minus 0"
          tabIndex={0}
          onKeyDown={handlePreviewKeyDown}
        >
          <div
            className="video-reframe-crop-box"
            data-movable={canMoveCrop ? "true" : undefined}
            style={cropBoxStyle(model.cropBox)}
            onPointerDown={(event) => grab.press(null, event)}
            onPointerMove={grab.move}
            onPointerUp={(event) => {
              shiftRef.current = event.shiftKey;
              grab.up(event);
            }}
            onPointerCancel={grab.cancel}
            onLostPointerCapture={grab.cancel}
          >
            {model.captions.enabled ? (
              <ReframeCaptionPicture
                projectPath={projectPath}
                aspect={model.aspect}
                fromSec={captionsFromSec}
                captions={model.captions}
                onMissed={setCaptionMissed}
              />
            ) : null}
          </div>
        </div>
      </div>

      <p id={hintId} className="video-reframe-meta">
        {dragHint(
          model,
          model.dragTarget.shot ? labelOf(model.dragTarget.shot) : undefined,
          canMoveCrop,
        )}
      </p>

      <div className="video-reframe-row">
        <span className="video-reframe-readout">
          {toastCopy(
            "framing.crop",
            model.framing.cx,
            model.framing.cy,
            model.framing.zoom,
          )}
        </span>
        {model.sharpness ? (
          <Pill tone={model.sharpness.soft ? "warning" : "ok"}>
            {sharpnessLine(model.sharpness)}
          </Pill>
        ) : null}
        {model.sharpness4k ? (
          <Pill tone="neutral">{sharpnessLine(model.sharpness4k)}</Pill>
        ) : null}
      </div>

      <div className="video-reframe-row">
        <SegmentedControl label="Change the crop of">
          <ToggleButton
            quiet
            pressed={model.cropTarget === "shot"}
            disabledReason={noShotReason(model)}
            onClick={() => model.setCropTarget("shot")}
          >
            This shot
          </ToggleButton>
          <ToggleButton
            quiet
            pressed={model.cropTarget === "camera"}
            onClick={() => model.setCropTarget("camera")}
          >
            Whole camera
          </ToggleButton>
        </SegmentedControl>
        <StepPair
          less={{
            label: "Nudge left",
            limit:
              model.framing.cx <= 0
                ? "The crop is at the left edge."
                : undefined,
            step: () => model.nudgeCenter(-0.05, 0),
          }}
          more={{
            label: "Nudge right",
            limit:
              model.framing.cx >= 1
                ? "The crop is at the right edge."
                : undefined,
            step: () => model.nudgeCenter(0.05, 0),
          }}
        />
        <StepPair
          less={{
            label: "Nudge up",
            limit:
              model.framing.cy <= 0
                ? "The crop is at the top edge."
                : undefined,
            step: () => model.nudgeCenter(0, -0.05),
          }}
          more={{
            label: "Nudge down",
            limit:
              model.framing.cy >= 1
                ? "The crop is at the bottom edge."
                : undefined,
            step: () => model.nudgeCenter(0, 0.05),
          }}
        />
        <StepPair
          less={{
            label: "Zoom out",
            limit:
              model.framing.zoom <= MIN_ZOOM
                ? "Already zoomed all the way out."
                : undefined,
            step: () => model.stepZoom(-0.25),
          }}
          more={{
            label: "Zoom in",
            limit:
              model.framing.zoom >= MAX_ZOOM
                ? "Already zoomed all the way in."
                : undefined,
            step: () => model.stepZoom(0.25),
          }}
        />
        <Button onClick={model.resetFraming}>Reset framing</Button>
        <Button
          variant="primary"
          disabledReason={model.busy ? BUSY_REASON : noCameraReason}
          onClick={(event) => work(event.currentTarget, model.runAutoReframe)}
        >
          Auto-frame
        </Button>
        <Button
          disabledReason={noCameraReason ?? fourFiveReason}
          onClick={() => void model.clearCameraReframe()}
        >
          Clear camera framing
        </Button>
      </div>

      <div className="video-reframe-row">
        <label className="video-reframe-field" htmlFor={shotSelectId}>
          <span>Shot</span>
          <select
            id={shotSelectId}
            className="video-reframe-input"
            value={model.selectedShotId ?? ""}
            onChange={(event) =>
              model.setSelectedShotId(event.target.value || null)
            }
          >
            <option value="">
              {model.playheadShot
                ? `Shot at the playhead: ${labelOf(model.playheadShot)}`
                : "Shot at the playhead"}
            </option>
            {model.shots.map((shot) => (
              <option key={shot.id} value={shot.id}>
                {labelOf(shot)}
              </option>
            ))}
          </select>
        </label>
        <Button
          disabledReason={noShotReason(model) ?? fourFiveReason}
          onClick={() => void model.clearShotReframe()}
        >
          Clear shot framing
        </Button>
        <span className="video-reframe-readout">
          {noShotReason(model) ??
            (model.shotFraming
              ? `This shot's own ${model.shotFraming.aspect} crop: ${cropPlace(model.shotFraming.cx, model.shotFraming.cy, model.shotFraming.zoom)}`
              : `This shot has no ${model.aspect} crop of its own, so it uses the camera's.`)}
        </span>
      </div>

      {model.autoResult ? (
        <div className="video-reframe-row">
          {model.autoResult.source === "fallback" ? null : (
            <Pill tone={model.autoResult.split_recommended ? "warning" : "ok"}>
              {model.wireAspectSupported
                ? "Auto-frame applied"
                : "Auto-frame preview"}
            </Pill>
          )}
          <span className="video-reframe-readout">
            {toastCopy("framing.autoFound", model.autoResult)}
          </span>
        </div>
      ) : null}
      <FaceModelNeed ask={model.faceModelAsk} />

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
            {CAPTION_STYLES.map((style) => (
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
          <StepPair
            less={{
              label: "-1 line",
              limit:
                model.captions.maxLines <= MIN_CAPTION_LINES
                  ? "Captions take at least 1 line."
                  : undefined,
              step: () => model.stepCaptionsMaxLines(-1),
            }}
            more={{
              label: "+1 line",
              limit:
                model.captions.maxLines >= MAX_CAPTION_LINES
                  ? `Captions take at most ${MAX_CAPTION_LINES} lines.`
                  : undefined,
              step: () => model.stepCaptionsMaxLines(1),
            }}
          >
            <span className="video-reframe-readout">
              {`${model.captions.maxLines} ${plural(model.captions.maxLines, "line")}`}
            </span>
          </StepPair>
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
            disabledReason={
              canMarkWord(model.captions.fmt) ? undefined : NO_MARK_REASON
            }
            onClick={() =>
              model.setHighlightActiveWord(!model.captions.highlightActiveWord)
            }
          >
            Mark the word being said
          </ToggleButton>
          <Button
            disabledReason={model.busy ? BUSY_REASON : undefined}
            onClick={(event) =>
              work(event.currentTarget, model.makeCaptionFile)
            }
          >
            Make caption file
          </Button>
        </div>
        <ReframeCaptionFile
          projectPath={projectPath}
          file={model.captionFile}
        />

        <VideoFontField />
        <VideoColorsField />

        {captionMissed ? (
          <p className="video-reframe-readout" role="status">
            The caption could not be drawn in the crop above.
          </p>
        ) : null}
      </div>

      <InlineError message={model.error ?? model.previewError} />
    </section>
  );
}

export type VideoReframePanelProps = {
  readonly initialCameraId?: string | null;
  readonly initialShotId?: string | null;
  readonly onSelectCamera?: (cameraId: string) => void;
  readonly onSelectShot?: (shotId: string | null) => void;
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
  const model = useVideoReframe({
    enabled: true,
    projectPath,
    initialCameraId,
    initialShotId,
    onSelectCamera,
    onSelectShot,
  });
  const previewManifest = useVideoReframePreview({
    enabled: model.visible,
    projectPath,
    quickFp: model.shownFile,
  });
  return (
    <VideoReframePanelView
      projectPath={projectPath}
      model={model}
      previewManifest={previewManifest}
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
