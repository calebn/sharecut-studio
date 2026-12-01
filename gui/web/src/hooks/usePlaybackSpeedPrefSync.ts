import { useEffect } from "react";
import { useDawStore } from "../state/dawStore";
import { onPlaybackSpeedPrefChange } from "../utils/playbackSpeedPref";

/** Takes up a listening speed chosen in another tab of this browser (#3816 F5). */
export function usePlaybackSpeedPrefSync(): void {
  useEffect(
    () =>
      onPlaybackSpeedPrefChange((speed) =>
        useDawStore.getState().adoptPlaybackSpeed(speed),
      ),
    [],
  );
}
