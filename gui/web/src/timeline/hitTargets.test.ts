import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { button, place } from "../test/hitDom";
import { hitTargetProps, resolveHits, surfaceTapTarget } from "./hitTargets";

let root: HTMLDivElement;

function makeLane(top: number, bottom: number, left = 0, width = 2000) {
  const row = document.createElement("div");
  row.className = "lane-row";
  place(row, { left, top, right: left + width, bottom });
  const inner = document.createElement("div");
  inner.className = "lane-inner";
  place(inner, { left, top, right: left + width, bottom });
  row.append(inner);
  root.append(row);
  return { row, inner };
}

function makeClip(
  inner: HTMLElement,
  id: string,
  left: number,
  width: number,
  top: number,
  bottom: number,
  laneLeft = 0,
) {
  const block = document.createElement("div");
  block.className = "clip-block";
  block.style.left = `${left}px`;
  block.style.width = `${width}px`;

  const body = button(
    hitTargetProps("clip", id, left / 100, { spanSec: width / 100 }),
    {
      left: laneLeft + left,
      top,
      right: laneLeft + left + width,
      bottom,
    },
  );
  const trimIn = button(hitTargetProps("trim-in", id, left / 100), {
    left: laneLeft + left,
    top,
    right: laneLeft + left + 8,
    bottom,
  });
  const trimOut = button(hitTargetProps("trim-out", id, (left + width) / 100), {
    left: laneLeft + left + width - 8,
    top,
    right: laneLeft + left + width,
    bottom,
  });
  const fadeIn = button(hitTargetProps("fade-in", id, left / 100), {
    left: laneLeft + left,
    top,
    right: laneLeft + left + 12,
    bottom: top + 12,
  });
  const fadeOut = button(hitTargetProps("fade-out", id, (left + width) / 100), {
    left: laneLeft + left + width - 12,
    top,
    right: laneLeft + left + width,
    bottom: top + 12,
  });

  block.append(body, trimIn, trimOut, fadeIn, fadeOut);
  inner.append(block);
  return { block, body, trimIn, trimOut, fadeIn, fadeOut };
}

beforeEach(() => {
  root = document.createElement("div");
  document.body.append(root);
});

afterEach(() => {
  vi.restoreAllMocks();
  root.remove();
});

