import { useEffect } from "react";
import { wantAudioReserve } from "./keeper/audioReserve";
import { AUDIO_STORAGE_RESERVE_BYTES } from "./keeper/videoCapabilities";
import { e2eAudioReserveBytes } from "./monitor/e2eHook";

/** Keeps room for audio on this device while `wanted`; the next preflight makes it. */
export function useAudioReserve(wanted: boolean): void {
  useEffect(() => {
    if (!wanted) return;
    const end = wantAudioReserve(
      e2eAudioReserveBytes() ?? AUDIO_STORAGE_RESERVE_BYTES,
    );
    const leave = () => void end();
    window.addEventListener("pagehide", leave);
    return () => {
      window.removeEventListener("pagehide", leave);
      leave();
    };
  }, [wanted]);
}
