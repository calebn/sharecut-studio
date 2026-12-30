import { type CSSProperties, useCallback, useState } from "react";
import {
  isProxyVideoTier,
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
import type {
  CommentFrameAttachment,
  GuestManifestEntry,
} from "../video/reviewPicture";
import type { SlotLook } from "../video/slotBuffers";
import { GuestPictureOver } from "./GuestPictureOver";
import { GuestTileVideo } from "./GuestTileVideo";
import { slotLookProps } from "./slotLookProps";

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

export type ReviewPictureAspect = "16:9" | "9:16";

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

function emptyStageCopy(model: ReviewPictureModel): string {
  if (model.waitingForPlay) return "Press Play to see the picture.";
  if (model.pictureGap) return "No picture here; audio continues.";
  return "Video paused to save bandwidth; audio continues unaffected.";
}

const NO_LOOK: SlotLook = { fit: "cover" };

/**
 * The cameras on screen, each in its place and crop. One place for every camera that the show
 * ever has on screen at once, so that a grid that is about to open loads out of sight.
 */
function PictureTiles({
  model,
  failedUrls,
  reloadEpoch,
  onArrive,
  onError,
}: {
  readonly model: ReviewPictureModel;
  readonly failedUrls: readonly string[];
  readonly reloadEpoch: number;
  readonly onArrive: (url: string) => void;
  readonly onError: (entry: GuestManifestEntry) => void;
}) {
  // One notice says it when there is nothing to see at all.
  const anyShown = model.tiles.some(
    ({ entry }) => entry && !failedUrls.includes(entry.uri),
  );
  return Array.from({ length: model.mostTiles }, (_, index) => {
    const tile = model.tiles[index];
    const failed = tile?.entry ? failedUrls.includes(tile.entry.uri) : false;
    const entry = failed ? null : (tile?.entry ?? null);
    const isStill = entry?.tier === "full_res_still";
    return (
      <div
        key={index}
        className="video-monitor-slot"
        data-slot-kind={tile && anyShown ? "camera" : "hidden"}
        style={tile?.slot as CSSProperties | undefined}
      >
        <GuestTileVideo
          tile={index}
          entry={entry && isProxyVideoTier(entry.tier) ? entry : null}
          look={tile?.look ?? NO_LOOK}
          videoAt={model.videoAt}
          reloadEpoch={reloadEpoch}
          onArrive={onArrive}
          onError={() => {
            if (entry) onError(entry);
          }}
        />
        {tile && entry && isStill ? (
          <img
            key={reloadEpoch}
            className="video-monitor-media"
            {...slotLookProps(tile.look)}
            src={entry.uri}
            alt=""
            decoding="async"
            data-media-kind="still"
            onLoad={() => onArrive(entry.uri)}
            onError={() => onError(entry)}
          />
        ) : null}
        {tile && anyShown && !entry ? (
          <p className="review-picture-notice">
            {failed ? "Picture couldn't load" : "No picture here"}
          </p>
        ) : null}
      </div>
    );
  });
}

function stageClassName(
  aspectRatio: ReviewPictureAspect,
  hasMedia: boolean,
): string {
  const base =
    aspectRatio === "9:16"
      ? "review-picture-stage review-picture-stage--9-16"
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
    (model.pictureGap || model.waitingForPlay || model.covered
      ? null
      : tierSelection.tier);
  const [failedUrls, setFailedUrls] = useState<readonly string[]>([]);
  const [retryAttempt, setRetryAttempt] = useState(0);
  const [overMissing, setOverMissing] = useState(0);
  const countMissing = useCallback(
    (more: number) => setOverMissing((count) => count + more),
    [],
  );

  const shownUrls = model.tiles.flatMap(({ entry }) =>
    entry ? [entry.uri] : [],
  );
  // A failure ends with the picture it was about, so the same file is tried again later.
  const failedHere = failedUrls.filter((url) => shownUrls.includes(url));
  if (failedHere.length < failedUrls.length) setFailedUrls(failedHere);
  const mediaFailed = failedHere.length > 0;
  const hasMedia =
    !pinnedUnavailable && shownUrls.some((url) => !failedHere.includes(url));
  // B-roll and stills say for themselves when they can't load.
  const hasPicture = hasMedia || model.covered;

  const attachDisabledReason = pinnedUnavailable
    ? "Pinned review version is unavailable."
    : pictureOff
      ? "Turn the picture on to attach a frame."
      : !activeEntry && !model.waitingForPlay
        ? "No safe review frame is available."
        : undefined;

  const retryButton = (
    <Button
      onClick={() => {
        setFailedUrls([]);
        setRetryAttempt((n) => n + 1);
      }}
    >
      Retry picture
    </Button>
  );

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
        <SegmentedControl
          label="Data saver mode"
          role="radiogroup"
          arrows="focus"
        >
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
        <div className={stageClassName(aspectRatio, hasPicture)}>
          {pinnedUnavailable ? null : (
            <PictureTiles
              model={model}
              failedUrls={failedHere}
              reloadEpoch={retryAttempt}
              onArrive={(arrived) =>
                setFailedUrls((last) =>
                  last.includes(arrived)
                    ? last.filter((url) => url !== arrived)
                    : last,
                )
              }
              onError={({ tier, uri }) => {
                setFailedUrls((last) => [...last, uri]);
                if (isProxyVideoTier(tier)) onVideoError?.();
              }}
            />
          )}
          {pinnedUnavailable || !model.sanitizedManifest ? null : (
            <GuestPictureOver
              over={model.sanitizedManifest}
              aspectRatio={aspectRatio}
              clipAt={model.clipAt}
              clipsHold={model.clipsHold}
              hasCamera={hasMedia}
              onMissing={countMissing}
              reloadEpoch={retryAttempt}
              playheadSec={currentTimeSec}
              onVideoError={onVideoError}
            />
          )}
          {pinnedUnavailable ? (
            <p className="review-picture-notice">
              Pinned review cut is unavailable; audio review stays active.
            </p>
          ) : hasPicture ? null : mediaFailed ? (
            <>
              <p className="review-picture-notice" role="status">
                Picture couldn&apos;t load; audio review stays active.
              </p>
              {retryButton}
            </>
          ) : (
            <p className="review-picture-notice">{emptyStageCopy(model)}</p>
          )}
        </div>
      )}

      {(hasPicture && mediaFailed) || overMissing > 0 ? (
        <div className="review-picture-row">{retryButton}</div>
      ) : null}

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

export type ReviewPictureViewProps = Omit<
  UseReviewPictureOptions,
  "aspectRatio"
> & {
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
  const model = useReviewPicture({ ...hookOptions, aspectRatio });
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
