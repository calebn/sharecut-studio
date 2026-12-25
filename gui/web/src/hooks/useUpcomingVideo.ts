import { useSyncExternalStore } from "react";
import { useDawStore } from "../state/dawStore";
import { pictureRate, pictureRuns, pictureSec } from "../video/pictureClock";
import type { UpcomingVideo, UpcomingVideoReader } from "../video/slotBuffers";

function noopSubscribe(): () => void {
  return () => undefined;
}

/** What *read* finds next while the show runs. Without a reader it follows nothing. */
export function useUpcomingVideo(
  read: UpcomingVideoReader | null,
): UpcomingVideo | null {
  const get = () => {
    const transport = useDawStore.getState();
    return read && pictureRuns(transport)
      ? read(pictureSec(), pictureRate(transport))
      : null;
  };
  return useSyncExternalStore(
    read ? useDawStore.subscribe : noopSubscribe,
    get,
    get,
  );
}
