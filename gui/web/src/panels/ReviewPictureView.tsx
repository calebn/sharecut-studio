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
import type { VideoFrameSourceTier } from "../video/frameSourceTiers";
import type { CommentFrameAttachment } from "../video/reviewPicture";

const SECTION_LABEL = "Review picture";

const SAVE_DATA_OPTIONS: readonly {
  readonly id: SaveDataChoice;
  readonly label: string;
}[] = [
  { id: "auto", label: "Auto" },
  { id: "save_data", label: "Save data" },
  { id: "show_picture", label: "Show picture" },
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

function stageClassName(aspectRatio: ReviewPictureAspect): string {
  if (aspectRatio === "9:16") {
    return "review-picture-stage review-picture-stage--9-16";
  }
  if (aspectRatio === "1:1") {
    return "review-picture-stage review-picture-stage--1-1";
  }
  if (aspectRatio === "4:5") {
    return "review-picture-stage review-picture-stage--4-5";
  }
  return "review-picture-stage";
}

export function ReviewPictureBody({
  model,
  onAttachFrame,
  canAttachFrame = true,
  currentTimeSec,
  getCurrentTimeSec,
  aspectRatio = "16:9",
  headingLevel = 3,
}: {
  readonly model: ReviewPictureModel;
  readonly onAttachFrame?: (attachment: CommentFrameAttachment) => void;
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
    sanitizedManifest,
  } = model;

  const attachDisabledReason = pinnedUnavailable
    ? "Pinned review version is unavailable."
    : !activeEntry && !sanitizedManifest?.availableTiers.fullResStill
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
          <Pill tone={tierPillTone(tierSelection.tier)}>
            {tierPillLabel(tierSelection.tier)}
          </Pill>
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

      <div
        className={stageClassName(aspectRatio)}
        aria-label="Sanitized review picture stage"
      >
        {pinnedUnavailable ? (
          <p className="review-picture-notice">
            Pinned review cut is unavailable; audio review stays active.
          </p>
        ) : activeEntry ? (
          <>
            <p className="review-picture-meta">{activeEntry.uri}</p>
            <p className="review-picture-notice">
              {`Active tier: ${tierPillLabel(tierSelection.tier)}${tierSelection.saveData ? " (Data Saver)" : ""}`}
            </p>
          </>
        ) : (
          <p className="review-picture-notice">
            Video paused to save bandwidth; audio continues unaffected.
          </p>
        )}
      </div>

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
          {`Attached frame @ ${model.lastAttachment.timelineSec.toFixed(2)}s (${model.lastAttachment.manifestVersion}): ${model.lastAttachment.thumbnailStillKey}`}
        </p>
      ) : null}

      <InlineError message={model.error} />
    </section>
  );
}

export type ReviewPictureViewProps = UseReviewPictureOptions & {
  readonly onAttachFrame?: (attachment: CommentFrameAttachment) => void;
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
      canAttachFrame={canAttachFrame}
      currentTimeSec={currentTimeSec}
      getCurrentTimeSec={getCurrentTimeSec}
      aspectRatio={aspectRatio}
      headingLevel={headingLevel}
    />
  );
}
