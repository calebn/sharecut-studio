import { playSpan } from "../../commands/playSpan";
import type { ExecuteResult } from "../../commands/types";
import { ownHearing } from "../../state/agentAudition";
import { useDawStore } from "../../state/dawStore";

type ActivePreview = {
  id: number;
  soloBefore: Record<string, boolean>;
  onStop: () => void;
};

let nextPreviewId = 1;
let activePreview: ActivePreview | null = null;

/**
 * Shared Prepare solo-preview coordinator across SourceCard and TopologyCards
 * (#5839). Captures the true pre-preview `soloTracks` map once across consecutive
 * switches so stopping or unmounting never leaves another track stuck soloed.
 */
export function startSoloSpanPreview(opts: {
  trackId: string;
  start: number;
  end: number;
  onStop: () => void;
}): { status: "ok"; token: number } | { status: "disabled"; reason: string } {
  const store = useDawStore.getState();
  let captured = store.soloTracks;
  const result: ExecuteResult = playSpan(opts.start, opts.end, 0, () => {
    captured = activePreview
      ? activePreview.soloBefore
      : ownHearing(store).soloTracks;
    store.setSoloMap({ [opts.trackId]: true });
    store.setSoloPreview(true);
  });
  if (result.status === "disabled") {
    return result;
  }
  const previous = activePreview;
  const token = nextPreviewId++;
  activePreview = { id: token, soloBefore: captured, onStop: opts.onStop };
  if (previous) {
    previous.onStop();
  }
  return { status: "ok", token };
}

/**
 * Restore the pre-preview solo map when `token` (or any preview when null) is active.
 * Safe no-op once another preview owner has taken over.
 */
export function stopSoloSpanPreview(token: number | null): void {
  if (!activePreview) return;
  if (token !== null && activePreview.id !== token) return;
  const current = activePreview;
  activePreview = null;
  const store = useDawStore.getState();
  store.setSoloMap(current.soloBefore);
  store.setSoloPreview(false);
  current.onStop();
}
