import {
  type AnchoredPlacement,
  type AnchorRect,
  type PanelSize,
  type PlacementViewport,
  placeAnchoredExcluding,
} from "../../ui/anchoredPlacement";

export type ScriptBarInput = {
  readonly selection: AnchorRect;
  readonly anchorLeft: number;
  readonly avoidStart: number;
  readonly pinned: boolean;
  readonly panel: PanelSize;
  readonly viewport: PlacementViewport;
  readonly region: AnchorRect;
  readonly corner: AnchorRect | null;
  readonly header?: AnchorRect | null;
  readonly margin: number;
  readonly gap: number;
  readonly avoid?: readonly AnchorRect[];
  readonly prefer?: "below" | "above" | null;
};

const MIN_CAPPED_WIDTH = 4;

export function placeScriptBar(input: ScriptBarInput): AnchoredPlacement {
  const {
    selection,
    anchorLeft,
    avoidStart,
    pinned,
    panel,
    viewport,
    region,
    corner,
    margin,
    gap,
    prefer = null,
  } = input;
  const hasCorner =
    corner !== null && corner.right > corner.left && corner.bottom > corner.top;
  const obstacles = [...(input.avoid ?? []), ...(hasCorner ? [corner] : [])];
  const minLeft = viewport.left + margin;
  const maxWidth = Math.max(0, viewport.width - 2 * margin);
  const maxHeight = Math.max(0, viewport.height - 2 * margin);
  const width = Math.min(panel.width, maxWidth);
  const height = Math.min(panel.height, maxHeight);
  const rightLimit = minLeft + maxWidth;
  const clampLeft = (wanted: number) =>
    Math.max(minLeft, Math.min(wanted, rightLimit - width));
  const clampTop = (wanted: number) =>
    Math.max(
      viewport.top + margin,
      Math.min(wanted, viewport.top + viewport.height - margin - height),
    );
  const placed = (
    left: number,
    top: number,
    side: "below" | "above" | "dock",
  ) => ({
    left,
    top,
    maxHeight,
    maxWidth,
    side,
    covered: false,
  });
  const beside = clampLeft(anchorLeft);

  const meets = (left: number, top: number, boxes: readonly AnchorRect[]) =>
    boxes.some(
      (box) =>
        left < box.right &&
        left + width > box.left &&
        top < box.bottom &&
        top + height > box.top,
    );
  const clear = (top: number, edge = margin) =>
    top >= region.top + edge &&
    top + height <= region.bottom - edge &&
    !meets(beside, top, obstacles);

  if (!pinned) {
    const below = selection.bottom + gap;
    if (clear(below)) return placed(beside, below, "below");
    const above = selection.top - gap - height;
    if (clear(above)) return placed(beside, above, "above");
    const foot = region.bottom - height;
    const head = region.top;
    const lower =
      (selection.top + selection.bottom) / 2 > (region.top + region.bottom) / 2;
    const edges: ("below" | "above")[] =
      prefer === "above"
        ? ["above", "below"]
        : prefer === "below"
          ? ["below", "above"]
          : lower
            ? ["above", "below"]
            : ["below", "above"];
    for (const edge of edges) {
      const top = edge === "below" ? foot : head;
      if (clear(top, 0)) return placed(beside, top, edge);
    }
  }

  const clearOfHeaders = Math.max(
    minLeft,
    avoidStart > 0 ? avoidStart + gap : 0,
  );
  const stacked = hasCorner
    ? clampTop(corner.top - gap - height)
    : clampTop(Math.max(region.top + margin, region.bottom - margin - height));
  const flush = hasCorner ? corner.right - width : beside;
  const sidePane =
    pinned &&
    region.left > clearOfHeaders &&
    region.right <= rightLimit + margin &&
    region.top < stacked + height &&
    region.bottom > stacked;
  const sideGuards = [...(input.avoid ?? []), ...(sidePane ? [region] : [])];
  const sides = sideGuards.filter(
    (box) => box.top < stacked + height && box.bottom > stacked,
  );
  const awayFrom = Math.min(Infinity, ...sides.map((box) => box.left));
  const spots = [
    ...(hasCorner
      ? [
          {
            left: corner.left - gap - width,
            top: clampTop((corner.top + corner.bottom) / 2 - height / 2),
          },
        ]
      : []),
    { left: flush, top: stacked },
    { left: clearOfHeaders, top: stacked },
  ];
  const onPane = (rect: AnchorRect): AnchorRect[] => {
    const clipped = {
      ...rect,
      top: Math.max(rect.top, input.header?.top ?? rect.top),
      bottom: Math.min(rect.bottom, region.bottom),
    };
    return clipped.bottom > clipped.top ? [clipped] : [];
  };
  const clearSpot = (top: number) =>
    top >= viewport.top + margin &&
    top + height <= viewport.top + viewport.height - margin &&
    !meets(beside, top, [
      ...(input.avoid ?? []).flatMap(onPane),
      ...(hasCorner ? [corner] : []),
      selection,
    ]);
  const hdr = input.header ?? null;
  const overlapsHeader = (left: number, top: number, wide: number) =>
    hdr !== null &&
    left < hdr.right &&
    left + wide > hdr.left &&
    top < hdr.bottom &&
    top + height > hdr.top;
  const aboveHeader = hdr
    ? [hdr.top - gap - height].find(clearSpot)
    : undefined;
  const fits = spots.find(
    (spot) =>
      spot.left >= clearOfHeaders &&
      spot.left + width <= rightLimit &&
      !meets(spot.left, spot.top, sideGuards),
  );
  const room = awayFrom - gap - clearOfHeaders;
  const cappedWide = Math.min(room, maxWidth);
  if (!fits && sides.length > 0 && room >= height * MIN_CAPPED_WIDTH) {
    if (
      aboveHeader !== undefined &&
      overlapsHeader(clearOfHeaders, stacked, cappedWide)
    )
      return placed(beside, aboveHeader, "dock");
    return {
      ...placed(clearOfHeaders, stacked, "dock"),
      maxWidth: Math.min(room, maxWidth),
    };
  }
  const last = {
    left: hasCorner ? clampLeft(flush) : beside,
    top: stacked,
  };
  if (
    fits &&
    aboveHeader !== undefined &&
    overlapsHeader(fits.left, fits.top, width)
  )
    return placed(beside, aboveHeader, "dock");
  const stuck = !fits && !pinned && meets(last.left, last.top, [selection]);
  const blocked =
    !fits && meets(last.left, last.top, [...obstacles, selection]);
  const overHeader = stuck || blocked ? aboveHeader : undefined;
  const offWord = stuck
    ? [selection.top - gap - height, selection.bottom + gap]
        .map((top) => clampTop(top))
        .find((top) => !meets(beside, top, [selection]))
    : undefined;
  const lastTop = overHeader ?? offWord;
  const spot =
    fits ?? (lastTop === undefined ? last : { left: beside, top: lastTop });
  return placed(spot.left, spot.top, "dock");
}

