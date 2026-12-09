export type LaneItem = { id: string; start: number; end?: number };

export const LANE_JUMP = 10;

export function orderLaneItems<T extends LaneItem>(items: readonly T[]): T[] {
  return items
    .map((item, index) => ({ item, index }))
    .sort((a, b) => a.item.start - b.item.start || a.index - b.index)
    .map(({ item }) => item);
}

function closestStart<T extends LaneItem>(
  candidates: readonly T[],
  at: number,
): T | null {
  let nearest: T | null = null;
  for (const item of candidates) {
    const gap = Math.abs(item.start - at);
    const best = nearest === null ? Infinity : Math.abs(nearest.start - at);
    if (gap < best || (gap === best && nearest && item.start < nearest.start)) {
      nearest = item;
    }
  }
  return nearest;
}

function landingItem<T extends LaneItem>(
  candidates: readonly T[],
  from: LaneItem,
): T | null {
  const covering = candidates.filter(
    (item) =>
      item.end !== undefined &&
      item.start <= from.start &&
      from.start < item.end,
  );
  const latest = covering.reduce<T | null>(
    (best, item) => (best === null || item.start > best.start ? item : best),
    null,
  );
  return latest ?? closestStart(candidates, from.start);
}

export function nextLaneItem<T extends LaneItem>(
  lanes: readonly (readonly T[])[],
  laneIndex: number,
  itemId: string,
  direction: 1 | -1,
): { lane: number; item: T } | null {
  const from = lanes[laneIndex]?.find((item) => item.id === itemId);
  if (!from) return null;
  for (
    let lane = laneIndex + direction;
    lane >= 0 && lane < lanes.length;
    lane += direction
  ) {
    const item = landingItem(lanes[lane] ?? [], from);
    if (item) return { lane, item };
  }
  return null;
}

export function activeLaneFor(
  laneIds: readonly string[],
  selectedTrackIds: readonly string[],
  hasItems: (laneId: string) => boolean = () => true,
): string | null {
  return (
    laneIds.find((id) => selectedTrackIds.includes(id) && hasItems(id)) ??
    laneIds.find(hasItems) ??
    laneIds[0] ??
    null
  );
}

export function jumpLaneItem<T extends { id: string }>(
  items: readonly T[],
  itemId: string,
  direction: 1 | -1,
): T | null {
  const index = items.findIndex((item) => item.id === itemId);
  if (index < 0) return null;
  const target = Math.min(
    items.length - 1,
    Math.max(0, index + direction * LANE_JUMP),
  );
  return items[target] ?? null;
}
