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
  /** Resolves to whether it changed anything. */
  readonly stepDown: (
    reason: PressureReason,
    mayEnd: boolean,
  ) => Promise<boolean>;
  readonly partsFor?: (camera: MediaStreamTrackLike) => PressureParts;
};

/**
 * Takes load off a computer that can't keep up while its camera records (#6040, #6043),
 * one step at a time: a smaller live picture, then a smaller recorded one. Only when it
 * stays hopeless at the smallest: no live pictures, and last no recorded one. None of it
 * comes back within the take.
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
    let cantGetSmaller = false;
    return startPressureFeed(partsFor(camera), async (reason, lasting) => {
      const { options: now, live: shown } = latest.current;
      const lowerLive = (level: ComputePressureLevel) => {
        setLive({ takeKey, load: { level, reason } });
        return true;
      };
      // A low battery stays low: it lowers the picture once.
      const done = now.load !== null || now.smallest;
      if (reason === "battery" && lasting === "serious" && done) return false;
      if (now.sendsLive && shown.level === "nominal") {
        return lowerLive("serious");
      }
      if (!now.smallest && !cantGetSmaller) {
        if (await now.stepDown(reason, false)) return true;
        cantGetSmaller = true;
      }
      if (lasting !== "hopeless") return false;
      if (now.sendsLive && shown.level !== "critical") {
        return lowerLive("critical");
      }
      return now.stepDown(reason, true);
    });
  }, [camera, partsFor, takeKey]);
  return load;
}
