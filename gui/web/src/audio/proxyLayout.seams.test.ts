import { describe, expect, it } from "vitest";
import { clipRow, descriptor, manifestOf } from "../test/proxyFixtures";
import {
  buildProxyLayout,
  type ProxyLayoutInput,
  SegmentIdInterner,
} from "./proxyLayout";

const SR = 1000;
const HOST = { id: "host", gain_db: 0, muted: false };

function layoutOf(
  clips: ReturnType<typeof clipRow>[],
  over: Partial<ProxyLayoutInput> = {},
  chunkSec = 3.3335,
) {
  const input: ProxyLayoutInput = {
    manifest: manifestOf({ host: descriptor("qqqq", chunkSec, 200, 6) }),
    clipsByTrack: { host: clips },
    tracks: [HOST],
    durationSec: Number.POSITIVE_INFINITY,
    playUntilSec: null,
    ...over,
  };
  return buildProxyLayout(input, SR, new SegmentIdInterner());
}

const segmentsOf = (layout: ReturnType<typeof layoutOf>) =>
  [...(layout.layout.tracks[0]?.segments ?? [])].sort(
    (a, b) => a.startFrame - b.startFrame,
  );

describe("chunk seams inside a clip", () => {
  it("round in source space and then add the rounded shift", () => {
    const clip = clipRow({
      id: "a",
      source_start: 0,
      source_end: 9,
      timeline_start: 0.0006,
      timeline_end: 9.0006,
    });
    const segments = segmentsOf(layoutOf([clip]));
    const shift = Math.round(0.0006 * SR);
    expect(shift).toBe(1);
    expect(segments.length).toBeGreaterThanOrEqual(3);
    expect(segments[1]?.startFrame).toBe(Math.round(3.3335 * SR) + shift);
    expect(segments[2]?.startFrame).toBe(Math.round(2 * 3.3335 * SR) + shift);
    expect(segments[0]?.endFrame).toBe(segments[1]?.startFrame);
    expect(segments[1]?.endFrame).toBe(segments[2]?.startFrame);
  });

  it("rounds a seam that falls exactly on half a frame up", () => {
    const clip = clipRow({
      id: "a",
      source_start: 0,
      source_end: 9,
      timeline_start: 0,
      timeline_end: 9,
    });
    const segments = segmentsOf(layoutOf([clip]));
    expect(segments[0]?.endFrame).toBe(Math.round(3.3335 * SR));
    expect(Math.round(3.3335 * SR)).not.toBe(Math.floor(3.3335 * SR));
    expect(segments[1]?.startFrame).toBe(segments[0]?.endFrame);
  });

  it("rounds a seam placed after a negative shift in source space", () => {
    const clip = clipRow({
      id: "a",
      source_start: 1,
      source_end: 9,
      timeline_start: 0.9994,
      timeline_end: 8.9994,
    });
    const segments = segmentsOf(layoutOf([clip]));
    const shift = Math.round((0.9994 - 1) * SR);
    expect(shift).toBe(-1);
    expect(segments[0]?.endFrame).toBe(Math.round(3.3335 * SR) + shift);
  });
});
