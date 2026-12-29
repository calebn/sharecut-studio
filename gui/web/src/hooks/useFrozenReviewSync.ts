import { useLayoutEffect } from "react";
import { isFrozenReviewKey, onFrozenReviewChange } from "../frozenReview";
import { isShareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { isRangeSelection } from "../state/selection";
import {
  isSharingPausedKey,
  onSharingPausedChange,
} from "../utils/pausedShares";

/**
 * Keeps the store's `frozenReview` in step with later changes to what the
 * link's bootstrap said; `hydrate` writes the first value. A link that turns
 * frozen mid-session drops any range selection, so no Cut stays offered on
 * words that can no longer be cut. So does one whose host pauses updates; what
 * the link may do then changes, so its capabilities are handed out anew.
 */
export function useFrozenReviewSync(projectPath: string): void {
  useLayoutEffect(() => {
    let seen = useDawStore.getState().frozenReview;
    const apply = (frozenReview: boolean) => {
      const flipped = seen !== frozenReview;
      seen = frozenReview;
      const store = useDawStore.getState();
      if (store.frozenReview !== frozenReview)
        useDawStore.setState({ frozenReview });
      if (flipped && frozenReview && isRangeSelection(store.selection))
        store.setSelection(null, null);
    };
    if (!isShareProjectKey(projectPath)) {
      apply(false);
      return;
    }
    apply(isFrozenReviewKey(projectPath));
    const offs = [
      onFrozenReviewChange(() => apply(isFrozenReviewKey(projectPath))),
      onSharingPausedChange(() => {
        const store = useDawStore.getState();
        useDawStore.setState({
          shareCapabilities: store.shareCapabilities && [
            ...store.shareCapabilities,
          ],
        });
        if (
          isSharingPausedKey(projectPath) &&
          isRangeSelection(store.selection)
        )
          store.setSelection(null, null);
      }),
    ];
    return () => {
      for (const off of offs) off();
    };
  }, [projectPath]);
}
