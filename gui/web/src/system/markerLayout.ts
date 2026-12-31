import { clamp } from "../utils/math";
import { xAtTime } from "./rulerMath";

export type LaneMarker =
  | {
      kind: "chapter";
      id: string;
      start: number;
      title: string;
    }
  | {
      kind: "comment";
      id: string;
      start: number;
      end?: number;
      author: string;
      audioRemoved?: boolean;
    }
  | {
      kind: "clip";
      id: string;
      start: number;
      end: number;
      title: string;
      proposed?: boolean;
    };

const MARKER_GLYPH_PX = 16;
const BRACKET_PX = 6;
/** `.sys-marker-hit` inline gap (`var(--space-1)`), so drawn `[ ]` spans at least 20 px (1.25 glyphs). */
const CLIP_GAP_PX = 4;
const CLIP_MIN_PX = 2 * BRACKET_PX + 2 * CLIP_GAP_PX;
const STACK_CHIP_GAP_PX = 2;
const STACK_CHIP_PX = 40;
const MARKER_REACH_PX = 14;
const CULL_PX = 64;
/** Keeps a clip that spans the episode from becoming a 20000 px box: a drawing reaches this far past the lane at most. */
const CLAMP_PX = 512;

export type PlacedMarker = {
  type: "marker";
  marker: LaneMarker;
  left: number;
  right: number;
  /** Where a chapter's title is cut off. */
  titleEnd: number;
  startVisible: boolean;
  endVisible: boolean;
  /** A "+N" chip sits just after this marker's start. */
  stacked: boolean;
  reachStart: number;
  reachEnd: number;
};

export type PlacedStack = {
  type: "stack";
  hidden: readonly LaneMarker[];
  left: number;
  right: number;
  reachStart: number;
  reachEnd: number;
};

export type StackButtonMetrics = {
  count: number;
  width: number;
  borderStart: number;
  borderEnd: number;
};

type PlacedItem = PlacedMarker | PlacedStack;

type Footprint = {
  marker: LaneMarker;
  l: number;
  r: number;
  x0: number;
  x1: number;
};

export function isRange(marker: LaneMarker): boolean {
  return (
    marker.kind === "clip" ||
    (marker.kind === "comment" &&
      marker.end !== undefined &&
      marker.end > marker.start)
  );
}

export function markerEnd(marker: LaneMarker): number {
  return marker.kind === "chapter"
    ? marker.start
    : (marker.end ?? marker.start);
}

function footprint(
  marker: LaneMarker,
  start: number,
  pxPerSecond: number,
  unit: number,
): Footprint {
  const glyph = MARKER_GLYPH_PX * unit;
  const clipMin = CLIP_MIN_PX * unit;
  const x0 = xAtTime(marker.start, start, pxPerSecond);
  const x1 = xAtTime(markerEnd(marker), start, pxPerSecond);
  switch (marker.kind) {
    case "chapter":
      return { marker, l: x0, r: x0 + glyph, x0, x1 };
    case "comment":
      return isRange(marker)
        ? { marker, l: x0, r: Math.max(x1, x0 + glyph), x0, x1 }
        : {
            marker,
            l: x0 - glyph / 2,
            r: x0 + glyph / 2,
            x0,
            x1: x0,
          };
    case "clip":
      return { marker, l: x0, r: Math.max(x1, x0 + clipMin), x0, x1 };
  }
}

class MinHeap<T> {
  private readonly items: T[] = [];
  private readonly less: (a: T, b: T) => boolean;

  constructor(less: (a: T, b: T) => boolean) {
    this.less = less;
  }

  get size(): number {
    return this.items.length;
  }

  peek(): T | undefined {
    return this.items[0];
  }

  push(value: T): void {
    const items = this.items;
    let i = items.length;
    items.push(value);
    while (i > 0) {
      const p = (i - 1) >> 1;
      const parent = items[p]!;
      if (!this.less(value, parent)) break;
      items[i] = parent;
      i = p;
    }
    items[i] = value;
  }

