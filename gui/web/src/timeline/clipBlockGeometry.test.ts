import { describe, expect, it } from "vitest";
import { clipRow } from "../test/fixtures";
import { type ClipTrimPreview, clipBlockGeometry } from "./clipBlockGeometry";

const ZOOM = 40;
const geometry = clipBlockGeometry;

describe("clipBlockGeometry", () => {
  it("equals the committed clip with no previews", () => {
    const clip = clipRow({
      source_start: 5,
      source_end: 12,
      timeline_start: 4,
    });
    const g = geometry({
      clip,
      zoomPxPerSec: ZOOM,
      rollPreview: null,
      trimPreview: null,
      fadePreview: null,
      previewTimelineStart: null,
    });
    expect(g.left).toBe(4 * ZOOM);
    expect(g.width).toBe(Math.max(4, 7 * ZOOM));
    expect(g.ghostExtraPx).toBe(0);
    expect(g.fadeDragEdge).toBeNull();
    expect(g.trimDragging).toBe(false);
  });

  it("gives a trim-out ghost past source_end", () => {
    const clip = clipRow({ source_start: 5, source_end: 12 });
    const g = geometry({
      clip,
      zoomPxPerSec: ZOOM,
      rollPreview: null,
      trimPreview: {
        edge: "out",
        mode: "ripple",
        sourceStart: 5,
        sourceEnd: 13.5,
      },
      fadePreview: null,
      previewTimelineStart: null,
    });
    expect(g.ghostExtraPx).toBeCloseTo((13.5 - 12) * ZOOM);
    expect(g.ghostSourceStart).toBe(12);
    expect(g.trimDragging).toBe(true);
  });

  it("moves a grabbed start with the finger, outlining where the ripple lands it (#1135)", () => {
    const clip = clipRow({
      source_start: 5,
      source_end: 12,
      timeline_start: 4,
      timeline_end: 11,
    });
    const at = (sourceStart: number) =>
      geometry({
        clip,
        zoomPxPerSec: ZOOM,
        rollPreview: null,
        trimPreview: { edge: "in", mode: "ripple", sourceStart, sourceEnd: 12 },
        fadePreview: null,
        previewTimelineStart: null,
      });
    // Shortened by 2 s: the start sits 2 s later, the end stays, the clip
    // lands back at 4 s, and later clips move 2 s earlier.
    const shorter = at(7);
    expect({
      left: shorter.left,
      width: shorter.width,
      landing: shorter.landing,
      rippleSec: shorter.rippleSec,
      ghostExtraPx: shorter.ghostExtraPx,
    }).toEqual({
      left: 6 * ZOOM,
      width: 5 * ZOOM,
      landing: { left: -2 * ZOOM, width: 5 * ZOOM },
      rippleSec: -2,
      ghostExtraPx: 0,
    });
    // Lengthened by 2 s: real audio shows before the start, no ghost.
    const longer = at(3);
    expect({
      left: longer.left,
      landing: longer.landing,
      rippleSec: longer.rippleSec,
      ghostExtraPx: longer.ghostExtraPx,
    }).toEqual({
      left: 2 * ZOOM,
      landing: { left: 2 * ZOOM, width: 9 * ZOOM },
      rippleSec: 2,
      ghostExtraPx: 0,
    });
  });

  it("ripples later clips by a trimmed end's change, with no landing", () => {
    const clip = clipRow({
      source_start: 5,
      source_end: 12,
      timeline_start: 4,
    });
    const g = geometry({
      clip,
      zoomPxPerSec: ZOOM,
      rollPreview: null,
      trimPreview: {
        edge: "out",
        mode: "ripple",
        sourceStart: 5,
        sourceEnd: 10.5,
      },
      fadePreview: null,
      previewTimelineStart: null,
    });
    expect({
      landing: g.landing,
      rippleSec: g.rippleSec,
      left: g.left,
    }).toEqual({ landing: null, rippleSec: -1.5, left: 4 * ZOOM });
  });

  it("shows the gap a gap trim leaves and ripples nothing", () => {
    const clip = clipRow({
      source_start: 5,
      source_end: 12,
      timeline_start: 4,
      timeline_end: 11,
    });
    const gap = (
      edge: "in" | "out",
      sourceStart: number,
      sourceEnd: number,
    ) => {
      const g = geometry({
        clip,
        zoomPxPerSec: ZOOM,
        rollPreview: null,
        trimPreview: { edge, mode: "gap", sourceStart, sourceEnd },
        fadePreview: null,
        previewTimelineStart: null,
      });
      return {
        left: g.left,
        landing: g.landing,
        gap: g.gap,
        rippleSec: g.rippleSec,
      };
    };
    // The start moves 2 s later with the finger and stays there.
    expect(gap("in", 7, 12)).toEqual({
      left: 6 * ZOOM,
      landing: null,
      gap: { left: -2 * ZOOM, width: 2 * ZOOM },
      rippleSec: 0,
    });
    // The end moves 1.5 s earlier; the time after it stays empty.
    expect(gap("out", 5, 10.5)).toEqual({
      left: 4 * ZOOM,
      landing: null,
      gap: { left: 5.5 * ZOOM, width: 1.5 * ZOOM },
      rippleSec: 0,
    });
    // A lengthened end leaves no gap.
    expect(gap("out", 5, 13).gap).toBeNull();
  });

  it("shifts sourceStart and timelineStart under a roll and ignores previewTimelineStart", () => {
    const clip = clipRow({
      id: "right",
      source_start: 10,
      source_end: 15,
      timeline_start: 5,
    });
    const g = geometry({
      clip,
      zoomPxPerSec: ZOOM,
      rollPreview: {
        leftClipId: "left",
        rightClipId: "right",
        deltaSec: 1.5,
      },
      trimPreview: null,
      fadePreview: null,
      previewTimelineStart: 99,
    });
    expect(g.sourceStart).toBe(11.5);
    expect(g.left).toBe((5 + 1.5) * ZOOM);
    expect(g.rollActive).toBe(true);
  });

  it("follows a live fade drag in timeline px, down to 0", () => {
    const clip = clipRow({ fade_in_ms: 200, fade_out_ms: 500 });
    const committed = geometry({
      clip,
      zoomPxPerSec: ZOOM,
      rollPreview: null,
      trimPreview: null,
      fadePreview: null,
      previewTimelineStart: null,
    });
    expect(committed.fadeInPx).toBeCloseTo(0.2 * ZOOM, 9);
    expect(committed.fadeOutPx).toBeCloseTo(0.5 * ZOOM, 9);

    const dragged = geometry({
      clip,
      zoomPxPerSec: ZOOM,
      rollPreview: null,
      trimPreview: null,
      fadePreview: { edge: "in", inMs: 0, outMs: 500 },
      previewTimelineStart: null,
    });
    expect(dragged.fadeInPx).toBe(0);
    expect(dragged.fadeDragEdge).toBe("in");
  });

  it("draws a fade that a trim left longer than its clip as it plays", () => {
    const g = geometry({
      clip: clipRow({
        source_start: 0,
        source_end: 2,
        fade_in_ms: 500,
        fade_out_ms: 3000,
      }),
      zoomPxPerSec: ZOOM,
      rollPreview: null,
      trimPreview: null,
      fadePreview: null,
      previewTimelineStart: null,
    });
    expect(g.fadeInPx).toBeCloseTo(0.5 * ZOOM, 9);
    expect(g.fadeOutPx).toBeCloseTo(1.5 * ZOOM, 9);
  });
});

