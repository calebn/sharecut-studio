import { useShallow } from "zustand/react/shallow";
import { useModels } from "../models";
import { isGuestSession } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import type { GuestReviewPicturePayload } from "../types/project";
import type { MonitorDeviceClass } from "../video/frameSourceTiers";
import {
  mapReviewShareToPicture,
  readNavigatorConnectionSignals,
} from "../video/mapReviewShareToPicture";
import type { CommentFrameAttachment } from "../video/reviewPicture";
import {
  type ReviewPictureAspect,
  ReviewPictureView,
} from "./ReviewPictureView";

export type GuestReviewPictureProps = {
  readonly guestShare?: boolean;
  readonly videoEnabled?: boolean;
  readonly reviewPictureOverride?: GuestReviewPicturePayload | null;
  readonly deviceClass?: MonitorDeviceClass;
  readonly headingLevel?: 2 | 3;
  readonly quantizedTimeSec?: number;
  readonly currentTimeSec?: number;
  readonly aspectRatio?: ReviewPictureAspect;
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
  onAttachFrame,
}: GuestReviewPictureProps) {
  const modelsVideo = useModels().video;
  const {
    projectPath,
    guestMode,
    shareCapabilities,
    frozenReview,
    projectReviewPicture,
  } = useDawStore(
    useShallow((s) => ({
      projectPath: s.projectPath,
      guestMode: s.guestMode,
      shareCapabilities: s.shareCapabilities,
      frozenReview: s.frozenReview,
      projectReviewPicture: s.project?.review_picture ?? null,
    })),
  );

  const isGuest = isGuestSession(projectPath, guestMode, guestShare);
  const effectiveVideoEnabled = videoEnabled ?? modelsVideo;
  const payload =
    reviewPictureOverride !== undefined
      ? reviewPictureOverride
      : projectReviewPicture;

  if (!isGuest || !effectiveVideoEnabled || !payload?.manifest) {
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
    egressExhausted: payload.egressExhausted,
    cameraId: payload.cameraId,
    quantizedTimeSec,
    sourceSec: currentTimeSec,
    online: net.online,
  });

  if (!mapped.videoEnabled || !mapped.pictureEnabled || !mapped.rawManifest) {
    return null;
  }

  return (
    <ReviewPictureView
      headingLevel={headingLevel}
      aspectRatio={aspectRatio}
      currentTimeSec={currentTimeSec}
      onAttachFrame={onAttachFrame}
      {...mapped}
    />
  );
}
