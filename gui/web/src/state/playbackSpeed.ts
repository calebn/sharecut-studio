import { useSyncExternalStore } from "react";
import { isFrozenReviewKey } from "../frozenReview";
import type { DawState } from "./types";

export const SPEED_UNAVAILABLE_REASON =
  "Playback speed isn't available in this browser.";

export const FOLLOWING_REFUSAL = "Speed follows the person you're following.";

let proxyPitchStretchAvailable = true;
const availabilityListeners = new Set<() => void>();

function notifyAvailabilityListeners(): void {
  for (const listener of [...availabilityListeners]) listener();
}

export function onProxyPitchStretchAvailabilityChange(
  listener: () => void,
): () => void {
  availabilityListeners.add(listener);
  return () => availabilityListeners.delete(listener);
}

export function setProxyPitchStretchAvailable(available: boolean): void {
  if (proxyPitchStretchAvailable === available) return;
  proxyPitchStretchAvailable = available;
  notifyAvailabilityListeners();
}

export function resetProxyPitchStretchForTests(): void {
  setProxyPitchStretchAvailable(true);
}

export function useProxyPitchStretchAvailable(): boolean {
  return useSyncExternalStore(
    onProxyPitchStretchAvailabilityChange,
    () => proxyPitchStretchAvailable,
    () => proxyPitchStretchAvailable,
  );
}

// Frozen reviews play via HTMLAudioElement; live episodes (host and share links) use
// the Web Audio pitch-preserving worklet and fall back to 1x if this browser cannot run it.
export function playbackSpeedAvailable(projectPath: string): boolean {
  if (!projectPath || isFrozenReviewKey(projectPath)) {
    return true;
  }
  return proxyPitchStretchAvailable;
}

// Why the speed cannot change now, else undefined; following wins because the leader's rate is theirs.
export function playbackSpeedRefusal(
  s: Pick<DawState, "followingClientId" | "projectPath">,
): string | undefined {
  if (s.followingClientId != null) {
    return FOLLOWING_REFUSAL;
  }
  return playbackSpeedAvailable(s.projectPath)
    ? undefined
    : SPEED_UNAVAILABLE_REASON;
}

// The speed Play, Pause, Stop and a finished scan return to.
export function effectiveChosen(
  s: Pick<DawState, "chosenPlaybackRate" | "projectPath">,
): number {
  return playbackSpeedAvailable(s.projectPath) ? s.chosenPlaybackRate : 1;
}

// A same-path refresh, frozen-review flip, or worklet availability fallback can flip availability.
// When availability flips, apply the new effective chosen speed unless following or scanning above the previous chosen speed.
export function sameProjectRatePatch(
  s: Pick<
    DawState,
    "followingClientId" | "isPlaying" | "playbackRate" | "chosenPlaybackRate"
  >,
  projectPath: string,
  wasAvailable: boolean | null,
): Partial<Pick<DawState, "playbackRate">> {
  if (
    wasAvailable === null ||
    wasAvailable === playbackSpeedAvailable(projectPath)
  ) {
    return {};
  }
  if (s.followingClientId != null) return {};
  const prevChosen = wasAvailable ? s.chosenPlaybackRate : 1;
  if (s.isPlaying && (s.playbackRate < 0 || s.playbackRate > prevChosen)) {
    return {};
  }
  return {
    playbackRate: effectiveChosen({
      chosenPlaybackRate: s.chosenPlaybackRate,
      projectPath,
    }),
  };
}
