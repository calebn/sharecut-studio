import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import {
  type ContractClip,
  type ContractSource,
  type ContractTrack,
  contractClipRow,
} from "../test/contractProject";
import { clipRow } from "../test/fixtures";
import { SRC_ROOT } from "../test/sourceFiles";
import type { ClipRow } from "../types/project";
import type { EditMode, TrimEdge } from "./clipEdgePreview";
import { hasTrimRange, trimEdgeLimits, trimNeighborBounds } from "./trimLimits";

type Contract = {
  tracks: ContractTrack[];
  sources: ContractSource[];
  cases: {
    name: string;
    track?: string;
    clips: ContractClip[];
    clip_id: string;
    edge: TrimEdge;
    mode: EditMode;
    limits: [number, number];
  }[];
};

const CONTRACT = JSON.parse(
  readFileSync(
    join(SRC_ROOT, "../../../contracts/trim-edge-limits.json"),
    "utf8",
  ),
) as Contract;

describe("trim edge limits match trim_edge_limits (contracts/trim-edge-limits.json)", () => {
  it.each(CONTRACT.cases)("$name", (c) => {
    const track = CONTRACT.tracks.find((t) => t.id === (c.track ?? "host"));
    if (!track) throw new Error(`no track ${c.track}`);
    const lane = c.clips.map((row) =>
      contractClipRow(track, CONTRACT.sources, row),
    );
    const index = lane.findIndex((clip) => clip.id === c.clip_id);
    const { lo, hi } = trimEdgeLimits(lane, index, c.edge, c.mode);
    expect([lo, hi]).toEqual(c.limits.map((v) => expect.closeTo(v, 9)));
  });
});

describe("clips of two different sources", () => {
  const lane = (firstKey: string | null, secondKey: string | null) => [
    clipRow({
      id: "a",
      source_id: "src-a",
      recording_key: firstKey,
      source_start: 0,
      source_end: 4,
      source_duration_sec: 20,
      timeline_start: 0,
      timeline_end: 4,
    }),
    clipRow({
      id: "b",
      source_id: "src-b",
      recording_key: secondKey,
      source_start: 6,
      source_end: 10,
      source_duration_sec: 20,
      timeline_start: 4,
      timeline_end: 8,
    }),
  ];

  it("share a recording only when both name the same one", () => {
    expect(trimEdgeLimits(lane("rec_1", "rec_1"), 0, "out", "ripple")).toEqual({
      lo: 0.05,
      hi: 6,
    });
  });

  it("are not the same recording just because neither knows its recording", () => {
    expect(trimEdgeLimits(lane(null, null), 0, "out", "ripple")).toEqual({
      lo: 0.05,
      hi: 20,
    });
    expect(trimEdgeLimits(lane("rec_1", null), 0, "out", "ripple")).toEqual({
      lo: 0.05,
      hi: 20,
    });
  });
});

describe("clips with timing corrections", () => {
  const timed = (extra: Partial<ClipRow> = {}) =>
    clipRow({
      id: "a",
      source_start: 10,
      source_end: 20,
      source_duration_sec: 600,
      timeline_start: 0,
      timeline_end: 10.2,
      timing: {
        steps: [{ at: 15, delta_sec: 0.2 }],
        method: "cut",
        micro_fade_ms: 0,
      },
      ...extra,
    });

  it("stops the in edge before the first step and the out edge after the last", () => {
    expect(trimEdgeLimits([timed()], 0, "in", "ripple").hi).toBeCloseTo(
      14.999999,
      9,
    );
    expect(trimEdgeLimits([timed()], 0, "out", "ripple").lo).toBeCloseTo(
      15.000001,
      9,
    );
  });

  it("leaves a share guest's row untimed: it has timing_steps but no timing", () => {
    const guest = timed({ timing: undefined, timing_steps: 1 });
    expect(trimEdgeLimits([guest], 0, "in", "ripple")).toEqual({
      lo: 0,
      hi: 19.95,
    });
    expect(trimEdgeLimits([guest], 0, "out", "ripple")).toEqual({
      lo: 10.05,
      hi: 600,
    });
  });

  it("pins every inverted contract pair as no legal range", () => {
    const inverted = CONTRACT.cases.filter((c) => c.limits[0] > c.limits[1]);
    expect(inverted.length).toBeGreaterThan(0);
    for (const c of inverted)
      expect(hasTrimRange({ lo: c.limits[0], hi: c.limits[1] }), c.name).toBe(
        false,
      );
  });
});

