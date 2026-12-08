import { describe, expect, it } from "vitest";
import { clipRow, descriptor, manifestOf } from "../test/proxyFixtures";
import {
  buildProxyLayout,
  type ProxyLayoutInput,
  SegmentIdInterner,
} from "./proxyLayout";
import { isValidSegment } from "./transport/transportProtocol";

const SR = 1000;
const HOST = { id: "host", gain_db: 0, muted: false };
const GUEST = { id: "guest", gain_db: 0, muted: false };
const manifest = manifestOf({
  host: descriptor("qqqq", 4, 200, 4),
  guest: descriptor("rrrr", 4, 200, 4),
});

const inputOf = (
  clipsByTrack: ProxyLayoutInput["clipsByTrack"],
  tracks = [HOST],
): ProxyLayoutInput => ({
  manifest,
  clipsByTrack,
  tracks,
  durationSec: Number.POSITIVE_INFINITY,
  playUntilSec: null,
});

const idsOf = (layout: ReturnType<typeof buildProxyLayout>, track = "host") =>
  (layout.layout.tracks.find((t) => t.id === track)?.segments ?? []).map(
    (s) => s.id,
  );

const segmentsOf = (layout: ReturnType<typeof buildProxyLayout>) =>
  layout.layout.tracks[0]?.segments ?? [];

describe("segment ids track the exact PCM window", () => {
  it("gives a slip edit with the same timeline span a new id", () => {
    const ids = new SegmentIdInterner();
    const before = buildProxyLayout(
      inputOf({
        host: [
          clipRow({
            id: "a",
            source_start: 1,
            source_end: 3,
            timeline_start: 0,
            timeline_end: 2,
          }),
        ],
      }),
      SR,
      ids,
    );
    const after = buildProxyLayout(
      inputOf({
        host: [
          clipRow({
            id: "a",
            source_start: 1.5,
            source_end: 3.5,
            timeline_start: 0,
            timeline_end: 2,
          }),
        ],
      }),
      SR,
      ids,
    );
    expect(idsOf(before)).toHaveLength(1);
    expect(idsOf(after)).toHaveLength(1);
    expect(idsOf(after)[0]).not.toBe(idsOf(before)[0]);
  });

  const base = clipRow({
    id: "b",
    source_start: 8.5,
    source_end: 11.5,
    timeline_start: 8.5,
    timeline_end: 11.5,
  });
  const edits = [
    { name: "a move", clip: { ...base, timeline_start: 9, timeline_end: 12 } },
    {
      name: "a right trim",
      clip: { ...base, source_end: 11, timeline_end: 11 },
    },
    {
      name: "a left trim",
      clip: { ...base, source_start: 9, timeline_start: 9 },
    },
    {
      name: "a slip",
      clip: { ...base, source_start: 9, source_end: 12 },
    },
  ];

  it.each(edits)(
    "$name alone changes the id against a fresh baseline",
    ({ clip }) => {
      const ids = new SegmentIdInterner();
      const before = buildProxyLayout(inputOf({ host: [base] }), SR, ids);
      const after = buildProxyLayout(inputOf({ host: [clip] }), SR, ids);
      expect(idsOf(after)).toHaveLength(1);
      expect(idsOf(after)[0]).not.toBe(idsOf(before)[0]);
    },
  );

  it("keeps the id when the same clip is laid out again", () => {
    const ids = new SegmentIdInterner();
    const before = buildProxyLayout(inputOf({ host: [base] }), SR, ids);
    const after = buildProxyLayout(inputOf({ host: [base] }), SR, ids);
    expect(idsOf(after)).toEqual(idsOf(before));
  });

  it("keeps the guest ids when the host twin of a chunk is deleted", () => {
    const ids = new SegmentIdInterner();
    const host = clipRow({ id: "a", source_end: 3, timeline_end: 3 });
    const guest = {
      ...host,
      id: "g",
      track_id: "guest",
      origin_track_id: "host",
    };
    const tracks = [HOST, GUEST];
    const before = buildProxyLayout(
      inputOf({ host: [host], guest: [guest] }, tracks),
      SR,
      ids,
    );
    const after = buildProxyLayout(
      inputOf({ host: [], guest: [guest] }, tracks),
      SR,
      ids,
    );
    expect(idsOf(before, "host")).toHaveLength(1);
    expect(idsOf(before, "guest")).toHaveLength(1);
    expect(idsOf(before, "host")[0]).not.toBe(idsOf(before, "guest")[0]);
    expect(idsOf(after, "guest")).toEqual(idsOf(before, "guest"));
  });
});

describe("seam rounding", () => {
  it("rounds start and end to the nearest frame with fractions above one half", () => {
    const clip = clipRow({
      id: "c",
      source_start: 1.0007,
      source_end: 9.0006,
      timeline_start: 2.0004,
      timeline_end: 10.0003,
    });
    const layout = buildProxyLayout(
      inputOf({ host: [clip] }),
      SR,
      new SegmentIdInterner(),
    );
    const segments = segmentsOf(layout);
    const shift = Math.round((clip.timeline_start - clip.source_start) * SR);
    expect(shift).toBe(1000);
    expect(segments[0]?.startFrame).toBe(
      Math.round(clip.source_start * SR) + shift,
    );
    expect(segments[0]?.startFrame).toBe(2001);
    expect(segments.at(-1)?.endFrame).toBe(
      Math.round(clip.source_end * SR) + shift,
    );
    expect(segments.at(-1)?.endFrame).toBe(10001);
    for (let i = 1; i < segments.length; i++)
      expect(segments[i]?.startFrame).toBe(segments[i - 1]?.endFrame);
  });

  it("rounds an end with a fraction below one half down", () => {
    const clip = clipRow({
      id: "c",
      source_start: 0.0004,
      source_end: 3.0002,
      timeline_start: 0.0004,
      timeline_end: 3.0002,
    });
    const layout = buildProxyLayout(
      inputOf({ host: [clip] }),
      SR,
      new SegmentIdInterner(),
    );
    const segments = segmentsOf(layout);
    expect(segments[0]?.startFrame).toBe(0);
    expect(segments.at(-1)?.endFrame).toBe(3000);
  });

  it("emits no segment for a sub-frame clip inside the bounds", () => {
    const layout = buildProxyLayout(
      inputOf({
        host: [
          clipRow({
            id: "t",
            source_start: 1,
            source_end: 1.0004,
            timeline_start: 2,
            timeline_end: 2.0004,
          }),
          clipRow({
            id: "u",
            source_start: 0,
            source_end: 1,
            timeline_start: 5,
            timeline_end: 6,
          }),
        ],
      }),
      SR,
      new SegmentIdInterner(),
    );
    const segments = segmentsOf(layout);
    expect(segments).toHaveLength(1);
    expect(layout.table.size).toBe(1);
    for (const segment of segments) expect(isValidSegment(segment)).toBe(true);
  });
});
