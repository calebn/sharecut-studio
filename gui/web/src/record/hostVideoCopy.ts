import { formatBytes } from "../models";
import type { HostVideoStatusResponse } from "../types/api.generated";
import type { HostVideoState } from "./hostVideoWriter";
import type { VideoPreflightReport } from "./videoPreflight";

/**
 * What the host reads about their own camera's recording (#6042). It goes into
 * the project on this computer as it is recorded, so nothing here speaks of
 * sending or of a copy in the browser, and no line comes and goes during a take.
 */

type HostVideoFacts = {
  readonly declined: boolean;
  readonly cameraOn: boolean;
  readonly takeOpen: boolean;
  /** Every take of the room was discarded. */
  readonly discarded: boolean;
  readonly preflight: Pick<
    VideoPreflightReport,
    "capabilities" | "storage"
  > | null;
  readonly state: HostVideoState;
  readonly status: HostVideoStatusResponse | null;
  /** The browser reported a fault while it recorded. */
  readonly faulty: boolean;
};

const STOPPED = {
  disk_full: {
    why: "this computer is almost out of space",
    fix: "Free up some space, then pause and resume to record your camera again.",
  },
  behind: {
    why: "this computer couldn't save it fast enough",
    fix: "Pause and resume to record your camera again.",
  },
  failed: {
    why: "it couldn't be saved",
    fix: "Pause and resume to record your camera again.",
  },
} as const;

const DECLINED =
  "You're not being recorded in this room, so your video isn't either.";

function stoppedLine(
  reason: NonNullable<HostVideoState["stopped"]>,
  takeOpen: boolean,
): string {
  const { why, fix } = STOPPED[reason];
  if (takeOpen) {
    return `Your video stopped recording, because ${why}. Your audio is still recording. ${fix}`;
  }
  const next =
    reason === "disk_full" ? " Free up some space before the next take." : "";
  return `Your video stopped before the end of the take, because ${why}.${next}`;
}

function savedLines(
  state: HostVideoState,
  status: HostVideoStatusResponse | null,
): string[] {
  if (state.saving) {
    return [
      "Saving the end of your video to the project. Keep this page open.",
    ];
  }
  if (!status) return [];
  const lines: string[] = [];
  if (status.waiting > 0) {
    lines.push(
      "Your video is saved to the project and goes on the timeline next.",
    );
  } else if (status.on_timeline > 0) {
    lines.push("Your video is on the timeline.");
  }
  if (status.failed > 0) {
    lines.push("Some of your video couldn't be added to the timeline.");
  }
  return lines;
}

/** Space the server keeps free (`DISK_RESERVE_BYTES`): it records no video into it. */
const DISK_RESERVE_BYTES = 2 * 1024 ** 3;

/** A warning before a take that this computer may not hold. */
function diskLines(needed: number, free: number | undefined): string[] {
  const all = needed + DISK_RESERVE_BYTES;
  if (free === undefined || free >= all) return [];
  return [
    `An hour with your camera on needs about ${formatBytes(all)} of free space on this computer, and it has ${formatBytes(free)}. Free up some space, or turn your camera off.`,
  ];
}

/** What is said of recording a camera that is on, before and during a take. */
function cameraLines({
  k4Reason,
}: VideoPreflightReport["capabilities"]): string[] {
  if (k4Reason === "camera_denied") return [];
  if (k4Reason === "storage_below_reserve") {
    return [
      "This computer is almost out of space, so your camera isn't recorded. Your audio is. Free up some space before the next take.",
    ];
  }
  if (k4Reason !== null) {
    return [
      "This app or browser can't record your camera, so only your audio is recorded. To record your camera next time, open ShareCut Studio in a current Chrome, Edge or Safari on this computer.",
    ];
  }
  return ["Your camera is recorded into the project in each take."];
}

/** The lines under the host's camera. */
export function hostVideoLines(facts: HostVideoFacts): string[] {
  const { cameraOn, takeOpen, state, status, preflight } = facts;
  if (facts.declined && takeOpen) return cameraOn ? [DECLINED] : [];
  const lines: string[] = [];
  if (state.stopped !== null) lines.push(stoppedLine(state.stopped, takeOpen));
  else if (facts.faulty) {
    lines.push(
      "Some of your video couldn't be recorded. Your audio isn't affected.",
    );
  }
  if (!takeOpen && facts.discarded) {
    lines.splice(
      0,
      lines.length,
      "You discarded this take, so its video isn't in the project.",
    );
  } else if (!takeOpen) lines.push(...savedLines(state, status));
  if (!cameraOn || !preflight) return lines;
  if (facts.declined) return [...lines, DECLINED];
  const { capabilities, storage } = preflight;
  if (lines.length === 0) lines.push(...cameraLines(capabilities));
  if (!takeOpen && capabilities.k4Reason === null) {
    lines.push(...diskLines(storage.estimatedBytesNeeded, status?.free_bytes));
  }
  return lines;
}
