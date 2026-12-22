import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { at, first, last } from "../test/at";
import { SRC_ROOT } from "../test/sourceFiles";
import {
  type PlanParseError,
  parseRenderPlan,
  pieceAt,
  type RenderPlan,
  sampleAt,
} from "./renderPlan";

const GOLDENS = join(SRC_ROOT, "../../../tests/fixtures/video_plan");
const CONTRACT = JSON.parse(
  readFileSync(join(SRC_ROOT, "../../../contracts/video-plan.json"), "utf-8"),
);
type Probe = { golden: string; frame: number; expected: unknown };

const raw = (name: string): Record<string, unknown> =>
  JSON.parse(readFileSync(join(GOLDENS, `${name}.json`), "utf-8"));

function parsed(name: string): RenderPlan {
  const plan = parseRenderPlan(raw(name));
  if ("error" in plan) throw new Error(`${name}: ${plan.error} ${plan.detail}`);
  return plan;
}

const errorOf = (json: unknown) =>
  (parseRenderPlan(json) as PlanParseError).error;

describe("render plan goldens", () => {
  const names = readdirSync(GOLDENS).map((f) => f.replace(/\.json$/, ""));

  it.each(names)("%s parses", (name) => {
    expect(parsed(name).pieces.length).toBeGreaterThan(0);
  });

  const probes: Probe[] = CONTRACT.probes;
  it.each(probes.map((p) => [`${p.golden}@${p.frame}`, p] as const))(
    "%s matches the Python sample",
    (_label, probe) => {
      expect(sampleAt(parsed(probe.golden), probe.frame)).toEqual(
        probe.expected,
      );
    },
  );
});

