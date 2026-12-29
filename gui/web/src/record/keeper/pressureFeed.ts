/**
 * Watches whether this computer keeps up while its camera records (#6040, #6043).
 *
 * Only what a browser really tells while `MediaRecorder` records: the processor
 * (`PressureObserver`, Chrome and Edge 125 on a computer), the camera's pictures
 * that were lost on their way (`track.stats`, Chrome and Edge 120) and the battery
 * (`getBattery`, Chrome and Edge). Safari has none of them, so nothing runs there.
 * The recorder itself tells neither its queue nor what it dropped.
 */

import type { BatteryManagerLike } from "../videoPreflight";
import type { MediaStreamTrackLike } from "./browserVideoCapture";
import {
  assessPressure,
  type ComputePressureLevel,
  type LastingPressure,
  type PressureReason,
} from "./pressureLadder";

const LOOK_MS = 1000;
/**
 * Counted in looks, not by the clock, so that a computer that slept or a page that
 * was held up isn't taken for one that was busy all the while.
 *
 * Hopeless takes two minutes: an update, an export or a call that starts can fill the
 * processor for a minute or more, and a video that ended doesn't come back in the take.
 */
const LASTS_LOOKS: readonly (readonly [LastingPressure, number])[] = [
  ["hopeless", 120],
  ["critical", 6],
  ["serious", 15],
];
/** After a start or a step nothing counts: both are heavy, and a step needs time to help. */
const SETTLE_LOOKS = 20;

const NO_FRAMES = { totalFrames: 0, deliveredFrames: 0, discardedFrames: 0 };
const NO_BATTERY = Promise.resolve(null);

type FrameCounts = { readonly total: number; readonly lost: number };

/** The browser's parts; one that is missing isn't there in this browser. */
export type PressureParts = {
  /** Tells the level now and when it changes, until the function it gives is called. */
  readonly watchCpu?: (
    tell: (level: ComputePressureLevel) => void,
  ) => () => void;
  /** Counted since the camera was turned on. */
  readonly frames?: () => FrameCounts;
  readonly battery?: () => Promise<BatteryManagerLike | null>;
  readonly every: (ms: number, look: () => void) => () => void;
};

type PressureObserverLike = {
  observe: (
    source: "cpu",
    options: { readonly sampleInterval: number },
  ) => Promise<void>;
  disconnect: () => void;
};

type PressureGlobals = {
  readonly PressureObserver?: new (
    tell: (records: readonly { state: ComputePressureLevel }[]) => void,
  ) => PressureObserverLike;
  readonly navigator?: {
    readonly getBattery?: () => Promise<BatteryManagerLike>;
  };
};

export function browserPressureParts(
  camera: MediaStreamTrackLike,
): PressureParts {
  const { PressureObserver: Observer, navigator: nav } =
    globalThis as PressureGlobals;
  return {
    watchCpu:
      Observer &&
      ((tell) => {
        const observer = new Observer((records) => {
          const last = records.at(-1);
          if (last) tell(last.state);
        });
        // Refused by a policy or a computer without the sensor: the other signals go on.
        observer
          .observe("cpu", { sampleInterval: LOOK_MS })
          .catch(() => undefined);
        return () => observer.disconnect();
      }),
    frames: camera.stats
      ? () => {
          const { totalFrames, deliveredFrames, discardedFrames } =
            camera.stats ?? NO_FRAMES;
          // Discarded ones were left out on purpose, to keep to a frame rate.
          return {
            total: totalFrames - discardedFrames,
            lost: totalFrames - discardedFrames - deliveredFrames,
          };
        }
      : undefined,
    battery: nav?.getBattery && (() => nav.getBattery?.() ?? NO_BATTERY),
    every: (ms, look) => {
      const timer = setInterval(look, ms);
      return () => clearInterval(timer);
    },
  };
}

/**
 * Tells of trouble that lasts, until the function it gives is called. *onPressure*
 * says whether it changed something; the next reading then waits for that to settle.
 * Where it changed nothing, it is told again at each look.
 */
export function startPressureFeed(
  parts: PressureParts,
  onPressure: (
    reason: PressureReason,
    lasting: LastingPressure,
  ) => Promise<boolean>,
): () => void {
  if (!parts.watchCpu && !parts.frames && !parts.battery) {
    return () => undefined;
  }
  let level: ComputePressureLevel | null = null;
  let battery: BatteryManagerLike | null = null;
  let before = parts.frames?.();
  let settling = SETTLE_LOOKS;
  let stepping = false;
  let over = false;
  const noLooks = { serious: 0, critical: 0 };
  let lasted = { busy: noLooks, battery: noLooks };

  const lostRatio = (): number | null => {
    const now = parts.frames?.();
    const total = (now?.total ?? 0) - (before?.total ?? 0);
    const lost = (now?.lost ?? 0) - (before?.lost ?? 0);
    before = now;
    return total > 0 ? Math.max(0, lost) / total : null;
  };

  const step = async () => {
    stepping = true;
    for (const reason of ["busy", "battery"] as const) {
      const { serious, critical } = lasted[reason];
      const lasting = LASTS_LOOKS.find(
        ([each, looks]) => (each === "serious" ? serious : critical) >= looks,
      )?.[0];
      if (!lasting) continue;
      if (await onPressure(reason, lasting).catch(() => true)) {
        lasted = { busy: noLooks, battery: noLooks };
        settling = SETTLE_LOOKS;
        break;
      }
    }
    stepping = false;
  };

  const look = () => {
    const now = assessPressure({
      computePressure: level,
      lostFrameRatio: lostRatio(),
      batteryLevel: battery?.level ?? null,
      batteryCharging: battery?.charging ?? null,
    });
    if (stepping) return;
    if (settling > 0) {
      settling -= 1;
      return;
    }
    const longer = (reason: PressureReason) => ({
      serious: now[reason] === null ? 0 : lasted[reason].serious + 1,
      critical: now[reason] === "critical" ? lasted[reason].critical + 1 : 0,
    });
    lasted = { busy: longer("busy"), battery: longer("battery") };
    void step();
  };

  const stopCpu = parts.watchCpu?.((next) => {
    level = next;
  });
  void parts
    .battery?.()
    .then((found) => {
      if (!over) battery = found;
    })
    .catch(() => undefined);
  const stopLooking = parts.every(LOOK_MS, look);
  return () => {
    over = true;
    stopLooking();
    stopCpu?.();
  };
}
