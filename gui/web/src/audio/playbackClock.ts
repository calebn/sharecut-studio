import { outputDelaySec } from "./outputDelay";

type PlaybackClock = () => number | null;
type PlaybackOutput = () => AudioContext | null;

let activeClock: PlaybackClock | null = null;
let activeOutput: PlaybackOutput | null = null;

/** `output` is the context the sound goes through, where the player has one. */
export function bindPlaybackClock(
  clock: PlaybackClock,
  output: PlaybackOutput | null = null,
): () => void {
  activeClock = clock;
  activeOutput = output;
  return () => {
    if (activeClock !== clock) return;
    activeClock = null;
    activeOutput = null;
  };
}

export function playbackPositionSec(): number | null {
  const position = activeClock?.();
  return position != null && Number.isFinite(position) ? position : null;
}

/** How long after the clock passes a moment the listener hears it. */
export function playbackDelaySec(): number {
  return outputDelaySec(activeOutput?.());
}
