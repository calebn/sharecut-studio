import { useEffect, useState } from "react";
import {
  audioReserveReady,
  setAudioReserveTake,
  wantAudioReserve,
} from "./keeper/audioReserve";
import { AUDIO_STORAGE_RESERVE_BYTES } from "./keeper/videoCapabilities";
import { e2eAudioReserveBytes } from "./monitor/e2eHook";

/**
 * Keeps room for audio on this device while the guest's camera would be
 * recorded; the next preflight makes it. A take that is open keeps it to its
 * end: with the camera off for a while, it couldn't be written again there.
 */
export function useAudioReserve(
  recordsCamera: boolean,
  /** The take that is recorded or paused. */
  take: number | null,
): void {
  const [wanted, setWanted] = useState(recordsCamera);
  const next = recordsCamera || (wanted && take !== null);
  if (next !== wanted) setWanted(next);

  useEffect(() => setAudioReserveTake(take), [take]);
  useEffect(() => {
    if (!wanted) return;
    const want = () =>
      wantAudioReserve(e2eAudioReserveBytes() ?? AUDIO_STORAGE_RESERVE_BYTES);
    let end = want();
    const hide = () => void end();
    const show = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      end = want();
      void audioReserveReady();
    };
    window.addEventListener("pagehide", hide);
    window.addEventListener("pageshow", show);
    return () => {
      window.removeEventListener("pagehide", hide);
      window.removeEventListener("pageshow", show);
      void end();
    };
  }, [wanted]);
}
