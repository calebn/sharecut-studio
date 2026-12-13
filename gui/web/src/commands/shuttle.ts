import { isFrozenReviewKey } from "../frozenReview";
import { useDawStore } from "../state/dawStore";
import { effectiveChosen } from "../state/playbackSpeed";

const SCAN_RATES = [2, 4] as const;
const REVERSE_SCAN_RATES = [-1, -2, -4] as const;

export const REVERSE_PUBLISHED_REASON =
  "Reverse playback isn't available on a published copy.";

export function shuttleForward(): void {
  const s = useDawStore.getState();
  const chosen = effectiveChosen(s);
  const episodePlaying = s.isPlaying && s.sourcePreview === null;
  const next =
    episodePlaying && s.playbackRate > 0
      ? (SCAN_RATES.find((rate) => rate > s.playbackRate) ?? 4)
      : chosen;
  if (s.sourcePreview !== null) s.setIsPlaying(false);
  if (!episodePlaying) useDawStore.getState().setIsPlaying(true);
  useDawStore.getState().setPlaybackRate(next);
  useDawStore.getState().announceStatus(`Playing ${next}×`, { toast: false });
}

export function shuttleBack(): void {
  const s = useDawStore.getState();
  if (isFrozenReviewKey(s.projectPath)) {
    s.announceStatus(REVERSE_PUBLISHED_REASON, { toast: false });
    return;
  }
  const episodePlaying = s.isPlaying && s.sourcePreview === null;
  const next =
    episodePlaying && s.playbackRate < 0
      ? (REVERSE_SCAN_RATES.find((rate) => rate < s.playbackRate) ?? -4)
      : -1;
  if (s.sourcePreview !== null) s.setIsPlaying(false);
  if (!episodePlaying) useDawStore.getState().setIsPlaying(true);
  useDawStore.getState().setPlaybackRate(next);
  useDawStore.getState().announceStatus(`Playing ${next}×`, { toast: false });
}