function rectsOverlap(a: AnchorRect, b: AnchorRect): boolean {
  return (
    a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top
  );
}

/**
 * Places a timeline-anchored bar clear of `excluded`, narrowing `avail` when
 * its natural width would cross into `avoidBox` (such as an open Script FindBar).
 */
export function placeClearOfExclusion({
  anchor,
  panel,
  naturalWidth,
  viewport,
  excluded,
  avoidBox,
  within,
  margin,
  gap,
  clearTop,
  prefer = "above",
}: {
  anchor: AnchorRect;
  panel: PanelSize;
  naturalWidth: number;
  viewport: PlacementViewport;
  excluded: readonly AnchorRect[];
  avoidBox: AnchorRect;
  within: AnchorRect;
  margin: number;
  gap: number;
  clearTop: number;
  prefer?: "below" | "above";
}): { placed: AnchoredPlacement; avail: number | null } {
  const naturalPanel = {
    width: Math.max(naturalWidth, panel.width),
    height: panel.height,
  };
  const options = { margin, gap, align: "center" as const, prefer, clearTop };
  const placed = placeAnchoredExcluding(
    anchor,
    naturalPanel,
    viewport,
    excluded,
    within,
    options,
  );
  const placedWidth = Math.min(naturalPanel.width, placed.maxWidth);
  const placedHeight = Math.min(naturalPanel.height, placed.maxHeight);
  const naturalRect: AnchorRect = {
    left: placed.left,
    top: placed.top,
    right: placed.left + placedWidth,
    bottom: placed.top + placedHeight,
  };
  if (!rectsOverlap(naturalRect, avoidBox)) {
    return { placed, avail: null };
  }
  const leftEdge = Math.max(viewport.left, within.left) + margin;
  const room = Math.floor(avoidBox.left - gap - leftEdge);
  if (room <= 0) {
    return { placed, avail: null };
  }
  const fitted = placeAnchoredExcluding(
    anchor,
    { width: Math.min(panel.width, room), height: panel.height },
    viewport,
    excluded,
    within,
    options,
  );
  return {
    placed: { ...fitted, maxWidth: Math.min(fitted.maxWidth, room) },
    avail: naturalPanel.width > room ? room : null,
  };
}
