import { createStoredChoice } from "../utils/storedSwitch";
import type { AspectRatio } from "../video/compositorLayout";
import { parseStoredAspectRatio } from "../video/monitorHelpers";

const monitorAspect = createStoredChoice<AspectRatio>(
  "sharecut:videoMonitor:aspectRatio",
  parseStoredAspectRatio,
  (aspect) => aspect,
);

/**
 * The shape someone looks at the show in, the same in every picture on this
 * device. It changes no crop.
 */
export function useMonitorAspect(): readonly [
  AspectRatio,
  (next: AspectRatio) => void,
] {
  return [monitorAspect.use(), monitorAspect.set];
}
