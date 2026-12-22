import { createStoredSwitch } from "../utils/storedSwitch";

export const FULL_HD_PREVIEW_STORAGE_KEY = "sharecut:videoMonitor:1080p";

/**
 * Whether this browser plays cameras at 1080p (Settings › Video cache). Off by
 * default: the 540p files play everywhere and take a third of the space.
 */
const fullHdPreviews = createStoredSwitch(FULL_HD_PREVIEW_STORAGE_KEY, false);

export const setFullHdPreviews = fullHdPreviews.set;
export const useFullHdPreviews = fullHdPreviews.use;
