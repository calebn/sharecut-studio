import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import {
  type ContractClip,
  type ContractTrack,
  contractClipRow,
  contractTrack,
} from "../test/contractProject";
import { minimalProject } from "../test/fixtures";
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
