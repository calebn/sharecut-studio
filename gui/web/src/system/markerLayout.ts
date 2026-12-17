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
  const pinned = all.find((foot) => foot.marker.id === pinnedId);
  const feet = all
    .filter((foot) => foot !== pinned)
    .sort((a, b) => a.l - b.l || a.marker.id.localeCompare(b.marker.id));

  const chipFitsInside = (head: Footprint) =>
    head.marker.kind === "clip" &&
    head.l + glyph + chipGap + chipWidth + chipGap <= head.r - bracketPx;
  const chipLeftOf = (head: Footprint) =>
    head.marker.kind === "clip" && !chipFitsInside(head)
      ? head.r + chipGap
      : head.l + glyph + chipGap;

  type Group = { head: Footprint; rest: Footprint[] };
  const groups: Group[] = [];
  const groupCovers = (group: Group, foot: Footprint) => {
    const chipLeft = chipLeftOf(group.head);
    const chipRight = chipLeft + chipWidth;
    if (group.head.marker.kind === "clip") {
      const hasChip = group.rest.length > 0;
      const inside = chipFitsInside(group.head);
      const startReach =
        hasChip && inside
          ? chipRight
          : group.head.r <= group.head.l + clipMin
            ? group.head.r
            : group.head.l + glyph;
      if (foot.l < startReach) return true;
      if (foot.l < group.head.r && foot.l + glyph > group.head.r - bracketPx) {
        return true;
      }
      return hasChip && !inside && foot.l < chipRight && foot.r > chipLeft;
    }
    const reach = group.rest.length > 0 ? chipRight : group.head.l + glyph;
    return foot.l < reach;
  };
  for (const foot of feet) {
    const owner = groups.find((group) => groupCovers(group, foot));
    if (owner) owner.rest.push(foot);
    else groups.push({ head: foot, rest: [] });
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
  groups.forEach(({ head, rest }, index) => {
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
      rest.length > 0 && (head.marker.kind !== "clip" || chipFitsInside(head));
    const chipLeft = chipLeftOf(head);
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
  const placed = near.map((item, index): PlacedItem => {
    let gapBefore = item.type === "stack" ? item.l - item.glyphEnd : item.l;
    let gapAfter = width - item.r;
    near.forEach((other, at) => {
      if (at === index) return;
      if (other.r <= item.l) {
        gapBefore = Math.min(gapBefore, item.l - other.r);
      } else if (other.l >= item.r) {
        gapAfter = Math.min(gapAfter, other.l - item.r);
      }
    });
    const reachStart = clamp(gapBefore / 2, 0, reachMax);
    const reachEnd = clamp(gapAfter / 2, 0, reachMax);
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
  const stacks = placed.map((item) => {
    if (item.type !== "stack") return item;
    const size = sizeOf(item);
    if (!size) return item;
    let { reachStart, reachEnd } = item;
    for (const point of placed) {
      if (
        point.type !== "marker" ||
        point.marker.kind !== "comment" ||
        isRange(point.marker)
      ) {
        continue;
      }
      if (point.right <= item.left) {
        reachStart = Math.min(
          reachStart,
          clamp(
            item.left - point.right - reachMax + size.borderStart,
            0,
            reachMax,
          ),
        );
      } else if (point.left >= item.right) {
        reachEnd = Math.min(
          reachEnd,
          clamp(
            point.left - reachMax - item.left - size.width + size.borderEnd,
            0,
            reachMax,
          ),
        );
      }
    }
    return { ...item, reachStart, reachEnd };
  });
  return stacks.map((item) => {
    if (
      item.type !== "marker" ||
      item.marker.kind !== "comment" ||
      isRange(item.marker)
    ) {
      return item;
    }
    let reachStart = clamp(item.left / 2, 0, reachMax);
    let reachEnd = clamp((width - item.right) / 2, 0, reachMax);
    for (const other of stacks) {
      if (other === item) continue;
      const size = other.type === "stack" ? sizeOf(other) : undefined;
      if (other.right <= item.left) {
        const available = size
          ? item.left -
            other.left -
            size.width -
            Math.max(0, other.reachEnd - size.borderEnd)
          : (item.left - other.right) / 2;
        reachStart = Math.min(reachStart, clamp(available, 0, reachMax));
      } else if (other.left >= item.right) {
        const available = size
          ? other.left -
            Math.max(0, other.reachStart - size.borderStart) -
            item.right
          : (other.left - item.right) / 2;
        reachEnd = Math.min(reachEnd, clamp(available, 0, reachMax));
      }
    }
    return { ...item, reachStart, reachEnd };
  });
}
