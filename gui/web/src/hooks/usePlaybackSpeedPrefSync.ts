import { useEffect } from "react";
import { useDawStore } from "../state/dawStore";
import {
  onPlaybackSpeedPrefChange,
  readStoredPlaybackSpeed,
} from "../utils/playbackSpeedPref";

/**
 * Takes up a listening speed chosen in another tab of this browser (#3816 F5),
 * including `1×` when another tab cleared storage while this tab was on Home.
 * Keeps this tab's in-memory choice when storage is blocked or a local write
 * failed and storage has not changed since.
 */
export function usePlaybackSpeedPrefSync(): void {
  useEffect(() => {
    const stored = readStoredPlaybackSpeed();
    if (stored !== null) {
      useDawStore.getState().adoptPlaybackSpeed(stored);
    }
    return onPlaybackSpeedPrefChange((speed) =>
      useDawStore.getState().adoptPlaybackSpeed(speed),
    );
  }, []);
}
