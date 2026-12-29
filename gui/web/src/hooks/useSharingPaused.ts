import { useSyncExternalStore } from "react";
import {
  isSharingPausedKey,
  onSharingPausedChange,
} from "../utils/pausedShares";

/** Whether the host has paused updates on this link, as it changes. */
export function useSharingPaused(projectPath: string | null): boolean {
  return useSyncExternalStore(
    onSharingPausedChange,
    () => isSharingPausedKey(projectPath),
    () => false,
  );
}
