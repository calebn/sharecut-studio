import { playbackDelaySec } from "../audio/playbackClock";
import { useDawStore } from "../state/dawStore";
import { pictureNudgeMs } from "./pictureNudge";

type Transport = Pick<
  ReturnType<typeof useDawStore.getState>,
  | "playheadSec"
  | "isPlaying"
  | "playbackRate"
  | "playheadSeekRevision"
  | "project"
>;

export type PictureMoment = {
  /** The show second to draw. */
  readonly sec: number;
  /** The sound of this run is still on its way, so the picture stands still. */
  readonly waits: boolean;
};

/** Less than this the picture just starts ahead and slows down for. */
const SHORT_WAIT_SEC = 0.05;
/**
 * Two readings of the clock can come out of order, and after a change of speed it
 * is set right by a little. Real jumps change `playheadSeekRevision`.
 */
const CLOCK_JITTER_SEC = 0.1;

/** The stretch being played since the last start, seek or jump back. */
let run: {
  readonly fromSec: number;
  readonly furthestSec: number;
  readonly seek: number;
  readonly forward: boolean;
} | null = null;

function startRun(transport: Transport): void {
  run = {
    fromSec: transport.playheadSec,
    furthestSec: transport.playheadSec,
    seek: transport.playheadSeekRevision,
    forward: transport.playbackRate >= 0,
  };
}

function runStart(transport: Transport): number {
  const { playheadSec: sec, playheadSeekRevision: seek } = transport;
  const forward = transport.playbackRate >= 0;
  const furthest = forward ? Math.max : Math.min;
  if (
    run?.seek === seek &&
    run.forward === forward &&
    Math.abs(furthest(sec, run.furthestSec) - sec) <= CLOCK_JITTER_SEC
  ) {
    run = { ...run, furthestSec: furthest(sec, run.furthestSec) };
  } else {
    startRun(transport);
  }
  return run?.fromSec ?? sec;
}

/**
 * The show second whose picture belongs to the sound the listener hears now. The
 * playhead is ahead of the speakers, by a third of a second on some Bluetooth
 * headphones, so while playing the picture follows behind it. It waits at the
 * start of a run rather than step back to before it. Paused, it is the playhead.
 */
export function pictureMomentAt(transport: Transport): PictureMoment {
  const { isPlaying, playheadSec, playbackRate, project } = transport;
  if (!isPlaying) {
    // Play goes on from here, though its first tick may already be further.
    startRun(transport);
    return { sec: Math.max(0, playheadSec), waits: false };
  }
  const leadSec = pictureNudgeMs() / 1000 - playbackDelaySec();
  // A picture ahead of the playhead still ends with the show.
  const heardSec = Math.min(
    playheadSec + leadSec * playbackRate,
    Math.max(
      playheadSec,
      project?.timeline_duration_sec ?? Number.POSITIVE_INFINITY,
    ),
  );
  const fromSec = runStart(transport);
  const aheadSec = playbackRate >= 0 ? fromSec - heardSec : heardSec - fromSec;
  return {
    sec: Math.max(0, aheadSec > 0 ? fromSec : heardSec),
    waits: aheadSec > SHORT_WAIT_SEC,
  };
}

export function pictureSec(): number {
  return pictureMomentAt(useDawStore.getState()).sec;
}
