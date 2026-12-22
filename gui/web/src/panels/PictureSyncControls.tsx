import { useCallback, useRef } from "react";
import { useOutputRouteName } from "../audio/outputRoute";
import { useSyncCheck } from "../hooks/useSyncCheck";
import { Button } from "../ui";
import {
  MAX_PICTURE_NUDGE_MS,
  setPictureNudgeMs,
  usePictureNudgeMs,
} from "../video/pictureNudge";

const LATER = [-50, -10] as const;
const EARLIER = [10, 50] as const;

function signedMs(ms: number): string {
  return ms > 0 ? `+${ms} ms` : `${ms} ms`;
}

function NudgeButtons({
  steps,
  nudgeMs,
}: {
  readonly steps: readonly number[];
  readonly nudgeMs: number;
}) {
  return steps.map((step) => {
    const atEnd =
      step < 0
        ? nudgeMs <= -MAX_PICTURE_NUDGE_MS
        : nudgeMs >= MAX_PICTURE_NUDGE_MS;
    return (
      <Button
        key={step}
        disabledReason={
          atEnd
            ? `The picture can move ${MAX_PICTURE_NUDGE_MS} ms at most.`
            : undefined
        }
        onClick={() => setPictureNudgeMs(nudgeMs + step)}
      >
        {signedMs(step)}
      </Button>
    );
  });
}

/** Moves the picture against the sound, with a flash and a beep to judge it by. */
export function PictureSyncControls() {
  const nudgeMs = usePictureNudgeMs();
  const outputName = useOutputRouteName();
  const flashRef = useRef<HTMLSpanElement | null>(null);
  const check = useSyncCheck(
    useCallback((on: boolean) => {
      if (flashRef.current) flashRef.current.dataset.on = String(on);
    }, []),
  );
  return (
    <div className="video-monitor-sync">
      <div
        className="video-monitor-sync-group"
        role="group"
        aria-label="Lip sync"
      >
        <span className="video-monitor-sync-label">Lip sync</span>
        <NudgeButtons steps={LATER} nudgeMs={nudgeMs} />
        <output className="video-monitor-sync-readout" aria-live="polite">
          {signedMs(nudgeMs)}
        </output>
        <NudgeButtons steps={EARLIER} nudgeMs={nudgeMs} />
        <Button
          disabledReason={nudgeMs === 0 ? "Nothing to reset." : undefined}
          onClick={() => setPictureNudgeMs(0)}
        >
          Reset
        </Button>
        <Button
          disabledReason={
            check.possible ? undefined : "This browser can't play the beep."
          }
          onClick={check.running ? check.stop : check.start}
        >
          {check.running ? "Stop check" : "Check"}
        </Button>
      </div>
      {check.running ? (
        <div className="video-monitor-sync-check">
          <span
            ref={flashRef}
            className="video-monitor-sync-flash"
            data-on="false"
            aria-hidden="true"
          />
          <p className="video-monitor-meta" role="status">
            The flash and the beep should come together. If the beep comes
            first, press +. If the flash comes first, press −. Kept for{" "}
            {outputName || "this browser"}.
          </p>
        </div>
      ) : null}
    </div>
  );
}