  pop(): T | undefined {
    const items = this.items;
    const n = items.length;
    if (n === 0) return undefined;
    const top = items[0]!;
    const last = items.pop()!;
    const m = n - 1;
    if (m > 0) {
      let i = 0;
      const half = m >> 1;
      while (i < half) {
        let child = (i << 1) + 1;
        const right = child + 1;
        if (right < m && this.less(items[right]!, items[child]!)) {
          child = right;
        }
        if (!this.less(items[child]!, last)) break;
        items[i] = items[child]!;
        i = child;
      }
      items[i] = last;
    }
    return top;
  }
}

function isPointCommentItem(item: PlacedItem): item is PlacedMarker {
  return (
    item.type === "marker" &&
    item.marker.kind === "comment" &&
    !isRange(item.marker)
  );
}

/**
 * Sweep sorted `targets` against sorted `sources` (both ascending) to find the
 * extreme `sourceVal` (max when `dir === "before"`, min when `dir === "after"`)
 * among sources whose `sourceLimit` sits on the requested side of `targetVal`,
 * excluding the target itself.
 */
function sweepExtremum(
  dir: "before" | "after",
  targets: readonly number[],
  sources: readonly number[],
  targetVal: (i: number) => number,
  sourceLimit: (j: number) => number,
  sourceVal: (j: number) => number,
  onMatch: (targetIdx: number, extremum: number) => void,
): void {
  const before = dir === "before";
  const step = before ? 1 : -1;
  let j = before ? 0 : sources.length - 1;
  let hasBest = false;
  let bestVal = 0;
  let bestIdx = -1;
  let hasSecond = false;
  let secondVal = 0;
  for (
    let k = before ? 0 : targets.length - 1;
    before ? k < targets.length : k >= 0;
    k += step
  ) {
    const i = targets[k]!;
    const limit = targetVal(i);
    while (before ? j < sources.length : j >= 0) {
      const sIdx = sources[j]!;
      const sLimit = sourceLimit(sIdx);
      if (before ? sLimit > limit : sLimit < limit) break;
      const v = sourceVal(sIdx);
      if (!hasBest || (before ? v >= bestVal : v <= bestVal)) {
        if (hasBest) {
          secondVal = bestVal;
          hasSecond = true;
        }
        bestVal = v;
        bestIdx = sIdx;
        hasBest = true;
      } else if (!hasSecond || (before ? v > secondVal : v < secondVal)) {
        secondVal = v;
        hasSecond = true;
      }
      j += step;
    }
    if (bestIdx !== i) {
      if (hasBest) onMatch(i, bestVal);
    } else if (hasSecond) {
      onMatch(i, secondVal);
    }
  }
}

/**
 * Markers whose glyphs overlap fold into one: the earliest stays and a "+N"
 * chip right after it carries the rest, so a press never lands on two. A
 * span (a clip, a range comment) is drawn behind the markers inside it and
 * does not fold them; only its start glyph, its chip and a bracket's end
 * glyph do. Positions are held to the lane plus `CLAMP_PX`, but culling and
 * folding use the true footprint. Every size scales with
 * `rootFontPx / 16` because the drawing is rem-sized: at a larger root a
 * 16 px layout would let a neighbour's reach cover a pin's glyph.
 */
