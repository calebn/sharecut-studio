import { describe, expect, it } from "vitest";
import { at, first } from "../test/at";
import { clamp } from "../utils/math";
import {
  isRange,
  type LaneMarker,
  layoutMarkers,
  markerEnd,
  type PlacedMarker,
  type PlacedStack,
  type StackButtonMetrics,
} from "./markerLayout";
import { xAtTime } from "./rulerMath";

const ALL: readonly LaneMarker[] = [
  { kind: "chapter", id: "a", start: 1, title: "Cold open" },
  { kind: "comment", id: "b", start: 9, author: "Maya" },
  { kind: "comment", id: "c", start: 14, end: 19.5, author: "Anneke" },
  { kind: "chapter", id: "d", start: 24, title: "Interview" },
  { kind: "clip", id: "e", start: 30, end: 42, title: "Best joke" },
  { kind: "clip", id: "f", start: 46, end: 55, title: "Tight intro" },
];

const summary = (items: ReturnType<typeof layoutMarkers>) =>
  items.map((item) =>
    item.type === "marker"
      ? [item.marker.id, item.left, item.right, item.reachStart, item.reachEnd]
      : ["stack", item.left, item.right, item.reachStart, item.reachEnd],
  );

describe("layoutMarkers", () => {
  it("leaves a full point-comment target before optional chapter text", () => {
    const items = layoutMarkers(
      [
        {
          kind: "chapter",
          id: "chapter",
          start: 6,
          title: "Independent chapter",
        },
        { kind: "comment", id: "comment", start: 25, author: "Verifier" },
      ],
      0,
      5,
      360,
    );
    const chapter = items.find(
      (item) => item.type === "marker" && item.marker.id === "chapter",
    )!;
    const comment = items.find(
      (item) => item.type === "marker" && item.marker.id === "comment",
    )!;
    expect(
      comment.right - comment.left + comment.reachStart + comment.reachEnd,
    ).toBe(44);
    expect(chapter.right + chapter.reachEnd).toBeLessThanOrEqual(
      comment.left - comment.reachStart,
    );
    expect(chapter.right - chapter.left).toBeGreaterThanOrEqual(44);
  });

  it("uses the real stack ownership before Dee without changing the hidden identities", () => {
    const markers: LaneMarker[] = [
      { kind: "comment", id: "a", start: 5, author: "Ada" },
      { kind: "comment", id: "b", start: 5, author: "Ben" },
      { kind: "comment", id: "c", start: 5, author: "Cy" },
      { kind: "comment", id: "d", start: 20, author: "Dee" },
      { kind: "comment", id: "e", start: 30, author: "Eli" },
    ];
    const sizes = new Map([
      ["b", { count: 2, width: 32.40625, borderStart: 1, borderEnd: 1 }],
    ]);
    const items = layoutMarkers(markers, 0, 304 / 60, 304, undefined, sizes);
    const stack = items.find((item) => item.type === "stack")!;
    const dee = items.find(
      (item) => item.type === "marker" && item.marker.id === "d",
    )!;
    const eli = items.find(
      (item) => item.type === "marker" && item.marker.id === "e",
    )!;
    expect(
      stack.type === "stack" && stack.hidden.map((marker) => marker.id),
    ).toEqual(["b", "c"]);
    expect(dee.right - dee.left + dee.reachStart + dee.reachEnd).toBe(44);
    expect(eli.right - eli.left + eli.reachStart + eli.reachEnd).toBe(44);
    const stackOwnedEnd =
      stack.left + 32.40625 + Math.max(0, stack.reachEnd - 1);
    expect(stackOwnedEnd).toBeLessThanOrEqual(dee.left - dee.reachStart);
    expect(dee.right + dee.reachEnd).toBeLessThanOrEqual(
      eli.left - eli.reachStart,
    );
  });

  it("puts each kind where its drawing sits and reaches half the gap to a neighbour, 14 px at most", () => {
    expect(summary(layoutMarkers(ALL, 0, 6, 360))).toEqual([
      ["a", 6, 22, 3, 12],
      ["b", 46, 62, 12, 11],
      ["c", 84, 117, 11, 13.5],
      ["d", 144, 180, 13.5, 0],
      ["e", 180, 252, 0, 12],
      ["f", 276, 330, 12, 14],
    ]);
  });

  it("cuts a chapter's title off at the next marker, or the end of the lane", () => {
    const chapters = layoutMarkers(ALL, 0, 6, 360).filter(
      (i) => i.type === "marker" && i.marker.kind === "chapter",
    );
    expect(chapters.map((i) => i.type === "marker" && i.titleEnd)).toEqual([
      22, 180,
    ]);
    const last = layoutMarkers([ALL[3] as LaneMarker], 0, 6, 360);
    expect(last[0]).toMatchObject({ left: 144, titleEnd: 360 });
  });

  it("centres a point comment on its time and gives pins/flags 16 px and clips 20 px minimum", () => {
    const [pin, bar, clip] = layoutMarkers(
      [
        { kind: "comment", id: "p", start: 10, author: "Maya" },
        { kind: "comment", id: "q", start: 20, end: 20.2, author: "Maya" },
        { kind: "clip", id: "r", start: 30, end: 30.1, title: "Tiny" },
      ],
      0,
      10,
      400,
    );
    expect([pin, bar, clip].map((i) => [i?.left, i?.right])).toEqual([
      [92, 108],
      [200, 216],
      [300, 320],
    ]);
  });

  it("folds markers that overlap into the earliest and a +N chip after it", () => {
    const items = layoutMarkers(
      [
        { kind: "comment", id: "p1", start: 10, author: "Maya" },
        { kind: "comment", id: "p2", start: 10.5, author: "Anneke" },
        { kind: "chapter", id: "ch", start: 12, title: "Later" },
        { kind: "clip", id: "far", start: 20, end: 25, title: "Far" },
      ],
      0,
      6,
      360,
    );
    expect(summary(items)).toEqual([
      ["p1", 52, 68, 14, 1],
      ["stack", 70, 110, 1, 5],
      ["far", 120, 150, 5, 14],
    ]);
    const stack = items[1];
    expect(stack?.type === "stack" && stack.hidden.map((m) => m.id)).toEqual([
      "p2",
      "ch",
    ]);
  });

  it("lets the markers inside a long clip stand on its span, and folds only what lands on its start glyph or its chip", () => {
    const nested: LaneMarker[] = [
      { kind: "clip", id: "long", start: 0, end: 50, title: "Long" },
      { kind: "comment", id: "in1", start: 10, author: "A" },
      { kind: "comment", id: "in2", start: 20, author: "B" },
      { kind: "chapter", id: "after", start: 52, title: "After" },
    ];
    expect(summary(layoutMarkers(nested, 0, 6, 400))).toEqual([
      ["long", 0, 300, 0, 6],
      ["in1", 52, 68, 14, 14],
      ["in2", 112, 128, 14, 14],
      ["after", 312, 400, 6, 0],
    ]);
    const folded = layoutMarkers(
      [...nested, { kind: "chapter", id: "glyph", start: 0.5, title: "Glyph" }],
      0,
      6,
      400,
    );
    expect(summary(folded).slice(0, 2)).toEqual([
      ["long", 0, 300, 0, 6],
      ["stack", 18, 58, 1, 14],
    ]);
    expect(folded[0]).toMatchObject({ stacked: true });
    expect(folded[1]?.type === "stack" && folded[1].hidden).toEqual([
      { kind: "chapter", id: "glyph", start: 0.5, title: "Glyph" },
      { kind: "comment", id: "in1", start: 10, author: "A" },
    ]);
  });

  it("unfolds nothing it should not: zoomed in, a marker inside a range still stands when the range starts off screen", () => {
    const nested: LaneMarker[] = [
      { kind: "clip", id: "long", start: 0, end: 50, title: "Long" },
      { kind: "comment", id: "in1", start: 10, author: "A" },
      { kind: "comment", id: "in2", start: 20, author: "B" },
      { kind: "chapter", id: "after", start: 52, title: "After" },
    ];
    const items = layoutMarkers(nested, 9.5, 60, 600);
    expect(summary(items)).toEqual([
      ["long", -512, 1112, 0, 0],
      ["in1", 22, 38, 11, 14],
      ["in2", 622, 638, 14, 0],
    ]);
    expect(items.some((item) => item.type === "stack")).toBe(false);
    expect(items[0]).toMatchObject({ startVisible: false, stacked: false });
  });

  it("keeps a range comment's contained pin apart from the range", () => {
    const items = layoutMarkers(
      [
        { kind: "comment", id: "range", start: 10, end: 40, author: "R" },
        { kind: "comment", id: "pin", start: 25, author: "P" },
      ],
      0,
      6,
      360,
    );
    expect(summary(items)).toEqual([
      ["range", 60, 240, 14, 14],
      ["pin", 142, 158, 14, 14],
    ]);
  });

  it("folds a marker that lands on a narrow bracket's end glyph into a chip after the bracket (#3074)", () => {
    const items = layoutMarkers(
      [
        { kind: "clip", id: "c", start: 10, end: 20, title: "C" },
        { kind: "chapter", id: "end", start: 19.5, title: "End" },
      ],
      0,
      6,
      360,
    );
    expect(summary(items)).toEqual([
      ["c", 60, 120, 14, 1],
      ["stack", 122, 162, 1, 14],
    ]);
    expect(items[0]).toMatchObject({ stacked: false });
  });

  it("keeps a +1 chip off a narrow phone clip's end bracket and protects a 1.25-glyph tiny bracket from adjacent pins (#3074)", () => {
    const phoneNarrow = layoutMarkers(
      [
        { kind: "clip", id: "c", start: 6, end: 15, title: "Phone" },
        { kind: "comment", id: "in", start: 14.5, author: "A" },
      ],
      0,
      6,
      360,
    );
    expect(summary(phoneNarrow)).toEqual([
      ["c", 36, 90, 14, 1],
      ["stack", 92, 132, 1, 14],
    ]);

    const tinyCluster = layoutMarkers(
      [
        { kind: "clip", id: "clip", start: 24.0, end: 24.3, title: "Tiny" },
        { kind: "comment", id: "c1", start: 25.7, author: "A" },
        { kind: "comment", id: "c2", start: 26.0, author: "B" },
        { kind: "comment", id: "c3", start: 26.3, author: "C" },
        { kind: "comment", id: "c4", start: 27.0, author: "D" },
      ],
      0,
      10,
      400,
    );
    expect(summary(tinyCluster)).toEqual([
      ["clip", 240, 260, 14, 1],
      ["stack", 262, 302, 1, 14],
    ]);
    const stack = tinyCluster[1];
    expect(stack?.type === "stack" && stack.hidden.map((m) => m.id)).toEqual([
      "c1",
      "c2",
      "c3",
      "c4",
    ]);
  });

  it("draws markers at their time on a lane wider than 1024 px", () => {
    const wide: LaneMarker[] = [
      { kind: "clip", id: "d", start: 120, end: 270, title: "D" },
      { kind: "chapter", id: "a", start: 180, title: "A" },
      { kind: "comment", id: "c", start: 210, author: "C" },
      { kind: "chapter", id: "b", start: 240, title: "B" },
    ];
    expect(summary(layoutMarkers(wide, 0, 6, 1500))).toEqual([
      ["d", 720, 1620, 14, 0],
      ["a", 1080, 1224, 14, 14],
      ["c", 1252, 1268, 14, 14],
      ["b", 1440, 1500, 14, 0],
    ]);
  });

  it("holds a drawing to 512 px past the lane, not to 1024 px, and culls on the true footprint", () => {
    const items = layoutMarkers(
      [
        { kind: "clip", id: "span", start: 100, end: 400, title: "Span" },
        { kind: "comment", id: "edge", start: 255, author: "E" },
        { kind: "comment", id: "gone", start: 270, author: "G" },
        { kind: "chapter", id: "far", start: 3000, title: "Far" },
      ],
      0,
      6,
      1500,
    );
    expect(summary(items)).toEqual([
      ["span", 600, 2012, 14, 0],
      ["edge", 1522, 1538, 14, 0],
    ]);
  });

  it("keeps a marker on its own while it is pinned, wherever it is dragged", () => {
    const markers: LaneMarker[] = [
      { kind: "chapter", id: "x", start: 10, title: "X" },
      { kind: "chapter", id: "y", start: 10.5, title: "Y" },
    ];
    expect(summary(layoutMarkers(markers, 0, 6, 360))).toEqual([
      ["x", 60, 78, 14, 0],
      ["stack", 78, 118, 0, 14],
    ]);
    expect(summary(layoutMarkers(markers, 0, 6, 360, "y"))).toEqual([
      ["x", 60, 76, 14, 14],
      ["y", 63, 360, 14, 0],
    ]);
  });

  it("drops markers far outside the window but keeps the pinned one", () => {
    const markers: LaneMarker[] = [
      { kind: "chapter", id: "gone", start: 500, title: "Gone" },
      { kind: "chapter", id: "near", start: 61, title: "Near" },
      { kind: "chapter", id: "held", start: 700, title: "Held" },
    ];
    expect(
      layoutMarkers(markers, 0, 6, 360, "held").map(
        (i) => i.type === "marker" && i.marker.id,
      ),
    ).toEqual(["near", "held"]);
  });

  it("marks an edge that is off screen so its handle is not drawn", () => {
    const [clip] = layoutMarkers(
      [{ kind: "clip", id: "c", start: 50, end: 400, title: "C" }],
      0,
      6,
      360,
    );
    expect(clip).toMatchObject({
      type: "marker",
      startVisible: true,
      endVisible: false,
    });
  });
});

