import { isJoin } from "../edit/joinRender";
import { type ClipRow } from "../types/project";
import { clipRowDuringRoll, type RollPreview } from "../utils/clipEdgePreview";

interface JoinPair {
  id: string;
  left: ClipRow;
  right: ClipRow;
}

export function joinPairs(
  clips: readonly ClipRow[],
  roll: RollPreview | null,
  isMoving: (id: string) => boolean,
): readonly JoinPair[] {
  const pairs: JoinPair[] = [];
  for (let i = 1; i < clips.length; i += 1) {
    const prev = clips[i - 1];
    const curr = clips[i];
    if (prev === undefined || curr === undefined) {
      continue;
    }
    if (isMoving(prev.id) || isMoving(curr.id)) {
      continue;
    }
    const left = clipRowDuringRoll(prev, roll);
    const right = clipRowDuringRoll(curr, roll);
    if (isJoin(left, right)) {
      pairs.push({ id: `join-${right.id}`, left, right });
    }
  }
  return pairs;
}
