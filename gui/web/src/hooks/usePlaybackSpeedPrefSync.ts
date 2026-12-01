import { useEffect } from "react";
import { useDawStore } from "../state/dawStore";
import {
  onPlaybackSpeedPrefChange,
  readPlaybackSpeedPref,
} from "../utils/playbackSpeedPref";

/** Takes up a listening speed chosen in another tab of this browser (#3816 F5), including one chosen before this tab opened a project. */
export function usePlaybackSpeedPrefSync(): void {
  useEffect(() => {
    const adopt = useDawStore.getState().adoptPlaybackSpeed;
    adopt(readPlaybackSpeedPref());
    return onPlaybackSpeedPrefChange((speed) =>
      useDawStore.getState().adoptPlaybackSpeed(speed),
    );
  }, []);
}