describe("clipBlockGeometry for a timed clip", () => {
  const timed = clipRow({
    source_start: 10,
    source_end: 40,
    timeline_start: 100,
    timeline_end: 132,
    timing: {
      steps: [{ at: 20, delta_sec: 2 }],
      method: "bleed_lag",
      micro_fade_ms: 10,
    },
  });
  const at = (previews: Partial<Parameters<typeof clipBlockGeometry>[0]>) =>
    geometry({
      clip: timed,
      zoomPxPerSec: ZOOM,
      rollPreview: null,
      trimPreview: null,
      fadePreview: null,
      previewTimelineStart: null,
      ...previews,
    });

  it("spans the timeline length, hole included", () => {
    const g = at({});
    expect(g.width).toBe(32 * ZOOM);
    expect(g.committedWidth).toBe(32 * ZOOM);
    expect(g.spanSec).toBe(32);
    expect(g.pieces).toEqual([
      { srcA: 10, srcB: 20, tlA: 0, scale: 1 },
      { srcA: 20, srcB: 40, tlA: 12, scale: 1 },
    ]);
  });

  it("drops a step a trim preview leaves outside the range", () => {
    const g = at({
      trimPreview: {
        edge: "in",
        mode: "gap",
        sourceStart: 25,
        sourceEnd: 40,
      },
    });
    expect(g.spanSec).toBe(15);
    expect(g.pieces).toEqual([{ srcA: 25, srcB: 40, tlA: 0, scale: 1 }]);
  });

  it("keeps an untimed clip as one piece from its left edge", () => {
    const g = geometry({
      clip: clipRow({ source_start: 5, source_end: 12, timeline_start: 4 }),
      zoomPxPerSec: ZOOM,
      rollPreview: null,
      trimPreview: null,
      fadePreview: null,
      previewTimelineStart: null,
    });
    expect(g.pieces).toEqual([{ srcA: 5, srcB: 12, tlA: 0, scale: 1 }]);
    expect(g.spanSec).toBe(7);
  });
});

