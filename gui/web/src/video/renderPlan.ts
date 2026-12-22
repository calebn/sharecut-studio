import {
  PLAN_FORMAT,
  PLAN_SEMANTICS_REV,
  PLAN_TICK_HZ,
} from "../types/limits.generated";

export type Rect = readonly [number, number, number, number];
export type Ratio = readonly [number, number];
export type Span = readonly [number, number];

export type PictureLayer = Readonly<{
  media: number;
  chunk: number;
  s_in: number;
  step: Ratio;
  crop: Rect;
  dest: Rect;
  z: number;
}>;
export type SlateLayer = Readonly<{
  slate: "no_camera";
  dest: Rect;
  z: number;
}>;
export type PlanLayer = PictureLayer | SlateLayer;
export type CaptionRow = Readonly<{ rel: Span; lines: readonly string[] }>;
export type OverlayRow = Readonly<{
  rel: Span;
  kind: string;
  content: string;
  dest: Rect;
  z: number;
}>;
export type PlanPiece = Readonly<{
  f0: number;
  take: number;
  t_in: number;
  t_out: number;
  frames: number;
  layout:
    | "single"
    | "split_2up"
    | "grid_3up"
    | "grid_4up"
    | "grid_5up"
    | "grid_6up"
    | "grid_7up"
    | "grid_8up"
    | "grid_9up";
  layers: readonly PlanLayer[];
  captions: readonly CaptionRow[];
  overlays: readonly OverlayRow[];
  key: string;
}>;
export type PlanMedia = Readonly<{
  key: string;
  w: number;
  h: number;
  fps: Ratio;
  vfr: number;
  rotation: number;
}>;
export type RenderPlan = Readonly<{
  format: string;
  rev: number;
  tick_hz: number;
  aspect: string;
  out: readonly [number, number];
  fps: Ratio;
  frames: number;
  media: readonly PlanMedia[];
  pieces: readonly PlanPiece[];
  caption_style?: string;
  plan_hash: string;
}>;
export type PlanParseError = Readonly<{
  error: "format" | "rev" | "shape" | "float" | "tiling" | "unsafe";
  detail: string;
}>;
export type LayerSample =
  | Readonly<{
      mediaKey: string;
      sourceTick: number;
      crop: Rect;
      dest: Rect;
      z: number;
    }>
  | SlateLayer;
export type FrameSample = Readonly<{
  layers: readonly LayerSample[];
  captions: readonly (readonly string[])[];
  overlays: readonly Readonly<{
    kind: string;
    content: string;
    dest: Rect;
    z: number;
  }>[];
}>;

const fail = (
  error: PlanParseError["error"],
  detail: string,
): PlanParseError => ({
  error,
  detail,
});

function firstFloat(value: unknown, path: string): string | null {
  if (typeof value === "number")
    return Number.isSafeInteger(value) ? null : path;
  if (Array.isArray(value)) {
    for (const [i, item] of value.entries()) {
      const found = firstFloat(item, `${path}[${i}]`);
      if (found !== null) return found;
    }
    return null;
  }
  if (typeof value === "object" && value !== null) {
    for (const [key, item] of Object.entries(value)) {
      const found = firstFloat(item, `${path}.${key}`);
      if (found !== null) return found;
    }
  }
  return null;
}

const LAYOUT_SLOTS: Readonly<Record<PlanPiece["layout"], number>> = {
  single: 1,
  split_2up: 2,
  grid_3up: 3,
  grid_4up: 4,
  grid_5up: 5,
  grid_6up: 6,
  grid_7up: 7,
  grid_8up: 8,
  grid_9up: 9,
};

const isPicture = (layer: PlanLayer): layer is PictureLayer => "media" in layer;

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const isRatio = (value: unknown, minNum: number): boolean =>
  Array.isArray(value) &&
  value.length === 2 &&
  Number.isInteger(value[0]) &&
  Number.isInteger(value[1]) &&
  value[0] >= minNum &&
  value[1] > 0;

const isSpan = (value: unknown): boolean =>
  Array.isArray(value) &&
  value.length === 2 &&
  Number.isInteger(value[0]) &&
  Number.isInteger(value[1]);

const isRect = (value: unknown): boolean =>
  Array.isArray(value) && value.length === 4;

function badLayer(layer: unknown, mediaCount: number): string | null {
  if (!isObject(layer)) return "layer";
  if (!isPicture(layer as PlanLayer)) return null;
  const media = layer.media;
  const known =
    typeof media === "number" &&
    Number.isInteger(media) &&
    media >= 0 &&
    media < mediaCount;
  if (!known) return "media";
  if (!isRatio(layer.step, 0)) return "step";
  return isRect(layer.crop) && isRect(layer.dest) ? null : "rect";
}

