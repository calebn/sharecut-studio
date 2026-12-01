// Device-wide listening speed (#3816); only setPlaybackSpeed writes it, so scan and follow rates never persist.
import { isLocalStorageEvent, readLocal, writeLocal } from "./storage";

export const PLAYBACK_SPEEDS = [1, 1.25, 1.5, 2] as const;

export type PlaybackSpeed = (typeof PLAYBACK_SPEEDS)[number];

export const PLAYBACK_SPEED_STORAGE_KEY = "sharecut.playbackSpeed";

export const DEFAULT_PLAYBACK_SPEED: PlaybackSpeed = 1;

export function isPlaybackSpeed(value: unknown): value is PlaybackSpeed {
  return PLAYBACK_SPEEDS.some((speed) => speed === value);
}

export function nextPlaybackSpeed(speed: number): PlaybackSpeed {
  const index = PLAYBACK_SPEEDS.findIndex((preset) => preset === speed);
  return PLAYBACK_SPEEDS[(index + 1) % PLAYBACK_SPEEDS.length]!;
}

export function formatPlaybackSpeed(rate: number): string {
  return `${rate}×`;
}

// A stored value that is not a preset (a stale "3", garbage) falls back to 1×.
function parsePlaybackSpeed(raw: string | null): PlaybackSpeed {
  if (raw === null) {
    return DEFAULT_PLAYBACK_SPEED;
  }
  const parsed = Number(raw);
  return isPlaybackSpeed(parsed) ? parsed : DEFAULT_PLAYBACK_SPEED;
}

/** The speed this browser has stored, or `null` when none is stored (never written, blocked or full storage). */
export function readStoredPlaybackSpeed(): PlaybackSpeed | null {
  const raw = readLocal(PLAYBACK_SPEED_STORAGE_KEY);
  return raw === null ? null : parsePlaybackSpeed(raw);
}

export function readPlaybackSpeedPref(): PlaybackSpeed {
  return parsePlaybackSpeed(readLocal(PLAYBACK_SPEED_STORAGE_KEY));
}

// Calls back with the speed another tab of this browser chose (a cleared storage reads as 1×); returns the unsubscribe.
export function onPlaybackSpeedPrefChange(
  onChange: (speed: PlaybackSpeed) => void,
): () => void {
  const listener = (event: StorageEvent) => {
    if (!isLocalStorageEvent(event)) {
      return;
    }
    if (event.key === PLAYBACK_SPEED_STORAGE_KEY || event.key === null) {
      onChange(parsePlaybackSpeed(event.newValue));
    }
  };
  window.addEventListener("storage", listener);
  return () => window.removeEventListener("storage", listener);
}

export function writePlaybackSpeedPref(speed: PlaybackSpeed): void {
  writeLocal(PLAYBACK_SPEED_STORAGE_KEY, String(speed));
}
