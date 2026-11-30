import { useLayoutEffect } from "react";
import { isFrozenReviewKey, onFrozenReviewChange } from "../frozenReview";
import { isShareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { isRangeSelection } from "../state/selection";

/**
 * Keeps the store's `frozenReview` in step with what the link's bootstrap
 * said. A link that turns frozen mid-session drops any range selection, so no
 * Cut stays offered on words that can no longer be cut.
 */
export function useFrozenReviewSync(projectPath: string): void {
  useLayoutEffect(() => {
    const apply = (frozenReview: boolean) => {
      const store = useDawStore.getState();
      if (store.frozenReview === frozenReview) return;
      useDawStore.setState({ frozenReview });
      if (frozenReview && isRangeSelection(store.selection))
        store.setSelection(null);
    };
    if (!isShareProjectKey(projectPath)) {
      apply(false);
      return;
    }
    apply(isFrozenReviewKey(projectPath));
    return onFrozenReviewChange(() => apply(isFrozenReviewKey(projectPath)));
  }, [projectPath]);
}
