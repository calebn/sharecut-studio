import { useCallback, useEffect, useRef, useState } from "react";
import { outputDelaySec } from "../audio/outputDelay";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { audioContextCtor } from "../utils/audio";
import { pictureNudgeMs } from "../video/pictureNudge";

const BEEP_EVERY_SEC = 1;
const BEEP_SEC = 0.05;
const BEEP_HZ = 1000;
const BEEP_GAIN = 0.25;
const RAMP_SEC = 0.003;
/** Long enough to see, and short enough to tell from the beep before or after it. */
const FLASH_SEC = 0.08;
const LOOKAHEAD_SEC = 0.3;

function scheduleBeep(ctx: AudioContext, at: number): void {
  const tone = ctx.createOscillator();
  const level = ctx.createGain();
  tone.frequency.value = BEEP_HZ;
  level.gain.setValueAtTime(0, at);
  level.gain.linearRampToValueAtTime(BEEP_GAIN, at + RAMP_SEC);
  level.gain.setValueAtTime(BEEP_GAIN, at + BEEP_SEC - RAMP_SEC);
  level.gain.linearRampToValueAtTime(0, at + BEEP_SEC);
  tone.connect(level).connect(ctx.destination);
  tone.start(at);
  tone.stop(at + BEEP_SEC);
}

export type SyncCheck = {
  readonly running: boolean;
  /** False where this browser has no way to play the beep. */
  readonly possible: boolean;
  readonly start: () => void;
  readonly stop: () => void;
};

/**
 * A beep and a flash once a second, timed the way the monitor times its picture.
 * They come together once the picture nudge suits the output in use.
 */
export function useSyncCheck(onFlash: (on: boolean) => void): SyncCheck {
  const [ctx, setCtx] = useState<AudioContext | null>(null);
  const isPlaying = useDaw((s) => s.isPlaying);
  const onFlashRef = useRef(onFlash);
  useEffect(() => {
    onFlashRef.current = onFlash;
  });

  const start = useCallback(() => {
    const Ctx = audioContextCtor();
    if (!Ctx) return;
    useDawStore.getState().setIsPlaying(false);
    setCtx(new Ctx());
  }, []);
  const stop = useCallback(() => setCtx(null), []);

  // Playing the show takes the speakers back.
  if (ctx && isPlaying) setCtx(null);

  useEffect(() => {
    if (!ctx) return undefined;
    let frame = 0;
    let nextBeep = ctx.currentTime + LOOKAHEAD_SEC;
    const firstBeep = nextBeep;
    const tick = () => {
      while (nextBeep < ctx.currentTime + LOOKAHEAD_SEC) {
        scheduleBeep(ctx, Math.max(nextBeep, ctx.currentTime));
        nextBeep += BEEP_EVERY_SEC;
      }
      const pictureSec =
        ctx.currentTime - outputDelaySec(ctx) + pictureNudgeMs() / 1000;
      const sinceBeep = (pictureSec - firstBeep) % BEEP_EVERY_SEC;
      onFlashRef.current(sinceBeep >= 0 && sinceBeep < FLASH_SEC);
      frame = requestAnimationFrame(tick);
    };
    void ctx.resume().catch(() => undefined);
    frame = requestAnimationFrame(tick);
    return () => {
      cancelAnimationFrame(frame);
      onFlashRef.current(false);
      void ctx.close().catch(() => undefined);
    };
  }, [ctx]);

  return {
    running: ctx !== null,
    possible: audioContextCtor() !== undefined,
    start,
    stop,
  };
}
