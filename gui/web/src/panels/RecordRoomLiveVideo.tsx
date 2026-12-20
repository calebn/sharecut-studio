import { useModels } from "../models";
import {
  mapRoomToLiveVideo,
  prefersReducedMotionNow,
  type RecordSnapshot,
  roomHasVideoCapability,
} from "../record";
import type { ViewerWidth } from "../system/roomViewModel";
import { RecordLiveVideoPanel } from "./RecordLiveVideoPanel";

export type RecordRoomLiveVideoProps = {
  readonly snapshot: RecordSnapshot | null;
  readonly localParticipantId?: string | null;
  readonly online?: boolean;
  readonly viewerWidth?: ViewerWidth;
  readonly people?: readonly {
    readonly id?: string;
    readonly speaking?: boolean;
  }[];
  readonly headingLevel?: 2 | 3;
  readonly videoEnabled?: boolean;
  readonly bootstrapCapabilities?: readonly string[] | null;
  readonly bootstrapVideoEnabled?: boolean;
};

/**
 * Shared `PODCAST_VIDEO` + room `video` capability gate (`VID-16` Slice 2)
 * for both Guest/Producer (`GuestRoomApp`) and Host (`RecordStage`) Record
 * rooms. Renders `null` with zero DOM nodes, storage reads, or network calls
 * when either gate is off.
 */
export function RecordRoomLiveVideo({
  snapshot,
  localParticipantId,
  online = true,
  viewerWidth = "desktop",
  people,
  headingLevel = 3,
  videoEnabled,
  bootstrapCapabilities,
  bootstrapVideoEnabled,
}: RecordRoomLiveVideoProps) {
  const modelsVideo = useModels().video;
  const effectiveVideoEnabled =
    videoEnabled ?? (modelsVideo || bootstrapVideoEnabled === true);
  const roomCapabilityVideo = roomHasVideoCapability(
    bootstrapCapabilities ?? snapshot?.capabilities,
    snapshot?.video_enabled,
  );
  if (!snapshot || !effectiveVideoEnabled || !roomCapabilityVideo) {
    return null;
  }

  return (
    <RecordLiveVideoPanel
      headingLevel={headingLevel}
      {...mapRoomToLiveVideo({
        videoEnabled: effectiveVideoEnabled,
        roomCapabilityVideo,
        snapshot,
        localParticipantId,
        online,
        prefersReducedMotion: prefersReducedMotionNow(),
        viewerWidth,
        people,
      })}
    />
  );
}