describe("large-lane gap and ripple parity", () => {
  it("computes identical gap and ripple limits on a 150k-clip lane without spread overflow", () => {
    const count = 150_000;
    const lane: ClipRow[] = Array.from({ length: count }, (_, i) =>
      clipRow({
        id: `c-${i}`,
        source_id: `src-${i}`,
        recording_key: `rec-${i}`,
        source_start: 10,
        source_end: 11,
        source_duration_sec: 30,
        timeline_start: i * 2,
        timeline_end: i * 2 + 1,
      }),
    );

    expect(trimEdgeLimits(lane, 0, "in", "gap")).toEqual({ lo: 10, hi: 10.95 });
    expect(trimEdgeLimits(lane, 0, "out", "gap")).toEqual({
      lo: 10.05,
      hi: 12,
    });
    expect(trimEdgeLimits(lane, 75_000, "in", "gap")).toEqual({
      lo: 9,
      hi: 10.95,
    });
    expect(trimEdgeLimits(lane, 75_000, "out", "gap")).toEqual({
      lo: 10.05,
      hi: 12,
    });
    expect(trimEdgeLimits(lane, count - 1, "out", "gap")).toEqual({
      lo: 10.05,
      hi: 30,
    });

    expect(trimEdgeLimits(lane, 75_000, "in", "ripple")).toEqual({
      lo: 0,
      hi: 10.95,
    });
    expect(trimEdgeLimits(lane, 75_000, "out", "ripple")).toEqual({
      lo: 10.05,
      hi: 30,
    });
  });

  it("caps gap trims to neighboring clips even when lane order is unsorted", () => {
    const lane = [
      clipRow({
        id: "late",
        source_id: "src-late",
        recording_key: "rec-late",
        source_start: 10,
        source_end: 12,
        source_duration_sec: 40,
        timeline_start: 20,
        timeline_end: 22,
      }),
      clipRow({
        id: "mid",
        source_id: "src-mid",
        recording_key: "rec-mid",
        source_start: 10,
        source_end: 12,
        source_duration_sec: 40,
        timeline_start: 10,
        timeline_end: 12,
      }),
      clipRow({
        id: "early",
        source_id: "src-early",
        recording_key: "rec-early",
        source_start: 10,
        source_end: 12,
        source_duration_sec: 40,
        timeline_start: 4,
        timeline_end: 7.5,
      }),
    ];

    expect(trimEdgeLimits(lane, 1, "in", "gap")).toEqual({
      lo: 7.5,
      hi: 11.95,
    });
    expect(trimEdgeLimits(lane, 1, "out", "gap")).toEqual({
      lo: 10.05,
      hi: 20,
    });
  });

  it("matches naive O(N) gap scans across randomized sorted, overlapping, tied, and unsorted lanes", () => {
    function refGapLimits(
      lane: readonly ClipRow[],
      index: number,
      edge: "in" | "out",
    ) {
      const clip = lane[index]!;
      const EPS = 1e-6;
      if (edge === "out") {
        let minFollowing = Number.POSITIVE_INFINITY;
        let hasFollowing = false;
        for (let i = 0; i < lane.length; i += 1) {
          if (i === index) continue;
          const c = lane[i]!;
          if (c.timeline_start >= clip.timeline_end - EPS) {
            if (!hasFollowing || c.timeline_start < minFollowing) {
              minFollowing = c.timeline_start;
              hasFollowing = true;
            }
          }
        }
        return hasFollowing ? minFollowing : null;
      }
      let maxPreceding = 0;
      for (let i = 0; i < lane.length; i += 1) {
        if (i === index) continue;
        const c = lane[i]!;
        if (
          c.timeline_end <= clip.timeline_start + EPS &&
          c.timeline_end > maxPreceding
        ) {
          maxPreceding = c.timeline_end;
        }
      }
      return maxPreceding;
    }

    let seed = 0x1234567;
    const rand = () => {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      return seed / 0x100000000;
    };

    for (let trial = 0; trial < 20; trial += 1) {
      const n = 25;
      const lane: ClipRow[] = [];
      let t = 0;
      for (let i = 0; i < n; i += 1) {
        const len = 0.5 + Math.floor(rand() * 10) * 0.25;
        const tlStart = trial % 2 === 0 ? t : Math.floor(rand() * 30) * 0.5;
        const tlEnd = tlStart + len;
        t = tlEnd + (rand() < 0.4 ? 0 : 0.2);
        lane.push(
          clipRow({
            id: `t${trial}-${i}`,
            source_id: `src-${i}`,
            recording_key: `rec-${i}`,
            source_start: 10,
            source_end: 10 + len,
            source_duration_sec: 40,
            timeline_start: tlStart,
            timeline_end: tlEnd,
          }),
        );
      }
      for (let i = 0; i < n; i += 1) {
        const bounds = trimNeighborBounds(lane, i, "gap");
        const inRef = refGapLimits(lane, i, "in");
        const outRef = refGapLimits(lane, i, "out");
        const expectedLo = Math.max(
          0,
          lane[i]!.source_start -
            Math.max(0, lane[i]!.timeline_start - (inRef ?? 0)),
        );
        const expectedHi = Math.min(
          lane[i]!.source_duration_sec ?? lane[i]!.source_end,
          outRef === null
            ? Number.POSITIVE_INFINITY
            : lane[i]!.source_end + Math.max(0, outRef - lane[i]!.timeline_end),
        );
        expect(bounds.neighborLo).toBeCloseTo(expectedLo, 9);
        expect(bounds.neighborHi).toBeCloseTo(expectedHi, 9);
      }
    }

    const hugeLane: ClipRow[] = Array.from({ length: 1000 }, (_, i) =>
      clipRow({
        id: `b-${i}`,
        source_id: `s-${i}`,
        recording_key: `r-${i}`,
        source_start: 5,
        source_end: 10,
        source_duration_sec: 30,
        timeline_start: i * 6,
        timeline_end: i * 6 + 5,
      }),
    );
    const t0 = performance.now();
    let checksum = 0;
    for (let i = 0; i < hugeLane.length; i += 1) {
      const b = trimNeighborBounds(hugeLane, i, "gap");
      checksum += b.neighborLo + b.neighborHi;
    }
    const elapsedMs = performance.now() - t0;
    expect(Number.isFinite(checksum)).toBe(true);
    expect(elapsedMs).toBeLessThan(200);
  });
});
