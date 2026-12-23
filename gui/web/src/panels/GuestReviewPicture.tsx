import { useMemo } from "react";
import { useShallow } from "zustand/react/shallow";
import { loadReviewVersionStatus } from "../api";
import {
  usePlaybackStarted,
  useQuantizedPlayheadSec,
} from "../hooks/useQuantizedPlayheadSec";
import { useModels } from "../models";
import { canComment, isGuestSession, shareTokenFromKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { useGuestReviewPictureSeed } from "../state/reviewPictureSync";
import type { GuestReviewPicturePayload } from "../types/project";
import type { MonitorDeviceClass } from "../video/frameSourceTiers";
import {
  isDeliverListenShare,
  mapReviewShareToPicture,
  readNavigatorConnectionSignals,
  reviewPictureEdges,
} from "../video/mapReviewShareToPicture";
import { pictureRuns, pictureSec } from "../video/pictureClock";
import type { CommentFrameAttachment } from "../video/reviewPicture";
import {
  type ReviewPictureAspect,
  ReviewPictureView,
} from "./ReviewPictureView";

/** The picture is the one on screen, which a suggestion's before or after moves too. */
function readFrameSec(): number {
  const transport = useDawStore.getState();
  return transport.sourcePreview && pictureRuns(transport)
    ? pictureSec()
    : transport.playheadSec;
}

/** A video the host no longer sends: the link's view says why, such as its traffic limit. */
function refreshPicture(projectPath: string): void {
  const token = shareTokenFromKey(projectPath);
  // Offline or revoked, the page keeps what it has and offers Retry.
  if (token) loadReviewVersionStatus(token).catch(() => undefined);
}

export type GuestReviewPictureProps = {
  readonly guestShare?: boolean;
  readonly videoEnabled?: boolean;
  readonly reviewPictureOverride?: GuestReviewPicturePayload | null;
  readonly deviceClass?: MonitorDeviceClass;
  readonly headingLevel?: 2 | 3;
  readonly quantizedTimeSec?: number;
  readonly currentTimeSec?: number;
  readonly aspectRatio?: ReviewPictureAspect;
  readonly canAttachFrame?: boolean;
  readonly onAttachFrame?: (attachment: CommentFrameAttachment) => void;
};

/**
 * Shared `PODCAST_VIDEO`-gated Review-with-Picture mount for Guest Review
 * (`VID-17` Slice 2). Renders `null` with zero extra DOM nodes, storage reads,
 * or network calls on host sessions, audio-only reviews, Deliver Listen links,
 * or when `PODCAST_VIDEO` / picture / safe manifest entries are absent.
 */
export function GuestReviewPicture({
  guestShare = false,
  videoEnabled,
  reviewPictureOverride,
  deviceClass = "desktop",
  headingLevel = 2,
  quantizedTimeSec,
  currentTimeSec,
  aspectRatio,
  canAttachFrame,
  onAttachFrame,
}: GuestReviewPictureProps) {
  const modelsVideo = useModels().video;
  const {
    projectPath,
    guestMode,
    shareCapabilities,
    frozenReview,
    projectReviewPicture,
    shareVideoEnabled,
  } = useDawStore(
    useShallow((s) => ({
      projectPath: s.projectPath,
      guestMode: s.guestMode,
      shareCapabilities: s.shareCapabilities,
      frozenReview: s.frozenReview,
      projectReviewPicture: s.project?.review_picture ?? null,
      shareVideoEnabled: s.shareVideoEnabled,
    })),
  );

  const bootstrapReviewPicture = useGuestReviewPictureSeed(projectPath);
  const isGuest = isGuestSession(projectPath, guestMode, guestShare);
  const effectiveVideoEnabled =
    videoEnabled ?? (isGuest ? shareVideoEnabled || modelsVideo : modelsVideo);
  const payload =
    reviewPictureOverride !== undefined
      ? reviewPictureOverride
      : (projectReviewPicture ?? bootstrapReviewPicture);
  const deliverListen = isDeliverListenShare(
    guestMode,
    shareCapabilities,
    payload?.deliver_listen,
  );
  const frozenMissingPin = frozenReview === true && !payload?.pinnedVersion;
  const isEligible =
    isGuest &&
    effectiveVideoEnabled &&
    payload?.manifest != null &&
    payload.enabled !== false &&
    !deliverListen &&
    !frozenMissingPin;
  const manifest = payload?.manifest;
  const edges = useMemo(() => reviewPictureEdges(manifest), [manifest]);
  const started = usePlaybackStarted(isEligible, projectPath);
  const resolvedQuantizedTimeSec = useQuantizedPlayheadSec(
    isEligible,
    quantizedTimeSec ?? currentTimeSec,
    edges,
  );

  if (!isEligible || !payload?.manifest) {
    return null;
  }

  const net = readNavigatorConnectionSignals();
  const mapped = mapReviewShareToPicture({
    videoEnabled: effectiveVideoEnabled,
    pictureEnabled: payload.enabled,
    deliverListen: payload.deliver_listen,
    guestMode,
    shareCapabilities,
    projectPath,
    rawManifest: payload.manifest,
    pinnedVersion: payload.pinnedVersion,
    versionedManifests: payload.versionedManifests,
    frozenReview,
    bandwidthMbps: net.bandwidthMbps,
    egressBudget: payload.egressBudget,
    deviceClass,
    networkSaveData: net.networkSaveData,
    effectiveType: net.effectiveType,
    metered: net.metered,
    egressExhausted: payload.egressExhausted,
    cameraId: payload.cameraId,
    quantizedTimeSec: resolvedQuantizedTimeSec,
    sourceSec: currentTimeSec,
    online: net.online,
  });

  if (!mapped.videoEnabled || !mapped.pictureEnabled || !mapped.rawManifest) {
    return null;
  }

  const allowAttachFrame =
    canAttachFrame ??
    (onAttachFrame !== undefined ||
      canComment(projectPath, guestMode, shareCapabilities));

  return (
    <ReviewPictureView
      headingLevel={headingLevel}
      aspectRatio={aspectRatio ?? payload.aspectRatio}
      currentTimeSec={currentTimeSec}
      getCurrentTimeSec={
        currentTimeSec === undefined ? readFrameSec : undefined
      }
      canAttachFrame={allowAttachFrame}
      onAttachFrame={onAttachFrame}
      onVideoError={() => refreshPicture(projectPath)}
      started={started || (currentTimeSec ?? quantizedTimeSec ?? 0) > 0}
      {...mapped}
    />
  );
}