function badRows(rows: unknown): boolean {
  return (
    !Array.isArray(rows) || !rows.every((r) => isObject(r) && isSpan(r.rel))
  );
}

function badShape(plan: RenderPlan): string | null {
  if (!isRatio(plan.fps, 1)) return "fps";
  if (plan.tick_hz !== PLAN_TICK_HZ) return "tick_hz";
  const mediaCount = Array.isArray(plan.media) ? plan.media.length : 0;
  for (const [i, piece] of plan.pieces.entries()) {
    if (!isObject(piece)) return `pieces[${i}]`;
    const slots = LAYOUT_SLOTS[piece.layout];
    if (slots === undefined || !Array.isArray(piece.layers)) {
      return `pieces[${i}].layout`;
    }
    if (piece.layers.length !== slots) return `pieces[${i}].layout`;
    for (const layer of piece.layers) {
      const bad = badLayer(layer, mediaCount);
      if (bad !== null) return `pieces[${i}].${bad}`;
    }
    if (badRows(piece.captions)) return `pieces[${i}].captions`;
    if (badRows(piece.overlays)) return `pieces[${i}].overlays`;
  }
  return null;
}

function tilingGap(plan: RenderPlan): string | null {
  let next = 0;
  for (const [i, piece] of plan.pieces.entries()) {
    if (piece.f0 !== next || piece.take < 1 || piece.take > piece.frames) {
      return `pieces[${i}]`;
    }
    next = piece.f0 + piece.take;
  }
  return next === plan.frames ? null : "end";
}

function unsafeProduct(plan: RenderPlan): string | null {
  if (plan.frames * plan.tick_hz * plan.fps[1] > Number.MAX_SAFE_INTEGER)
    return "frames";
  for (const [i, piece] of plan.pieces.entries()) {
    for (const layer of piece.layers) {
      if (
        isPicture(layer) &&
        piece.frames * layer.step[0] > Number.MAX_SAFE_INTEGER
      ) {
        return `pieces[${i}]`;
      }
    }
    for (const row of [...piece.captions, ...piece.overlays]) {
      const reach = Math.max(Math.abs(row.rel[0]), Math.abs(row.rel[1]));
      if (reach * plan.fps[0] > Number.MAX_SAFE_INTEGER) return `pieces[${i}]`;
    }
  }
  return null;
}

export function parseRenderPlan(json: unknown): RenderPlan | PlanParseError {
  if (typeof json !== "object" || json === null)
    return fail("shape", "not an object");
  const plan = json as RenderPlan;
  if (plan.format !== PLAN_FORMAT) return fail("format", String(plan.format));
  if (plan.rev !== PLAN_SEMANTICS_REV) return fail("rev", String(plan.rev));
  if (!Array.isArray(plan.pieces) || !Array.isArray(plan.fps)) {
    return fail("shape", "pieces or fps missing");
  }
  const float = firstFloat(json, "plan");
  if (float !== null) return fail("float", float);
  const shape = badShape(plan);
  if (shape !== null) return fail("shape", shape);
  const gap = tilingGap(plan);
  if (gap !== null) return fail("tiling", gap);
  const unsafe = unsafeProduct(plan);
  return unsafe === null ? plan : fail("unsafe", unsafe);
}

export function pieceAt(
  plan: RenderPlan,
  frame: number,
): PlanPiece | undefined {
  if (frame < 0 || frame >= plan.frames) return undefined;
  let lo = 0;
  let hi = plan.pieces.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if ((plan.pieces[mid]?.f0 ?? frame + 1) <= frame) lo = mid;
    else hi = mid - 1;
  }
  return plan.pieces[lo];
}

const within = (rel: Span, at: number, scale: number) =>
  rel[0] * scale <= at && at < rel[1] * scale;

export function sampleAt(
  plan: RenderPlan,
  frame: number,
): FrameSample | undefined {
  const piece = pieceAt(plan, frame);
  if (piece === undefined) return undefined;
  const j = frame - piece.f0;
  const at = j * plan.tick_hz * plan.fps[1];
  const scale = plan.fps[0];
  return {
    layers: piece.layers.map((layer) => {
      if (!isPicture(layer)) return layer;
      const steps = j * layer.step[0];
      return {
        mediaKey: (plan.media[layer.media] as PlanMedia).key,
        sourceTick:
          layer.s_in + (steps - (steps % layer.step[1])) / layer.step[1],
        crop: layer.crop,
        dest: layer.dest,
        z: layer.z,
      };
    }),
    captions: piece.captions
      .filter((r) => within(r.rel, at, scale))
      .map((r) => r.lines),
    overlays: piece.overlays
      .filter((r) => within(r.rel, at, scale))
      .map(({ kind, content, dest, z }) => ({ kind, content, dest, z })),
  };
}