describe("clipBlockGeometry for a drifting clip (#5589)", () => {
  // 1000 ppm: each source second spans 1.001 timeline seconds.
  const drifting = clipRow({
    source_start: 10,
    source_end: 40,
    timeline_start: 100,
    timeline_end: 127.027,
    timing: {
      steps: [{ at: 30, delta_sec: -3 }],
      method: "bleed_lag",
      micro_fade_ms: 10,
      drift_ppm: 1000,
    },
  });
  const at = (trimPreview: ClipTrimPreview | null) =>
    geometry({
      clip: drifting,
      zoomPxPerSec: ZOOM,
      rollPreview: null,
      trimPreview,
      fadePreview: null,
      previewTimelineStart: null,
    });

  it("spans the scaled timeline length, skip included", () => {
    const g = at(null);
    expect(g.spanSec).toBeCloseTo(27.027, 9);
    expect(g.width).toBeCloseTo(27.027 * ZOOM, 6);
    expect(g.committedWidth).toBeCloseTo(27.027 * ZOOM, 6);
    expect(g.pieces.map((p) => [p.srcA, p.srcB, p.scale])).toEqual([
      [10, 30, 1.001],
      [33, 40, 1.001],
    ]);
    expect(g.pieces[1]?.tlA).toBeCloseTo(20.02, 9);
  });

  it("moves a gap-trimmed start by the source cut at the clip's rate", () => {
    const g = at({ edge: "in", mode: "gap", sourceStart: 20, sourceEnd: 40 });
    expect(g.left).toBeCloseTo((100 + 10 * 1.001) * ZOOM, 6);
    expect(g.gap?.width).toBeCloseTo(10 * 1.001 * ZOOM, 6);
  });
});

describe("clipBlockGeometry for a row with timing_steps but no timing", () => {
  const rowWith = (timelineEnd: number) =>
    clipRow({
      source_start: 10,
      source_end: 40,
      timeline_start: 100,
      timeline_end: timelineEnd,
      timing_steps: 1,
    });
  const at = (clip: ReturnType<typeof clipRow>) =>
    geometry({
      clip,
      zoomPxPerSec: ZOOM,
      rollPreview: null,
      trimPreview: null,
      fadePreview: null,
      previewTimelineStart: null,
    });

  it.each([
    ["a hole", 132],
    ["a skip", 127],
  ])("sizes the block by the timeline length across %s", (_name, end) => {
    const g = at(rowWith(end));
    expect(g.left + g.width).toBe(end * ZOOM);
    expect(g.committedWidth).toBe((end - 100) * ZOOM);
    expect(g.pieces).toEqual([{ srcA: 10, srcB: 40, tlA: 0, scale: 1 }]);
  });

  it("does not overlap or leave a gap before the next clip", () => {
    const first = at(rowWith(132));
    const next = at(
      clipRow({
        source_start: 40,
        source_end: 50,
        timeline_start: 132,
        timeline_end: 142,
      }),
    );
    expect(first.left + first.width).toBe(next.left);
  });
});

describe("clipBlockGeometry trim preview of a skip", () => {
  const timed = clipRow({
    source_start: 10,
    source_end: 40,
    timeline_start: 100,
    timeline_end: 127,
    timing: {
      steps: [{ at: 35, delta_sec: -3 }],
      method: "bleed_lag",
      micro_fade_ms: 10,
    },
  });
  const trimTo = (sourceEnd: number) =>
    geometry({
      clip: timed,
      zoomPxPerSec: ZOOM,
      rollPreview: null,
      trimPreview: { edge: "out", mode: "gap", sourceStart: 10, sourceEnd },
      fadePreview: null,
      previewTimelineStart: null,
    });

  it("keeps the skip while it fits the range", () => {
    expect(trimTo(38).spanSec).toBe(25);
  });

  it("drops the skip once the range ends inside it", () => {
    expect(trimTo(37).spanSec).toBe(27);
  });
});
