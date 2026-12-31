import { isJoin } from "../edit/joinRender";
import { type ClipRow } from "../types/project";
import { clipRowDuringRoll, type RollPreview } from "../utils/clipEdgePreview";

export interface JoinPair {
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

/** Patch already-windowed visible joins with live `rollPreview` rows in O(|visible|). */
export function patchJoinsWithRoll(
  joins: readonly JoinPair[],
  roll: RollPreview | null,
): readonly JoinPair[] {
  if (!roll) return joins;
  let out: JoinPair[] | null = null;
  for (let i = 0; i < joins.length; i += 1) {
    const join = joins[i]!;
    const touches =
      join.left.id === roll.leftClipId ||
      join.left.id === roll.rightClipId ||
      join.right.id === roll.leftClipId ||
      join.right.id === roll.rightClipId;
    if (!touches) {
      if (out) out.push(join);
      continue;
    }
    const left = clipRowDuringRoll(join.left, roll);
    const right = clipRowDuringRoll(join.right, roll);
    out ??= joins.slice(0, i);
    if (isJoin(left, right)) {
      out.push({ id: `join-${right.id}`, left, right });
    }
  }
  return out ?? joins;
}

/** Canonical injective key for the set of currently moving clip IDs. */
export function movingClipIdsKey(
  hideClipIds: ReadonlySet<string> | undefined,
  previewStartById: Readonly<Record<string, number>>,
): string {
  const ids: string[] = [];
  if (hideClipIds && hideClipIds.size > 0) {
    for (const id of hideClipIds) ids.push(id);
  }
  for (const key in previewStartById) {
    if (
      Object.hasOwn(previewStartById, key) &&
      previewStartById[key] != null &&
      !hideClipIds?.has(key)
    ) {
      ids.push(key);
    }
  }
  if (ids.length === 0) return "";
  if (ids.length === 1) return JSON.stringify(ids);
  ids.sort();
  return JSON.stringify(ids);
}
