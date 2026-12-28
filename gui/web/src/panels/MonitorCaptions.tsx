import { useCallback } from "react";
import { type CaptionCueResponse, drawCaptionPicture } from "../api";
import { useCaptionCues } from "../hooks/useCaptionCues";
import { useDawStore } from "../state/dawStore";
import type { AspectRatio } from "../video/compositorLayout";
import { CaptionPictures } from "./CaptionPictures";

export type MonitorCaptionsProps = {
  readonly projectPath: string;
  readonly aspect: AspectRatio;
  /** Fixes the captions to one moment, where the playhead does not lead. */
  readonly playheadSec?: number;
};

const NO_CUES: readonly CaptionCueResponse[] = [];

/** The show's captions over the picture, drawn by the host exactly as an export burns them in. */
export function MonitorCaptions({
  projectPath,
  aspect,
  playheadSec,
}: MonitorCaptionsProps) {
  const cues = useCaptionCues(projectPath, aspect)?.cues ?? NO_CUES;
  // What changes how they look without changing the cues.
  const look = useDawStore((s) =>
    JSON.stringify([
      s.project?.video?.captions.style_id,
      s.project?.video?.colors,
      s.project?.video?.font,
    ]),
  );
  const draw = useCallback(
    (caption: CaptionCueResponse, signal: AbortSignal) =>
      drawCaptionPicture(projectPath, aspect, caption, signal),
    [aspect, projectPath],
  );
  const keyOf = useCallback(
    ({ lines, margin_v }: CaptionCueResponse) =>
      JSON.stringify([look, margin_v, ...lines]),
    [look],
  );
  return (
    <CaptionPictures
      cues={cues}
      draw={draw}
      keyOf={keyOf}
      playheadSec={playheadSec}
    />
  );
}