describe("parseRenderPlan refuses", () => {
  const base = raw("layouts_2_3_4");
  const pieces = base.pieces as Record<string, unknown>[];

  it("a non-object", () => {
    expect(errorOf(null)).toBe("shape");
    expect(errorOf({ ...base, pieces: undefined })).toBe("shape");
  });

  it("another format or revision", () => {
    expect(errorOf({ ...base, format: "other" })).toBe("format");
    expect(errorOf({ ...base, rev: 999 })).toBe("rev");
  });

  it("a float anywhere", () => {
    expect(errorOf({ ...base, frames: 1.5 })).toBe("float");
    const nested = [{ ...first(pieces), layers: [{ media: 0, s_in: 0.5 }] }];
    expect(errorOf({ ...base, pieces: nested })).toBe("float");
  });

  it("a tiling gap, an empty piece or a short end", () => {
    expect(errorOf({ ...base, pieces: pieces.slice(1) })).toBe("tiling");
    expect(errorOf({ ...base, pieces: [{ ...first(pieces), take: 0 }] })).toBe(
      "tiling",
    );
    expect(errorOf({ ...base, frames: 10_000 })).toBe("tiling");
  });

  it("an index, ratio, rectangle or layer count that does not fit", () => {
    const first0 = first(pieces);
    const layers = first0.layers as Record<string, unknown>[];
    const picture = first(layers);
    const withLayer = (layer: Record<string, unknown>) => ({
      ...base,
      pieces: [
        { ...first0, layers: [layer, ...layers.slice(1)] },
        ...pieces.slice(1),
      ],
    });
    expect(errorOf(withLayer({ ...picture, media: 99 }))).toBe("shape");
    expect(errorOf(withLayer({ ...picture, step: [1, 0] }))).toBe("shape");
    expect(errorOf(withLayer({ ...picture, crop: [0, 0, 1] }))).toBe("shape");
    expect(errorOf({ ...base, fps: [30, 0] })).toBe("shape");
    expect(
      errorOf({ ...base, pieces: [{ ...first0, layout: "grid_4up" }] }),
    ).toBe("shape");
  });

  it("a product past the safe integer range", () => {
    const picture = first(first(pieces).layers as Record<string, unknown>[]);
    const layers = first(pieces).layers as Record<string, unknown>[];
    const huge = [
      {
        ...first(pieces),
        layers: [{ ...picture, step: [2 ** 52, 1] }, ...layers.slice(1)],
      },
    ];
    expect(errorOf({ ...base, pieces: [...huge, ...pieces.slice(1)] })).toBe(
      "unsafe",
    );
    expect(errorOf({ ...base, fps: [30, 2 ** 40] })).toBe("unsafe");
    const row = { rel: [0, 2 ** 52], lines: ["x"] };
    const wide = [{ ...first(pieces), captions: [row] }, ...pieces.slice(1)];
    expect(errorOf({ ...base, pieces: wide })).toBe("unsafe");
  });

  it("a null or non-object piece or layer", () => {
    const first0 = first(pieces);
    const layers = first0.layers as unknown[];
    const withPiece = (piece: unknown) => ({
      ...base,
      pieces: [piece, ...pieces.slice(1)],
    });
    expect(errorOf(withPiece(null))).toBe("shape");
    expect(errorOf(withPiece("piece"))).toBe("shape");
    expect(errorOf(withPiece({ ...first0, layers: null }))).toBe("shape");
    for (const layer of [null, 7, [1]]) {
      expect(
        errorOf(withPiece({ ...first0, layers: [layer, ...layers.slice(1)] })),
      ).toBe("shape");
    }
  });

  it("missing or malformed caption and overlay rows", () => {
    const first0 = first(pieces);
    const withPiece = (patch: Record<string, unknown>) => ({
      ...base,
      pieces: [{ ...first0, ...patch }, ...pieces.slice(1)],
    });
    const bad = [undefined, null, {}, [null], [{ lines: [] }]];
    for (const rows of bad) {
      expect(errorOf(withPiece({ captions: rows }))).toBe("shape");
      expect(errorOf(withPiece({ overlays: rows }))).toBe("shape");
    }
    for (const rel of [[0], [0, "1"], [0, 1, 2], "ab", null]) {
      expect(errorOf(withPiece({ captions: [{ rel, lines: [] }] }))).toBe(
        "shape",
      );
    }
  });

  it("a tick rate other than the contract constant", () => {
    expect(errorOf({ ...base, tick_hz: 1 })).toBe("shape");
    expect(errorOf({ ...base, tick_hz: undefined })).toBe("shape");
  });

  it("ratio elements that are not integers", () => {
    const first0 = first(pieces);
    const layers = first0.layers as Record<string, unknown>[];
    const withStep = (step: unknown) => ({
      ...base,
      pieces: [
        { ...first0, layers: [{ ...first(layers), step }, ...layers.slice(1)] },
        ...pieces.slice(1),
      ],
    });
    expect(errorOf({ ...base, fps: ["30", 1] })).toBe("shape");
    expect(errorOf({ ...base, fps: [30, null] })).toBe("shape");
    expect(errorOf(withStep(["1", 1]))).toBe("shape");
    expect(errorOf(withStep([1, "2"]))).toBe("shape");
  });
});

describe("layout slot counts", () => {
  it("match the contract", () => {
    const counts = Object.fromEntries(
      Object.entries<{ landscape: { cells: unknown[] } }>(CONTRACT.layouts).map(
        ([name, grid]) => [name, grid.landscape.cells.length],
      ),
    );
    const seen = new Set<string>();
    for (const name of readdirSync(GOLDENS)) {
      for (const piece of parsed(name.replace(/\.json$/, "")).pieces) {
        expect(piece.layers.length).toBe(counts[piece.layout]);
        seen.add(piece.layout);
      }
    }
    expect([...seen].sort()).toEqual(Object.keys(counts).sort());
  });
});

describe("pieceAt and sampleAt", () => {
  it("find the piece that holds a frame and nothing outside the plan", () => {
    const plan = parsed("layouts_2_3_4");
    expect(pieceAt(plan, 0)).toBe(first(plan.pieces));
    expect(pieceAt(plan, at(plan.pieces, 2).f0)).toBe(at(plan.pieces, 2));
    expect(pieceAt(plan, plan.frames)).toBeUndefined();
    expect(pieceAt(plan, -1)).toBeUndefined();
    expect(sampleAt(plan, plan.frames)).toBeUndefined();
  });

  it("keep a slate slot as a slate", () => {
    const plan = parsed("layouts_2_3_4");
    const tail = last(plan.pieces);
    expect(sampleAt(plan, tail.f0)?.layers[3]).toEqual({
      slate: "no_camera",
      dest: [960, 540, 960, 540],
      z: 3,
    });
  });
});