const effective = (item: ReturnType<typeof layoutMarkers>[number]) => ({
  from: item.left - item.reachStart,
  to: item.right + item.reachEnd,
});

describe("layoutMarkers target reach", () => {
  const kinds: readonly ((id: string, at: number) => LaneMarker)[] = [
    (id, at) => ({ kind: "chapter", id, start: at, title: "Chapter" }),
    (id, at) => ({ kind: "clip", id, start: at, end: at + 1, title: "Clip" }),
    (id, at) => ({ kind: "comment", id, start: at, author: "Pin" }),
    (id, at) => ({
      kind: "comment",
      id,
      start: at,
      end: at + 1,
      author: "Span",
    }),
  ];

  it.each([16, 24, 32])(
    "never lets two mixed neighbours share a hit pixel at a %i px root",
    (root) => {
      for (const first of kinds) {
        for (const second of kinds) {
          for (const gap of [0, 8, 14, 20, 28, 40, 60, 90]) {
            const items = layoutMarkers(
              [first("a", 40), second("b", 40 + gap)],
              0,
              1,
              400,
              undefined,
              undefined,
              root,
            ).filter((item) => item.type === "marker");
            if (items.length < 2) continue;
            const mapped = items.map(effective);
            const a = at(mapped, 0);
            const b = at(mapped, 1);
            expect(a.to).toBeLessThanOrEqual(b.from + 1e-9);
          }
        }
      }
    },
  );

  it.each([16, 32])(
    "gives a point pin a full touch width whenever its neighbours are far enough at a %i px root",
    (root) => {
      const unit = root / 16;
      const items = layoutMarkers(
        [
          { kind: "chapter", id: "left", start: 20, title: "L" },
          { kind: "comment", id: "pin", start: 200, author: "Pin" },
          { kind: "clip", id: "right", start: 380, end: 390, title: "R" },
        ],
        0,
        1,
        420,
        undefined,
        undefined,
        root,
      );
      const pin = items.find(
        (item) => item.type === "marker" && item.marker.id === "pin",
      )!;
      expect(pin.right - pin.left).toBe(16 * unit);
      expect(effective(pin).to - effective(pin).from).toBe(44 * unit);
    },
  );

  it("shares only the gap between a pin and its mixed neighbours, never more than half of it each", () => {
    for (const root of [16, 32]) {
      for (const gap of [10, 20, 30, 40]) {
        const unit = root / 16;
        const items = layoutMarkers(
          [
            { kind: "clip", id: "clip", start: 100, end: 110, title: "C" },
            {
              kind: "comment",
              id: "pin",
              start: 110 + gap * unit + 8 * unit,
              author: "P",
            },
          ],
          0,
          1,
          400,
          undefined,
          undefined,
          root,
        );
        const clip = first(items);
        const pin = at(items, 1);
        expect(pin.reachStart).toBeLessThanOrEqual(
          (pin.left - clip.right) / 2 + 1e-9,
        );
      }
    }
  });
});

