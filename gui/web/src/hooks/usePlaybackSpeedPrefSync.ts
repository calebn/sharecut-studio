import { useEffect } from "react";
import { useDawStore } from "../state/dawStore";
import {
  onPlaybackSpeedPrefChange,
  readStoredPlaybackSpeed,
} from "../utils/playbackSpeedPref";

/** Takes up a listening speed chosen in another tab of this browser (#3816 F5), including one chosen before this tab opened a project. With nothing stored (storage blocked or full), this tab keeps its own choice. */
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
