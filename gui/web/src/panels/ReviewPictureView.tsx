import { useEffect, useRef, useState } from "react";
import {
  type ReviewPictureModel,
  type SaveDataChoice,
  type UseReviewPictureOptions,
  useReviewPicture,
} from "../hooks/useReviewPicture";
import {
  Button,
  InlineError,
  Pill,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import type { PillTone } from "../ui/pillClassName";
import { formatTimeShort } from "../utils/time";
import type { VideoFrameSourceTier } from "../video/frameSourceTiers";
import type { CommentFrameAttachment } from "../video/reviewPicture";
import { attachVideoElementClockSync } from "./videoElementSync";

const SECTION_LABEL = "Review picture";

const SAVE_DATA_OPTIONS: readonly {
  readonly id: SaveDataChoice;
  readonly label: string;
}[] = [
  { id: "auto", label: "Auto" },
  { id: "save_data", label: "Save data" },
  { id: "show_picture", label: "Show picture" },
  { id: "off", label: "Off" },
];

export type ReviewPictureAspect = "16:9" | "9:16" | "1:1" | "4:5";

function tierPillLabel(tier: VideoFrameSourceTier | "none"): string {
  if (tier === "proxy_360p") return "360p";
  if (tier === "proxy_540p") return "540p";
  if (tier === "full_res_still") return "Still";
  if (tier === "sprite_scrub") return "Sprites";
  return "Audio only";
}

function tierPillTone(tier: VideoFrameSourceTier | "none"): PillTone {
  if (tier === "proxy_360p" || tier === "proxy_540p") return "ok";
  if (tier === "full_res_still" || tier === "sprite_scrub") return "neutral";
  return "warning";
}

function isProxyVideoTier(tier: string): boolean {
  return tier === "proxy_360p" || tier === "proxy_540p";
}

function emptyStageCopy(model: ReviewPictureModel): string {
  if (model.waitingForPlay) return "Press Play to see the picture.";
  if (model.pictureGap) return "No picture here; audio continues.";
  return "Video paused to save bandwidth; audio continues unaffected.";
}

function ReviewPictureVideo({
  uri,
  segmentStartSec,
  segmentEndSec,
  mediaStartSec,
  mediaRate,
  onLoadedData,
  onError,
}: {
  readonly uri: string;
  readonly segmentStartSec: number;
  readonly segmentEndSec?: number;
  readonly mediaStartSec?: number;
  readonly mediaRate?: number;
  readonly onLoadedData: () => void;
  readonly onError: () => void;
}) {
  const videoRef = useRef<HTMLVideoElement | null>(null);

  useEffect(() => {
    const video = videoRef.current;
    if (!video) {
      return undefined;
    }
    return attachVideoElementClockSync(video, {
      segmentStartSec,
      segmentEndSec,
      mediaStartSec,
      mediaRate,
    });
  }, [mediaRate, mediaStartSec, segmentEndSec, segmentStartSec, uri]);

  return (
    <video
      ref={videoRef}
      className="review-picture-media"
      src={uri}
      muted
      playsInline
      preload="metadata"
      aria-hidden="true"
      tabIndex={-1}
      data-media-kind="video"
      onLoadedData={onLoadedData}
      onError={onError}
    />
  );
}

function stageClassName(
  aspectRatio: ReviewPictureAspect,
  hasMedia: boolean,
): string {
  const base =
    aspectRatio === "9:16"
      ? "review-picture-stage review-picture-stage--9-16"
      : aspectRatio === "1:1"
        ? "review-picture-stage review-picture-stage--1-1"
        : aspectRatio === "4:5"
          ? "review-picture-stage review-picture-stage--4-5"
          : "review-picture-stage";
  return hasMedia ? `${base} review-picture-stage--media` : base;
}

export function ReviewPictureBody({
  model,
  onAttachFrame,
  onVideoError,
  canAttachFrame = true,
  currentTimeSec,
  getCurrentTimeSec,
  aspectRatio = "16:9",
  headingLevel = 3,
}: {
  readonly model: ReviewPictureModel;
  readonly onAttachFrame?: (attachment: CommentFrameAttachment) => void;
  readonly onVideoError?: () => void;
  readonly canAttachFrame?: boolean;
  readonly currentTimeSec?: number;
  readonly getCurrentTimeSec?: () => number;
  readonly aspectRatio?: ReviewPictureAspect;
  readonly headingLevel?: 2 | 3;
}) {
  const {
    tierSelection,
    activeEntry,
    manifestResolution,
    pinnedUnavailable,
    pictureOff,
  } = model;
  // With no picture on screen there is no size to name, unless the policy chose audio only.
  const shownTier =
    activeEntry?.tier ??
    (model.pictureGap || model.waitingForPlay ? null : tierSelection.tier);
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  const [retryAttempt, setRetryAttempt] = useState(0);

  // A failure ends with the picture it was about, so the same file is tried again later.
  if (failedUrl !== null && activeEntry === null) setFailedUrl(null);
  const mediaFailed = activeEntry !== null && failedUrl === activeEntry.uri;
  const activeIsStill = activeEntry?.tier === "full_res_still";
  const activeIsVideo =
    activeEntry !== null && isProxyVideoTier(activeEntry.tier);
  const hasMedia =
    !pinnedUnavailable &&
    activeEntry !== null &&
    !mediaFailed &&
    (activeIsStill || activeIsVideo);

  const attachDisabledReason = pinnedUnavailable
    ? "Pinned review version is unavailable."
    : pictureOff
      ? "Turn the picture on to attach a frame."
      : !activeEntry && !model.waitingForPlay
        ? "No safe review frame is available."
        : undefined;

  return (
    <section className="review-picture-panel" aria-label={SECTION_LABEL}>
      <div className="review-picture-header">
        <div className="review-picture-row">
          {headingLevel === 2 ? (
            <h2 className="review-picture-title">{SECTION_LABEL}</h2>
          ) : (
            <h3 className="review-picture-title">{SECTION_LABEL}</h3>
          )}
          {pictureOff || shownTier === null ? null : (
            <Pill tone={tierPillTone(shownTier)}>
              {tierPillLabel(shownTier)}
            </Pill>
          )}
          {manifestResolution?.mode === "frozen" ? (
            <Pill tone={manifestResolution.ok ? "neutral" : "warning"}>
              {manifestResolution.ok
                ? (manifestResolution.versionLabel ??
                  manifestResolution.versionId ??
                  "Pinned cut")
                : "Pinned version unavailable"}
            </Pill>
          ) : null}
        </div>
        <SegmentedControl label="Data saver mode" role="radiogroup">
          {SAVE_DATA_OPTIONS.map((option) => (
            <ToggleButton
              key={option.id}
              quiet
              role="radio"
              aria-checked={model.saveDataChoice === option.id}
              pressed={model.saveDataChoice === option.id}
              onClick={() => model.setSaveDataChoice(option.id)}
            >
              {option.label}
            </ToggleButton>
          ))}
        </SegmentedControl>
      </div>

      {pictureOff ? (
        <p className="review-picture-notice">
          Picture is off. Audio plays as usual.
        </p>
      ) : (
        <div className={stageClassName(aspectRatio, hasMedia)}>
          {pinnedUnavailable ? (
            <p className="review-picture-notice">
              Pinned review cut is unavailable; audio review stays active.
            </p>
          ) : hasMedia && activeEntry && activeIsStill ? (
            <img
              key={retryAttempt}
              className="review-picture-media"
              src={activeEntry.uri}
              alt=""
              decoding="async"
              data-media-kind="still"
              onLoad={() => {
                if (failedUrl !== null) setFailedUrl(null);
              }}
              onError={() => setFailedUrl(activeEntry.uri)}
            />
          ) : hasMedia && activeEntry && activeIsVideo ? (
            <ReviewPictureVideo
              key={retryAttempt}
              uri={activeEntry.uri}
              segmentStartSec={activeEntry.startSec ?? 0}
              segmentEndSec={activeEntry.endSec}
              mediaStartSec={activeEntry.mediaStartSec}
              mediaRate={activeEntry.mediaRate}
              onLoadedData={() => {
                if (failedUrl !== null) setFailedUrl(null);
              }}
              onError={() => {
                setFailedUrl(activeEntry.uri);
                onVideoError?.();
              }}
            />
          ) : mediaFailed ? (
            <>
              <p className="review-picture-notice" role="status">
                Picture couldn&apos;t load; audio review stays active.
              </p>
              <Button
                onClick={() => {
                  setFailedUrl(null);
                  setRetryAttempt((n) => n + 1);
                }}
              >
                Retry picture
              </Button>
            </>
          ) : (
            <p className="review-picture-notice">{emptyStageCopy(model)}</p>
          )}
        </div>
      )}

      {canAttachFrame ? (
        <div className="review-picture-row">
          <Button
            disabledReason={attachDisabledReason}
            onClick={() => {
              const captureSec = currentTimeSec ?? getCurrentTimeSec?.();
              const attached = model.attachFrameAnchor(captureSec);
              if (attached) onAttachFrame?.(attached);
            }}
          >
            Attach frame to comment
          </Button>
        </div>
      ) : null}

      {model.lastAttachment ? (
        <p className="review-picture-meta" role="status">
          {`Attached the frame at ${formatTimeShort(model.lastAttachment.timelineSec)}.`}
        </p>
      ) : null}

      <InlineError message={model.error} />
    </section>
  );
}

export type ReviewPictureViewProps = UseReviewPictureOptions & {
  readonly onAttachFrame?: (attachment: CommentFrameAttachment) => void;
  readonly onVideoError?: () => void;
  readonly canAttachFrame?: boolean;
  readonly currentTimeSec?: number;
  readonly getCurrentTimeSec?: () => number;
  readonly aspectRatio?: ReviewPictureAspect;
  readonly headingLevel?: 2 | 3;
};

/**
 * `PODCAST_VIDEO`-gated Review-with-Picture view: renders nothing on
 * audio-only reviews, when video/picture is disabled, or when no safe guest
 * video entry survives sanitization.
 */
export function ReviewPictureView(props: ReviewPictureViewProps) {
  const {
    onAttachFrame,
    onVideoError,
    canAttachFrame = true,
    currentTimeSec,
    getCurrentTimeSec,
    aspectRatio,
    headingLevel = 3,
    ...hookOptions
  } = props;
  const model = useReviewPicture(hookOptions);
  if (!model.visible) {
    if (
      !hookOptions.videoEnabled ||
      !hookOptions.pictureEnabled ||
      !model.error
    ) {
      return null;
    }
    return (
      <section className="review-picture-panel" aria-label={SECTION_LABEL}>
        <InlineError message={model.error} />
      </section>
    );
  }
  return (
    <ReviewPictureBody
      model={model}
      onAttachFrame={onAttachFrame}
      onVideoError={onVideoError}
      canAttachFrame={canAttachFrame}
      currentTimeSec={currentTimeSec}
      getCurrentTimeSec={getCurrentTimeSec}
      aspectRatio={aspectRatio}
      headingLevel={headingLevel}
    />
  );
}
