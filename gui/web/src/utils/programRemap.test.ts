import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { SRC_ROOT } from "../test/sourceFiles";
import {
  type ProgramRemap,
  type RemapProgram,
  remapProgramForCut,
  remapProgramForReplace,
  shiftProgramForInsert,
} from "./programRemap";

type Timed = { id: string; start: number; end: number };
type ProgramShot = Timed & {
  cam: string;
  source: "auto" | "pinned";
  reviewed: boolean;
};
type ProgramOverlay = Timed & {
  kind: "broll" | "still" | "lower_third";
  ref: string;
};
type TestProgram = RemapProgram<ProgramShot, ProgramOverlay>;

type ShotRow = [string, number, number, string, "auto" | "pinned", boolean?];
type OverlayRow = [string, ProgramOverlay["kind"], number, number, string];
type Rows = { shots: ShotRow[]; overlays: OverlayRow[] };

type Contract = {
  program_cases: {
    name: string;
    program: Rows;
    op:
      | { kind: "cut"; start: number; end: number }
      | { kind: "insert"; at: number; duration: number }
      | { kind: "replace"; from: number; to: number; length: number }
      | { kind: "none" };
    expect: Rows;
    dropped?: { shots: string[]; overlays: string[] };
  }[];
};

const CONTRACT = JSON.parse(
  readFileSync(join(SRC_ROOT, "../../../contracts/ripple-scope.json"), "utf8"),
) as Contract;

function toProgram(rows: Rows): TestProgram {
  return {
    shots: rows.shots.map(
      ([id, start, end, cam, source, reviewed]): ProgramShot => ({
        id,
        start,
        end,
        cam,
        source,
        reviewed: reviewed === true,
      }),
    ),
    overlays: rows.overlays.map(
      ([id, kind, start, end, ref]): ProgramOverlay => ({
        id,
        kind,
        start,
        end,
        ref,
      }),
    ),
  };
}

function apply(
  program: TestProgram,
  op: Contract["program_cases"][number]["op"],
): ProgramRemap<ProgramShot, ProgramOverlay> {
  switch (op.kind) {
    case "cut":
      return remapProgramForCut(program, op.start, op.end);
    case "insert":
      return shiftProgramForInsert(program, op.at, op.duration);
    case "replace":
      return remapProgramForReplace(program, op.from, op.to, op.length);
    case "none":
      return { program, droppedShots: [], droppedOverlays: [] };
  }
}

const near = (rows: number[][]) =>
  rows.map((row) => row.map((v) => expect.closeTo(v, 9)));

describe("program remap matches program_remap.py (contracts/ripple-scope.json)", () => {
  it.each(CONTRACT.program_cases)("$name", (c) => {
    const result = apply(toProgram(c.program), c.op);
    const want = toProgram(c.expect);
    expect(result.program.shots.map((s) => [s.start, s.end])).toEqual(
      near(want.shots.map((s) => [s.start, s.end])),
    );
    expect(
      result.program.shots.map((s) => [s.id, s.cam, s.source, s.reviewed]),
    ).toEqual(want.shots.map((s) => [s.id, s.cam, s.source, s.reviewed]));
    expect(result.program.overlays.map((o) => [o.start, o.end])).toEqual(
      near(want.overlays.map((o) => [o.start, o.end])),
    );
    expect(result.program.overlays.map((o) => o.id)).toEqual(
      want.overlays.map((o) => o.id),
    );
    expect(result.droppedShots).toEqual(c.dropped?.shots ?? []);
    expect(result.droppedOverlays).toEqual(c.dropped?.overlays ?? []);
  });

  it("never mutates the program it was given", () => {
    const program = toProgram({
      shots: [["a", 0, 10, "cam1", "auto"]],
      overlays: [],
    });
    const before = structuredClone(program);
    remapProgramForCut(program, 4, 6);
    shiftProgramForInsert(program, 4, 2);
    remapProgramForReplace(program, 4, 6, 1);
    expect(program).toEqual(before);
  });
});
