import { formatBytes } from "../models";
import type { HostVideoStatusResponse } from "../types/api.generated";
import type { HostVideoStop } from "./hostVideoWriter";
import type { PressureReason } from "./keeper/pressureLadder";
import type { VideoPreflightReport } from "./videoPreflight";

/**
 * What the host reads about their own camera's recording (#6042). It goes into
 * the project on this computer as it is recorded, so nothing here speaks of
 * sending or of a copy in the browser, and no line comes and goes during a take.
 */

type VideoStop = HostVideoStop | PressureReason;

type TakeFacts = {
  readonly declined: boolean;
  readonly takeOpen: boolean;
  /** Why the video of this take stopped. */
  readonly stopped: VideoStop | null;
  /** This page had trouble recording the camera. */
  readonly faulty: boolean;
};

type HostVideoFacts = TakeFacts & {
  readonly cameraOn: boolean;
  readonly takeIndex: number;
  /** Every take of the room was discarded. */
  readonly discarded: boolean;
  readonly preflight: Pick<
    VideoPreflightReport,
    "capabilities" | "storage"
  > | null;
  readonly saving: boolean;
  /** Saving waits for a server or a disk that doesn't answer. */
  readonly stuck: boolean;
  readonly status: HostVideoStatusResponse | null;
  /** What a busy computer or a low battery did to the pictures in the open take. */
  readonly load: readonly string[];
};

const STOPPED: Record<VideoStop, { why: string; fix: string }> = {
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
  busy: {
    why: "this computer was too busy",
    fix: "Your camera is recorded again in the next take.",
  },
  battery: {
    why: "this computer's battery was almost empty",
    fix: "Plug it in before the next take to record your camera again.",
  },
};

const FAULTY =
  "Some of your video couldn't be recorded. Your audio isn't affected.";
const DECLINED =
  "You're not being recorded in this room, so your video isn't either.";
const LOW_DISK =
  "This computer is almost out of space, so your camera won't be recorded. Your audio will. Free up some space before the next take.";

/** What the Alert slot says while a take is open and its video isn't recorded as it should be. */
export function hostVideoAlert({
  declined,
  takeOpen,
  stopped,
  faulty,
}: TakeFacts): string | null {
  if (declined || !takeOpen) return null;
  if (stopped !== null) {
    const { why, fix } = STOPPED[stopped];
    return `Your video stopped recording, because ${why}. Your audio is still recording. ${fix}`;
  }
  return faulty
    ? `${FAULTY} Pause and resume to record your camera again.`
    : null;
}

/** What became of the video once the take is over. */
function afterTakeLines({
  discarded,
  stopped,
  faulty,
  saving,
  stuck,
  status,
}: HostVideoFacts): string[] {
  if (discarded) {
    return ["You discarded this take, so its video isn't in the project."];
  }
  const lines: string[] = [];
  if (stopped !== null) {
    const next =
      stopped === "disk_full"
        ? " Free up some space before the next take."
        : "";
    lines.push(
      `Your video stopped before the end of the take, because ${STOPPED[stopped].why}.${next}`,
    );
  } else if (faulty) lines.push(FAULTY);
  if (saving) {
    return [
      ...lines,
      stuck
        ? "The end of your video can't be saved to the project right now. Check that ShareCut Studio is running and that the project's disk is connected. Keep this page open: it tries again by itself."
        : "Saving the end of your video to the project. Keep this page open.",
    ];
  }
  if (!status) return lines;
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

/** A warning before a take that this computer may not hold. */
function diskLines(needed: number, status: HostVideoStatusResponse): string[] {
  const all = needed + status.reserve_bytes;
  if (status.free_bytes >= all) return [];
  return [
    `An hour with your camera on needs about ${formatBytes(all)} of free space on this computer, and it has ${formatBytes(status.free_bytes)}. Free up some space, or turn your camera off.`,
  ];
}

/** Whether the server would refuse to record the camera: it is the only one that decides. */
export function hostDiskLow(status: HostVideoStatusResponse): boolean {
  return status.free_bytes < status.reserve_bytes;
}

/** What is said of recording a camera that is on, after *said*. */
function cameraLines(facts: HostVideoFacts, said: number): string[] {
  const { takeOpen, stopped, saving, status, preflight } = facts;
  if (!preflight) return [];
  if (facts.declined) return [DECLINED];
  const { k4Reason } = preflight.capabilities;
  if (k4Reason === "camera_denied") return [];
  if (k4Reason !== null) {
    return said > 0
      ? []
      : [
          "This app or browser can't record your camera, so only your audio is recorded. To record your camera next time, open ShareCut Studio in a current Chrome, Edge or Safari on this computer.",
        ];
  }
  if (status && !saving && hostDiskLow(status)) {
    return stopped === "disk_full" ? [] : [LOW_DISK];
  }
  const lines =
    said === 0 && (status || saving)
      ? ["Your camera is recorded into the project in each take."]
      : [];
  return takeOpen || !status
    ? lines
    : [...lines, ...diskLines(preflight.storage.estimatedBytesNeeded, status)];
}

/** The lines under the host's camera. The Alert slot has what goes wrong during a take. */
export function hostVideoLines(facts: HostVideoFacts): string[] {
  const { cameraOn, takeOpen, status, takeIndex } = facts;
  if (facts.declined && takeOpen) return cameraOn ? [DECLINED] : [];
  if (hostVideoAlert(facts) !== null) return [];
  const lines = takeOpen ? [] : afterTakeLines(facts);
  if (cameraOn) {
    return [...lines, ...cameraLines(facts, lines.length), ...facts.load];
  }
  if (takeOpen && status?.takes.includes(takeIndex)) {
    lines.push(
      "Your camera isn't recorded in this take any more. Turn it on to record it again.",
    );
  }
  return lines;
}
