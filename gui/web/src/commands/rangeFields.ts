import { useDawStore } from "../state/dawStore";
import type { ExactRangeTarget } from "../types/project";

export function commitRangeField(target: ExactRangeTarget): void {
  useDawStore.getState().commitRange(target, { shownOn: [] });
}

export function selectRangeOccurrence(target: ExactRangeTarget): void {
  useDawStore
    .getState()
    .setSelection({ kind: "range", target }, { shownOn: [] });
}
