import type { LaneProps } from "../system/Lane";
import type { TrackView } from "../types/project";
import type { MuteState } from "../utils/audio";
import { clipSpeakerLabel } from "../utils/clipLabels";
import { SHRUNK_LANE_MIN_PX } from "../utils/layout";
import { laneColorIndex } from "./laneColors";

export type TrackMeta = { label: string; speaker: string };

export function buildTrackMetaMap(
  tracks: readonly TrackView[],
): Map<string, TrackMeta> {
  return new Map(
    tracks.map((t) => [
      t.id,
      {
        label: t.label,
        speaker: clipSpeakerLabel({
          trackSpeaker: t.speaker,
          trackLabel: t.label,
          role: t.role,
        }),
      },
    ]),
  );
}

type LaneSource = {
  track: TrackView;
  trackIndex: number;
  muteState: MuteState;
  height: number;
  width: number;
  zoomPxPerSec: number;
  loading: boolean;
};

/**
 * The lane children are absolute px from the canvas origin until `Clip`
 * takes over placement, so the lane's window is pinned to `start` 0 and the
 * full canvas width.
 */
export function laneProps({
  track,
  trackIndex,
  muteState,
  height,
  width,
  zoomPxPerSec,
  loading,
}: LaneSource): Omit<LaneProps, "children"> {
  return {
    name: track.label || track.id,
    colorIndex: laneColorIndex(track.role, trackIndex),
    height,
    floorPx: SHRUNK_LANE_MIN_PX,
    start: 0,
    pxPerSecond: zoomPxPerSec,
    width,
    mute: muteState,
    loading,
  };
}