function referenceLayoutMarkers(
  markers: readonly LaneMarker[],
  start: number,
  pxPerSecond: number,
  width: number,
  pinnedId?: string,
  stackButtons?: ReadonlyMap<string, StackButtonMetrics>,
  rootFontPx = 16,
): (PlacedMarker | PlacedStack)[] {
  const unit = rootFontPx / 16;
  const glyph = 16 * unit;
  const bracketPx = 6 * unit;
  const clipMin = 20 * unit;
  const chipGap = 2 * unit;
  const chipWidth = 40 * unit;
  const reachMax = 14 * unit;
  const held = (x: number) => clamp(x, -512, width + 512);
  type Foot = {
    marker: LaneMarker;
    l: number;
    r: number;
    x0: number;
    x1: number;
  };
  const all: Foot[] = markers.map((marker) => {
    const x0 = xAtTime(marker.start, start, pxPerSecond);
    const x1 = xAtTime(markerEnd(marker), start, pxPerSecond);
    if (marker.kind === "chapter")
      return { marker, l: x0, r: x0 + glyph, x0, x1 };
    if (marker.kind === "comment") {
      return isRange(marker)
        ? { marker, l: x0, r: Math.max(x1, x0 + glyph), x0, x1 }
        : { marker, l: x0 - glyph / 2, r: x0 + glyph / 2, x0, x1: x0 };
    }
    return { marker, l: x0, r: Math.max(x1, x0 + clipMin), x0, x1 };
  });
  const pinned = all.find((foot) => foot.marker.id === pinnedId);
  const feet = all
    .filter((foot) => foot !== pinned)
    .sort((a, b) => a.l - b.l || a.marker.id.localeCompare(b.marker.id));
  const chipFitsInside = (head: Foot) =>
    head.marker.kind === "clip" &&
    head.l + glyph + chipGap + chipWidth + chipGap <= head.r - bracketPx;
  const chipLeftOf = (head: Foot) =>
    head.marker.kind === "clip" && !chipFitsInside(head)
      ? head.r + chipGap
      : head.l + glyph + chipGap;
  type Group = { head: Foot; rest: Foot[] };
  const groups: Group[] = [];
  const groupCovers = (group: Group, foot: Foot) => {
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
      if (foot.l < group.head.r && foot.l + glyph > group.head.r - bracketPx)
        return true;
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
  type Open =
    | {
        type: "marker";
        marker: LaneMarker;
        l: number;
        r: number;
        titleEnd: number;
        x0: number;
        x1: number;
        stacked: boolean;
      }
    | {
        type: "stack";
        hidden: readonly LaneMarker[];
        l: number;
        r: number;
        glyphEnd: number;
      };
  const place = (head: Foot, titleEnd: number, stacked: boolean): Open => ({
    type: "marker",
    marker: head.marker,
    l: head.l,
    r: head.marker.kind === "chapter" ? titleEnd : head.r,
    titleEnd,
    x0: head.x0,
    x1: head.x1,
    stacked,
  });
  const items: Open[] = [];
  const chapterLimit = (head: Foot, next: Foot | undefined, end: number) =>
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
      (item.r >= -64 && item.l <= width + 64),
  );
  const placed = near.map((item, index): PlacedMarker | PlacedStack => {
    let gapBefore = item.type === "stack" ? item.l - item.glyphEnd : item.l;
    let gapAfter = width - item.r;
    near.forEach((other, atIdx) => {
      if (atIdx === index) return;
      if (other.r <= item.l) gapBefore = Math.min(gapBefore, item.l - other.r);
      else if (other.l >= item.r)
        gapAfter = Math.min(gapAfter, other.l - item.r);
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
      )
        continue;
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
    )
      return item;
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

function mulberry32(seed: number) {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

describe("layoutMarkers parity & scale", () => {
  it("matches reference output on edge cases (empty, single, identical timestamps, zoom extremes)", () => {
    const empty: LaneMarker[] = [];
    expect(layoutMarkers(empty, 0, 6, 360)).toEqual([]);

    const single: LaneMarker[] = [
      { kind: "comment", id: "solo", start: 12, author: "A" },
    ];
    expect(layoutMarkers(single, 0, 6, 360)).toEqual(
      referenceLayoutMarkers(single, 0, 6, 360),
    );

    const identical: LaneMarker[] = [
      { kind: "comment", id: "c3", start: 10, author: "C" },
      { kind: "chapter", id: "c1", start: 10, title: "A" },
      { kind: "clip", id: "c2", start: 10, end: 10.2, title: "B" },
      { kind: "comment", id: "c4", start: 10, end: 12, author: "D" },
    ];
    for (const zoom of [0.05, 0.5, 6, 60, 400]) {
      for (const pinnedId of [undefined, "c2", "c3"]) {
        expect(layoutMarkers(identical, 0, zoom, 800, pinnedId)).toEqual(
          referenceLayoutMarkers(identical, 0, zoom, 800, pinnedId),
        );
      }
    }
  });

  it("matches reference output bit-for-bit across 120 randomized mixed marker scenes", () => {
    const rng = mulberry32(4461_008);
    const zooms = [0.2, 1, 6, 25, 120];
    const fonts = [12, 16, 24, 32];

    for (let trial = 0; trial < 120; trial += 1) {
      const count = trial % 15 === 0 ? 0 : 1 + Math.floor(rng() * 45);
      const markers: LaneMarker[] = [];
      for (let i = 0; i < count; i += 1) {
        const start =
          trial % 5 === 0
            ? Math.floor(rng() * 10) * 5
            : Math.round(rng() * 2000) / 10;
        const kindRoll = rng();
        if (kindRoll < 0.35) {
          markers.push({
            kind: "chapter",
            id: `m-${i}`,
            start,
            title: `Chapter ${i}`,
          });
        } else if (kindRoll < 0.7) {
          const isSpan = rng() < 0.3;
          markers.push({
            kind: "comment",
            id: `m-${i}`,
            start,
            ...(isSpan ? { end: start + 0.5 + rng() * 30 } : {}),
            author: `Author ${i}`,
          });
        } else {
          markers.push({
            kind: "clip",
            id: `m-${i}`,
            start,
            end: start + 0.1 + rng() * 40,
            title: `Clip ${i}`,
          });
        }
      }
      const viewStart = rng() < 0.5 ? 0 : rng() * 80;
      const zoom = zooms[trial % zooms.length]!;
      const width = 320 + Math.floor(rng() * 1200);
      const font = fonts[trial % fonts.length]!;
      const pinnedId =
        markers.length > 0 && rng() < 0.35
          ? markers[Math.floor(rng() * markers.length)]!.id
          : undefined;
      const baseline = referenceLayoutMarkers(
        markers,
        viewStart,
        zoom,
        width,
        pinnedId,
        undefined,
        font,
      );
      const stackButtons = new Map<string, StackButtonMetrics>();
      for (const item of baseline) {
        if (item.type === "stack" && item.hidden[0] && rng() < 0.75) {
          stackButtons.set(item.hidden[0].id, {
            count: item.hidden.length,
            width: 28 + (item.hidden.length % 5) * 4.5,
            borderStart: 1,
            borderEnd: 1,
          });
        }
      }
      const expected = referenceLayoutMarkers(
        markers,
        viewStart,
        zoom,
        width,
        pinnedId,
        stackButtons,
        font,
      );
      const actual = layoutMarkers(
        markers,
        viewStart,
        zoom,
        width,
        pinnedId,
        stackButtons,
        font,
      );
      expect(actual).toEqual(expected);
    }
  });

  it("matches reference output on a 360-marker (300 comments + 60 chapters) 3-hour episode", () => {
    const rng = mulberry32(360_300_60);
    const markers: LaneMarker[] = [];
    for (let i = 0; i < 60; i += 1) {
      markers.push({
        kind: "chapter",
        id: `ch-${i}`,
        start: i * 180 + rng() * 30,
        title: `Chapter ${i + 1}`,
      });
    }
    for (let i = 0; i < 300; i += 1) {
      const start = Math.floor(rng() * 10_800 * 10) / 10;
      markers.push({
        kind: "comment",
        id: `c-${i}`,
        start,
        ...(i % 6 === 0 ? { end: start + 15 } : {}),
        author: `Speaker ${i % 4}`,
      });
    }

    for (const zoom of [0.12, 1.5, 12]) {
      const expected = referenceLayoutMarkers(markers, 0, zoom, 1400);
      const actual = layoutMarkers(markers, 0, zoom, 1400);
      expect(actual).toEqual(expected);
    }
  });
});
