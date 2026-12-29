import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { MediaStreamTrackLike } from "./keeper/browserVideoCapture";
import {
  browserPressureParts,
  type PressureParts,
  startPressureFeed,
} from "./keeper/pressureFeed";
import type {
  ComputePressureLevel,
  PressureReason,
  VideoLoad,
} from "./keeper/pressureLadder";

export type LivePictureLoad = {
  /** What the room's plan is made at: a smaller live picture, then none. */
  readonly level: ComputePressureLevel;
  readonly reason: PressureReason;
};

const LIVE_FREE: LivePictureLoad = { level: "nominal", reason: "busy" };

type VideoPressureOptions = {
  readonly takeKey: string;
  /** The camera while it is recorded, and null while it isn't. */
  readonly camera: MediaStreamTrackLike | null;
  /** Whether someone gets this camera's live picture, which costs a second encoder. */
  readonly sendsLive: boolean;
  /** How far the recorded video of the take went down. */
  readonly load: VideoLoad | null;
  /** The recorded picture is the smallest there is. */
  readonly smallest: boolean;
  readonly stepDown: (reason: PressureReason) => Promise<void>;
  readonly partsFor?: (camera: MediaStreamTrackLike) => PressureParts;
};

/**
 * Takes load off a computer that can't keep up while its camera records (#6040, #6043),
 * one step at a time: a smaller live picture, a smaller recorded one, no live pictures,
 * and last no recorded one. None of it comes back within the take.
 */
export function useVideoPressure(
  options: VideoPressureOptions,
): LivePictureLoad {
  const { takeKey, camera, partsFor = browserPressureParts } = options;
  const [live, setLive] = useState({ takeKey, load: LIVE_FREE });
  const load = live.takeKey === takeKey ? live.load : LIVE_FREE;
  const latest = useRef({ options, live: load });
  useLayoutEffect(() => {
    latest.current = { options, live: load };
  });
  useEffect(() => {
    if (!camera) return;
    return startPressureFeed(partsFor(camera), async (reason, severity) => {
      const { options: now, live: shown } = latest.current;
      // A low battery stays low: it lowers the picture once, and only an almost empty one ends it.
      const done = now.load !== null || now.smallest;
      if (reason === "battery" && severity === "serious" && done) return false;
      const nextLevel =
        shown.level === "nominal"
          ? "serious"
          : now.smallest && shown.level !== "critical"
            ? "critical"
            : null;
      if (now.sendsLive && nextLevel) {
        setLive({ takeKey, load: { level: nextLevel, reason } });
        return true;
      }
      await now.stepDown(reason);
      return true;
    });
  }, [camera, partsFor, takeKey]);
  return load;
}
