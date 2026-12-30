/** Sound missing for this long ends the file: the next one starts where the sound comes back. */
export const KEEPER_GAP_MS = 1_000;
/** The sound card's clock and the computer's never part faster than this, however long the take. */
const MAX_CLOCK_DRIFT = 0.0005;

/**
 * Finds sound that is missing between two chunks: the computer slept, a call took
 * the microphone, the audio context stopped. Only the wall clock at which each chunk
 * was recorded tells, as the context's own time stands still while it is suspended
 * and starts over in a new one, and as a page that was busy hands over many chunks at
 * once. Setting the computer's clock looks the same, but costs only a new file.
 */
export class CaptureGap {
  private soundMs = 0;
  /** How far the clock was ahead of the sound when the sound last kept up. */
  private leadMs = Number.POSITIVE_INFINITY;

  /** Whether sound is missing just before a chunk of `chunkMs`. */
  before(capturedAt: number, chunkMs: number): boolean {
    const leadMs = capturedAt - this.soundMs;
    this.soundMs += chunkMs;
    this.leadMs = Math.min(leadMs, this.leadMs + chunkMs * MAX_CLOCK_DRIFT);
    return leadMs - this.leadMs >= KEEPER_GAP_MS;
  }
}