describe("resolveHits spatial pre-filter", () => {
  it("skips off-lane .lane-row subtrees without measuring their descendants", () => {
    const near = makeLane(100, 180);
    const far = makeLane(400, 480);
    const nearClip = makeClip(near.inner, "c-near", 100, 80, 108, 172);
    const farClip = makeClip(far.inner, "c-far", 100, 80, 408, 472);

    const farBodyRect = vi.spyOn(farClip.body, "getBoundingClientRect");
    const farTrimRect = vi.spyOn(farClip.trimIn, "getBoundingClientRect");

    const hits = resolveHits(
      root,
      { x: 102, y: 140 },
      "mouse",
      nearClip.trimIn,
    );
    expect(hits.map((h) => `${h.candidate.kind}:${h.candidate.id}`)).toEqual([
      "trim-in:c-near",
    ]);
    expect(farBodyRect).not.toHaveBeenCalled();
    expect(farTrimRect).not.toHaveBeenCalled();
  });

  it("skips off-x .clip-block subtrees without measuring child handles", () => {
    const lane = makeLane(100, 180);
    const nearClip = makeClip(lane.inner, "c-near", 100, 80, 108, 172);
    const farClip = makeClip(lane.inner, "c-far", 900, 80, 108, 172);

    const farBodyRect = vi.spyOn(farClip.body, "getBoundingClientRect");
    const farTrimInRect = vi.spyOn(farClip.trimIn, "getBoundingClientRect");
    const farTrimOutRect = vi.spyOn(farClip.trimOut, "getBoundingClientRect");
    const farFadeInRect = vi.spyOn(farClip.fadeIn, "getBoundingClientRect");
    const farFadeOutRect = vi.spyOn(farClip.fadeOut, "getBoundingClientRect");

    const hits = resolveHits(
      root,
      { x: 102, y: 140 },
      "mouse",
      nearClip.trimIn,
    );
    expect(hits.map((h) => `${h.candidate.kind}:${h.candidate.id}`)).toEqual([
      "trim-in:c-near",
    ]);
    expect(farBodyRect).not.toHaveBeenCalled();
    expect(farTrimInRect).not.toHaveBeenCalled();
    expect(farTrimOutRect).not.toHaveBeenCalled();
    expect(farFadeInRect).not.toHaveBeenCalled();
    expect(farFadeOutRect).not.toHaveBeenCalled();
  });

  it("keeps overhanging handles within 40px outside a clip edge and keeps hit elements", () => {
    const lane = makeLane(100, 180);
    const clip = makeClip(lane.inner, "c1", 200, 100, 108, 172);
    const overhang = button(hitTargetProps("trim-in", "c1-over", 2), {
      left: 160,
      top: 108,
      right: 170,
      bottom: 172,
    });
    clip.block.append(overhang);

    // Pointer at 162 is 38px left of clip.left (200), inside 48px pad.
    const nearHits = resolveHits(root, { x: 162, y: 140 }, "mouse", overhang);
    expect(nearHits.some((h) => h.element === overhang)).toBe(true);

    // Even far away, an explicit `hit` element inside a pruned lane/clip is never skipped.
    const farClip = makeClip(lane.inner, "c-far", 2000, 80, 108, 172);
    const hitHits = resolveHits(
      root,
      { x: 10, y: 140 },
      "mouse",
      farClip.trimIn,
    );
    expect(hitHits.map((h) => h.element)).toEqual([farClip.trimIn]);
  });

  it("preserves non-clip targets inside .lane-inner, markers outside .lane-row, RTL, and zero-rect containers", () => {
    const chapter = button(hitTargetProps("chapter", "ch1", 1), {
      left: 100,
      top: 10,
      right: 120,
      bottom: 30,
    });
    root.append(chapter);

    const lane = makeLane(100, 180);
    const seam = button(hitTargetProps("roll", "s1", 1), {
      left: 100,
      top: 100,
      right: 116,
      bottom: 180,
    });
    lane.inner.append(seam);

    // Non-clip target inside .lane-inner is never pruned by clip-block logic.
    expect(
      resolveHits(root, { x: 108, y: 140 }, "mouse", seam)[0]?.element,
    ).toBe(seam);
    // Target outside .lane-row is never pruned by lane-row Y filter.
    expect(
      resolveHits(root, { x: 110, y: 20 }, "mouse", chapter)[0]?.element,
    ).toBe(chapter);

    // RTL .lane-inner disables LTR left+width pruning.
    lane.inner.style.direction = "rtl";
    const rtlClip = makeClip(lane.inner, "c-rtl", 900, 80, 108, 172);
    place(rtlClip.trimIn, { left: 105, top: 108, right: 115, bottom: 172 });
    const rtlRect = vi.spyOn(rtlClip.trimIn, "getBoundingClientRect");
    const rtlHits = resolveHits(root, { x: 110, y: 140 }, "mouse", null);
    expect(rtlRect).toHaveBeenCalled();
    expect(rtlHits.some((h) => h.element === rtlClip.trimIn)).toBe(true);

    // Zero-rect jsdom wrappers keep 100% parity without pruning.
    const zeroRow = document.createElement("div");
    zeroRow.className = "lane-row";
    const zeroInner = document.createElement("div");
    zeroInner.className = "lane-inner";
    zeroRow.append(zeroInner);
    root.append(zeroRow);
    const zeroClip = makeClip(zeroInner, "c-zero", 900, 80, 108, 172);
    place(zeroClip.trimIn, { left: 105, top: 108, right: 115, bottom: 172 });
    const zeroRect = vi.spyOn(zeroClip.trimIn, "getBoundingClientRect");
    const zeroHits = resolveHits(root, { x: 110, y: 140 }, "mouse", null);
    expect(zeroRect).toHaveBeenCalled();
    expect(zeroHits.some((h) => h.element === zeroClip.trimIn)).toBe(true);
  });
});

describe("surfaceTapTarget selector filter", () => {
  it("ignores non-surface-tap targets without measuring them and resolves roll targets", () => {
    const lane = makeLane(100, 180);
    const clip = makeClip(lane.inner, "c1", 100, 80, 108, 172);
    const seam = button(hitTargetProps("roll", "r1", 2), {
      left: 200,
      top: 100,
      right: 212,
      bottom: 120,
    });
    lane.inner.append(seam);

    const clipBodyRect = vi.spyOn(clip.body, "getBoundingClientRect");
    const trimInRect = vi.spyOn(clip.trimIn, "getBoundingClientRect");
    const fadeInRect = vi.spyOn(clip.fadeIn, "getBoundingClientRect");

    const hit = surfaceTapTarget(root, { x: 224, y: 110 });
    expect(hit).toBe(seam);
    expect(clipBodyRect).not.toHaveBeenCalled();
    expect(trimInRect).not.toHaveBeenCalled();
    expect(fadeInRect).not.toHaveBeenCalled();
  });
});
