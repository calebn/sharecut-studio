import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import {
  type ContractClip,
  type ContractTrack,
  contractClipRow,
  contractTrack,
} from "../test/contractProject";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import { SRC_ROOT } from "../test/sourceFiles";
import { extractClipsInRange, KEEP_CLIP_FADES } from "./selectionClipboard";

type Contract = {
  tracks: ContractTrack[];
  copy_cases: {
    name: string;
    clip: ContractClip;
    range: [number, number];
    extract: {
      source: [number, number];
      at: number;
      steps?: [number, number][];
      drift_ppm?: number;
    } | null;
  }[];
};

const CONTRACT = JSON.parse(
  readFileSync(
    join(SRC_ROOT, "../../../contracts/trim-edge-limits.json"),
    "utf8",
  ),
) as Contract;

describe("Copy keeps a clip's timing map (contracts/trim-edge-limits.json)", () => {
  const track = CONTRACT.tracks[0];
  if (!track) throw new Error("the contract names no track");
  it.each(CONTRACT.copy_cases)("$name", ({ clip, range, extract }) => {
    const row = contractClipRow(track, [], clip);
    const project = minimalProject({
      tracks: [contractTrack(track)],
      clips: { tracks: { host: [row] }, clip_count: 1 },
    });
    const got = extractClipsInRange(project, ...range, KEEP_CLIP_FADES);
    if (!extract) {
      expect(got).toEqual([]);
      return;
    }
    const [sourceStart, sourceEnd] = extract.source;
    expect(got).toHaveLength(1);
    expect(got[0]).toMatchObject({
      source_start: expect.closeTo(sourceStart, 6),
      source_end: expect.closeTo(sourceEnd, 6),
      relative_timeline_start: expect.closeTo(extract.at, 6),
    });
    const { steps = [], drift_ppm } = extract;
    expect(got[0]?.timing).toEqual(
      steps.length || drift_ppm
        ? {
            steps: steps.map(([at, delta_sec]) => ({ at, delta_sec })),
            ...(drift_ppm ? { drift_ppm } : {}),
          }
        : undefined,
    );
  });
});

describe("Copy and a crossfade (tests/test_crossfade_ends.py)", () => {
  const row = (id: string, start: number, end: number, blend: boolean) =>
    clipRow({
      id,
      track_id: "host",
      timeline_start: start,
      timeline_end: end,
      source_start: start,
      source_end: end,
      fade_in_ms: blend ? 1000 : 0,
      fade_out_ms: blend ? 0 : 1000,
      join_in_mode: blend ? "crossfade" : "fade",
    });
  const project = minimalProject({
    tracks: [sampleTrack({ id: "host" })],
    clips: {
      tracks: { host: [row("a", 0, 10, false), row("b", 10, 27, true)] },
      clip_count: 2,
    },
  });
  const fades = (from: number, to: number) =>
    extractClipsInRange(project, from, to, KEEP_CLIP_FADES).map((e) => [
      e.fade_in_ms,
      e.fade_out_ms,
      e.join_in_mode,
    ]);

  it("leaves it behind when the range holds one side only", () => {
    expect(fades(14, 16)).toEqual([[0, 0, "fade"]]);
    expect(fades(4, 6)).toEqual([[0, 0, "fade"]]);
    expect(fades(10, 12)).toEqual([[0, 0, "fade"]]);
    expect(fades(8, 10)).toEqual([[0, 0, "fade"]]);
  });

  it("takes it along when the range holds the join", () => {
    expect(fades(8, 12)).toEqual([
      [0, 1000, "fade"],
      [1000, 0, "crossfade"],
    ]);
  });
});