export function layoutMarkers(
  markers: readonly LaneMarker[],
  start: number,
  pxPerSecond: number,
  width: number,
  pinnedId?: string,
  stackButtons?: ReadonlyMap<string, StackButtonMetrics>,
  rootFontPx = 16,
): PlacedItem[] {
  const unit = rootFontPx / 16;
  const glyph = MARKER_GLYPH_PX * unit;
  const bracketPx = BRACKET_PX * unit;
  const clipMin = CLIP_MIN_PX * unit;
  const chipGap = STACK_CHIP_GAP_PX * unit;
  const chipWidth = STACK_CHIP_PX * unit;
  const reachMax = MARKER_REACH_PX * unit;
  const held = (x: number) => clamp(x, -CLAMP_PX, width + CLAMP_PX);
  const all = markers.map((marker) =>
    footprint(marker, start, pxPerSecond, unit),
  );
  const pinned =
    pinnedId === undefined
      ? undefined
      : all.find((foot) => foot.marker.id === pinnedId);
  const feet = (
    pinned ? all.filter((foot) => foot !== pinned) : all.slice()
  ).sort((a, b) => a.l - b.l || a.marker.id.localeCompare(b.marker.id));

  const chipFitsInside = (head: Footprint) =>
    head.marker.kind === "clip" &&
    head.l + glyph + chipGap + chipWidth + chipGap <= head.r - bracketPx;
  const chipLeftOf = (head: Footprint, inside: boolean) =>
    head.marker.kind === "clip" && !inside
      ? head.r + chipGap
      : head.l + glyph + chipGap;

  type Group = {
    index: number;
    head: Footprint;
    rest: Footprint[];
    inside: boolean;
    chipLeft: number;
    chipRight: number;
    endTrigger: number;
    inEndActive: boolean;
  };
  const groups: Group[] = [];
  const startActive: Group[] = [];
  const outsideClipActive: Group[] = [];
  const pendingEnd = new MinHeap<Group>((a, b) => a.endTrigger < b.endTrigger);
  const endActiveByEnd = new MinHeap<Group>((a, b) => a.head.r < b.head.r);
  const endActiveByIndex = new MinHeap<Group>((a, b) => a.index < b.index);

  const groupCovers = (group: Group, foot: Footprint) => {
    if (group.head.marker.kind === "clip") {
      const hasChip = group.rest.length > 0;
      const startReach =
        hasChip && group.inside
          ? group.chipRight
          : group.head.r <= group.head.l + clipMin
            ? group.head.r
            : group.head.l + glyph;
      if (foot.l < startReach) return true;
      if (foot.l < group.head.r && foot.l + glyph > group.head.r - bracketPx) {
        return true;
      }
      return (
        hasChip &&
        !group.inside &&
        foot.l < group.chipRight &&
        foot.r > group.chipLeft
      );
    }
    const reach =
      group.rest.length > 0 ? group.chipRight : group.head.l + glyph;
    return foot.l < reach;
  };

  for (const foot of feet) {
    // Retire groups whose start/outside-chip reach no longer reaches foot.l.
    let writeStart = 0;
    for (let i = 0; i < startActive.length; i += 1) {
      const g = startActive[i]!;
      if (foot.l < g.chipRight) {
        startActive[writeStart++] = g;
      }
    }
    startActive.length = writeStart;

    let writeOutside = 0;
    for (let i = 0; i < outsideClipActive.length; i += 1) {
      const g = outsideClipActive[i]!;
      if (foot.l < g.chipRight) {
        outsideClipActive[writeOutside++] = g;
      }
    }
    outsideClipActive.length = writeOutside;

    while (pendingEnd.size > 0 && pendingEnd.peek()!.endTrigger < foot.l) {
      const g = pendingEnd.pop()!;
      g.inEndActive = true;
      endActiveByEnd.push(g);
      endActiveByIndex.push(g);
    }
    while (endActiveByEnd.size > 0 && endActiveByEnd.peek()!.head.r <= foot.l) {
      endActiveByEnd.pop()!.inEndActive = false;
    }
    while (endActiveByIndex.size > 0 && !endActiveByIndex.peek()!.inEndActive) {
      endActiveByIndex.pop();
    }

    let owner = endActiveByIndex.peek();
    for (let i = 0; i < startActive.length; i += 1) {
      const g = startActive[i]!;
      if ((!owner || g.index < owner.index) && groupCovers(g, foot)) {
        owner = g;
      }
    }
    for (let i = 0; i < outsideClipActive.length; i += 1) {
      const g = outsideClipActive[i]!;
      if ((!owner || g.index < owner.index) && groupCovers(g, foot)) {
        owner = g;
      }
    }

    if (owner) {
      owner.rest.push(foot);
    } else {
      const inside = chipFitsInside(foot);
      const chipLeft = chipLeftOf(foot, inside);
      const chipRight = chipLeft + chipWidth;
      const group: Group = {
        index: groups.length,
        head: foot,
        rest: [],
        inside,
        chipLeft,
        chipRight,
        endTrigger: foot.r - bracketPx - glyph,
        inEndActive: false,
      };
      groups.push(group);
      if (foot.marker.kind === "clip" && !inside) {
        outsideClipActive.push(group);
      } else {
        startActive.push(group);
        if (foot.marker.kind === "clip") {
          pendingEnd.push(group);
        }
      }
    }
  }

  type Open = {
    type: "marker";
    marker: LaneMarker;
    l: number;
    r: number;
    titleEnd: number;
    x0: number;
    x1: number;
    stacked: boolean;
  };
  type OpenStack = {
    type: "stack";
    hidden: readonly LaneMarker[];
    l: number;
    r: number;
    /** Where the head's start glyph ends: the chip's reach stops there, so the head's own edge keeps its hit area. */
    glyphEnd: number;
  };
  const place = (
    head: Footprint,
    titleEnd: number,
    stacked: boolean,
  ): Open => ({
    type: "marker",
    marker: head.marker,
    l: head.l,
    r: head.marker.kind === "chapter" ? titleEnd : head.r,
    titleEnd,
    x0: head.x0,
    x1: head.x1,
    stacked,
  });

  const items: (Open | OpenStack)[] = [];
  const chapterLimit = (
    head: Footprint,
    next: Footprint | undefined,
    end: number,
  ) =>
    Math.max(
      head.l + glyph,
      end -
        (head.marker.kind === "chapter" &&
        next?.marker.kind === "comment" &&
        !isRange(next.marker)
          ? 2 * reachMax
          : 0),
    );
  groups.forEach(({ head, rest, inside, chipLeft }, index) => {
    const next =
      pinned &&
      pinned.l > head.l &&
      pinned.l < (groups[index + 1]?.head.l ?? width)
        ? pinned
        : groups[index + 1]?.head;
    const nextLeft = Math.min(
      groups[index + 1]?.head.l ?? width,
      pinned && pinned.l > head.l ? pinned.l : width,
    );
    const chipInside =
      rest.length > 0 && (head.marker.kind !== "clip" || inside);
    const titleEnd =
      rest.length > 0
        ? Math.max(head.l + glyph, chipLeft)
        : chapterLimit(head, next, nextLeft);
    items.push(place(head, titleEnd, chipInside));
    if (rest.length > 0) {
      items.push({
        type: "stack",
        hidden: rest
          .sort((a, b) => a.l - b.l || a.marker.id.localeCompare(b.marker.id))
          .map((foot) => foot.marker),
        l: chipLeft,
        r: chipLeft + chipWidth,
        glyphEnd:
          head.marker.kind === "clip" && !chipInside ? head.r : head.l + glyph,
      });
    }
  });

  if (pinned) {
    const nextHead = groups.find((group) => group.head.l > pinned.l)?.head;
    const at = items.findIndex((item) => item.l > pinned.l);
    items.splice(
      at < 0 ? items.length : at,
      0,
      place(
        pinned,
        chapterLimit(pinned, nextHead, nextHead?.l ?? width),
        false,
      ),
    );
  }

  const near = items.filter(
    (item) =>
      (item.type === "marker" && item.marker.id === pinnedId) ||
      (item.r >= -CULL_PX && item.l <= width + CULL_PX),
  );
  const nearCount = near.length;
  const gapBefore = new Float64Array(nearCount);
  const gapAfter = new Float64Array(nearCount);
  const nearIndices = new Array<number>(nearCount);
  for (let i = 0; i < nearCount; i += 1) {
    const item = near[i]!;
    gapBefore[i] = item.type === "stack" ? item.l - item.glyphEnd : item.l;
    gapAfter[i] = width - item.r;
    nearIndices[i] = i;
  }
  const nearByL = nearIndices.slice().sort((a, b) => near[a]!.l - near[b]!.l);
  const nearByR = nearIndices.slice().sort((a, b) => near[a]!.r - near[b]!.r);
  sweepExtremum(
    "before",
    nearByL,
    nearByR,
    (i) => near[i]!.l,
    (j) => near[j]!.r,
    (j) => near[j]!.r,
    (i, maxR) => {
      gapBefore[i] = Math.min(gapBefore[i]!, near[i]!.l - maxR);
    },
  );
  sweepExtremum(
    "after",
    nearByR,
    nearByL,
    (i) => near[i]!.r,
    (j) => near[j]!.l,
    (j) => near[j]!.l,
    (i, minL) => {
      gapAfter[i] = Math.min(gapAfter[i]!, minL - near[i]!.r);
    },
  );

  const placed: PlacedItem[] = near.map((item, index): PlacedItem => {
    const reachStart = clamp(gapBefore[index]! / 2, 0, reachMax);
    const reachEnd = clamp(gapAfter[index]! / 2, 0, reachMax);
    if (item.type === "stack") {
      return {
        type: "stack",
        hidden: item.hidden,
        left: held(item.l),
        right: held(item.r),
        reachStart,
        reachEnd,
      };
    }
    return {
      type: "marker",
      marker: item.marker,
      left: held(item.l),
      right: held(item.r),
      titleEnd: held(item.titleEnd),
      startVisible: item.x0 >= -1 && item.x0 <= width + 1,
      endVisible: item.x1 >= -1 && item.x1 <= width + 1,
      stacked: item.stacked,
      reachStart,
      reachEnd,
    };
  });

  const sizeOf = (item: PlacedStack) => {
    const size = stackButtons?.get(item.hidden[0]?.id ?? "");
    return size?.count === item.hidden.length ? size : undefined;
  };
  const byLeft = (arr: readonly number[], itemsArr: readonly PlacedItem[]) =>
    arr.slice().sort((a, b) => itemsArr[a]!.left - itemsArr[b]!.left);
  const byRight = (arr: readonly number[], itemsArr: readonly PlacedItem[]) =>
    arr.slice().sort((a, b) => itemsArr[a]!.right - itemsArr[b]!.right);

  const pointIndices: number[] = [];
  const sizedStackIndices: number[] = [];
  const nonSizedIndices: number[] = [];
  const stackSizes = new Map<number, StackButtonMetrics>();
  for (let i = 0; i < placed.length; i += 1) {
    const item = placed[i]!;
    if (isPointCommentItem(item)) pointIndices.push(i);
    const size = item.type === "stack" ? sizeOf(item) : undefined;
    if (size) {
      sizedStackIndices.push(i);
      stackSizes.set(i, size);
    } else {
      nonSizedIndices.push(i);
    }
  }
  if (pointIndices.length === 0) return placed;

  const ptsByL = byLeft(pointIndices, placed);
  const ptsByR = byRight(pointIndices, placed);
  const sizedByL = byLeft(sizedStackIndices, placed);
  const sizedByR = byRight(sizedStackIndices, placed);

  // Pass 3: tighten sized-stack reach against neighbouring point comments.
  if (sizedStackIndices.length > 0) {
    sweepExtremum(
      "before",
      sizedByL,
      ptsByR,
      (i) => placed[i]!.left,
      (j) => placed[j]!.right,
      (j) => placed[j]!.right,
      (i, maxPointR) => {
        const item = placed[i] as PlacedStack;
        const size = stackSizes.get(i)!;
        item.reachStart = Math.min(
          item.reachStart,
          clamp(
            item.left - maxPointR - reachMax + size.borderStart,
            0,
            reachMax,
          ),
        );
      },
    );
    sweepExtremum(
      "after",
      sizedByR,
      ptsByL,
      (i) => placed[i]!.right,
      (j) => placed[j]!.left,
      (j) => placed[j]!.left,
      (i, minPointL) => {
        const item = placed[i] as PlacedStack;
        const size = stackSizes.get(i)!;
        item.reachEnd = Math.min(
          item.reachEnd,
          clamp(
            minPointL - reachMax - item.left - size.width + size.borderEnd,
            0,
            reachMax,
          ),
        );
      },
    );
  }

  // Pass 4: compute final reach for point-comment markers against all items.
  for (const i of pointIndices) {
    const item = placed[i]!;
    item.reachStart = clamp(item.left / 2, 0, reachMax);
    item.reachEnd = clamp((width - item.right) / 2, 0, reachMax);
  }
  const nonSizedByR = byRight(nonSizedIndices, placed);
  const nonSizedByL = byLeft(nonSizedIndices, placed);
  sweepExtremum(
    "before",
    ptsByL,
    nonSizedByR,
    (i) => placed[i]!.left,
    (j) => placed[j]!.right,
    (j) => placed[j]!.right,
    (i, maxOtherR) => {
      const item = placed[i]!;
      item.reachStart = Math.min(
        item.reachStart,
        clamp((item.left - maxOtherR) / 2, 0, reachMax),
      );
    },
  );
  sweepExtremum(
    "after",
    ptsByR,
    nonSizedByL,
    (i) => placed[i]!.right,
    (j) => placed[j]!.left,
    (j) => placed[j]!.left,
    (i, minOtherL) => {
      const item = placed[i]!;
      item.reachEnd = Math.min(
        item.reachEnd,
        clamp((minOtherL - item.right) / 2, 0, reachMax),
      );
    },
  );

  if (sizedStackIndices.length > 0) {
    let j = 0;
    let bestSizedIdx = -1;
    let bestEffRight = Number.NEGATIVE_INFINITY;
    for (let k = 0; k < ptsByL.length; k += 1) {
      const i = ptsByL[k]!;
      const item = placed[i]!;
      while (j < sizedByR.length && placed[sizedByR[j]!]!.right <= item.left) {
        const sIdx = sizedByR[j]!;
        const sItem = placed[sIdx]!;
        const size = stackSizes.get(sIdx)!;
        const effRight =
          sItem.left +
          size.width +
          Math.max(0, sItem.reachEnd - size.borderEnd);
        if (bestSizedIdx < 0 || effRight > bestEffRight) {
          bestEffRight = effRight;
          bestSizedIdx = sIdx;
        }
        j += 1;
      }
      if (bestSizedIdx >= 0) {
        const sItem = placed[bestSizedIdx]!;
        const size = stackSizes.get(bestSizedIdx)!;
        const available =
          item.left -
          sItem.left -
          size.width -
          Math.max(0, sItem.reachEnd - size.borderEnd);
        item.reachStart = Math.min(
          item.reachStart,
          clamp(available, 0, reachMax),
        );
      }
    }

    sweepExtremum(
      "after",
      ptsByR,
      sizedByL,
      (i) => placed[i]!.right,
      (jIdx) => placed[jIdx]!.left,
      (jIdx) => {
        const sItem = placed[jIdx]!;
        const size = stackSizes.get(jIdx)!;
        return sItem.left - Math.max(0, sItem.reachStart - size.borderStart);
      },
      (i, minEffLeft) => {
        const item = placed[i]!;
        item.reachEnd = Math.min(
          item.reachEnd,
          clamp(minEffLeft - item.right, 0, reachMax),
        );
      },
    );
  }

  return placed;
}
