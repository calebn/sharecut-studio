/**
 * Pure TypeScript video overlays, lower-third preview, brand template,
 * aspect-aware layout, and phone single-row state engine (`#6137`, VID-18).
 * Zero DOM/window/storage dependencies.
 */
import {
  ASPECT_RATIOS,
  type AspectRatio,
  type PixelRect,
} from "./compositorLayout";
import { PHONE_MAX_OVERLAY_ROWS } from "./phoneEditControls";

export { PHONE_MAX_OVERLAY_ROWS };
export const DEFAULT_LOWER_THIRD_DURATION_SEC = 4.0;
export const DEFAULT_MIN_OVERLAY_DURATION_SEC = 0.05;
export const PORTRAIT_BOTTOM_SAFE_MARGIN_FRAC = 0.3;

const KINDS = ["broll", "still", "lower_third"] as const;
const FITS = ["contain", "cover"] as const;
const ALIGNS = ["left", "center", "right"] as const;
const MEDIA = ["broll", "still"] as const;
export type OverlayKind = (typeof KINDS)[number];
export type OverlayFitMode = (typeof FITS)[number];
export type LowerThirdAlignment = (typeof ALIGNS)[number];
type Rec = Record<string, unknown>;
type DimPair = readonly [number, number];
type Dims = DimPair | { readonly width: number; readonly height: number };
type Fades = Readonly<{ fadeInSec: number; fadeOutSec: number }>;
type OptMeta = Partial<Fades> & Readonly<{ row?: number; pinned?: boolean }>;
type BaseCanvas = Readonly<{
  aspectRatio: AspectRatio;
  canvasWidth: number;
  canvasHeight: number;
}>;
type FrameTarget = BaseCanvas &
  Readonly<{ sourceDims?: Readonly<Record<string, Dims>> }>;
type FrameCtx = {
  ar: AspectRatio;
  cw: number;
  ch: number;
  dims?: Record<string, DimPair>;
};
export type BrandTemplate = Readonly<{
  name: string;
  fontFamily: string;
  primaryColor: string;
  secondaryColor: string;
  textColor: string;
  backgroundColor: string;
  backgroundOpacity: number;
  captionStylePreset: string;
  cornerRadiusPx: number;
  lowerThirdDurationSec: number;
}>;
export type LowerThirdContent = Fades &
  Readonly<{
    kind: "lower_third";
    speakerId: string;
    displayName: string;
    subtitle: string;
    alignment: LowerThirdAlignment;
  }>;
export type MediaOverlayContent = Fades &
  Readonly<{
    kind: "broll" | "still";
    assetId: string;
    sourceStartSec: number;
    fitMode: OverlayFitMode;
    opacity: number;
    muteAudio: boolean;
  }>;
export type VideoOverlay = Readonly<{
  overlayId: string;
  kind: OverlayKind;
  row: number;
  startSec: number;
  endSec: number;
  content: LowerThirdContent | MediaOverlayContent;
  pinned: boolean;
}>;
export type ActiveOverlayLayer = Readonly<{
  overlay: VideoOverlay;
  rect: PixelRect;
  alpha: number;
  zIndex: number;
}>;
export type OverlayEditorState = Readonly<{
  visible: boolean;
  isPhone: boolean;
  maxRows: number | null;
  canAddOverlay: boolean;
  overlays: readonly VideoOverlay[];
  activeLayers: readonly ActiveOverlayLayer[];
  template: BrandTemplate;
}>;

const EPS = 1e-9;
const HEX_RE = /^#(?:[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$/;
const ID_RE = /[^A-Za-z0-9._-]+/g;
const PROTO = new Set([
  "__proto__",
  "prototype",
  ...Object.getOwnPropertyNames(Object.prototype),
]);
const SPEC: Record<AspectRatio, readonly number[]> = {
  "16:9": [0.44, 0.11, 0.1, 0.075, 1920, 1080],
  "9:16": [0.8, 0.09, PORTRAIT_BOTTOM_SAFE_MARGIN_FRAC, 0.1, 1080, 1920],
  "1:1": [0.72, 0.11, 0.16, 0.08, 1080, 1080],
  "4:5": [0.74, 0.1, 0.18, 0.08, 1080, 1350],
};

function obj(v: unknown, k: string): Rec {
  if (!v || typeof v !== "object" || Array.isArray(v)) throw new RangeError(k);
  const p = Object.getPrototypeOf(v);
  if ((p !== Object.prototype && p !== null) || Object.hasOwn(v, "__proto__"))
    throw new RangeError(k);
  for (const x of Object.keys(v)) if (PROTO.has(x)) throw new RangeError(k);
  return v as Rec;
}
function oneOf<T extends string>(v: unknown, list: readonly T[], k: string): T {
  for (const x of list) if (v === x) return x;
  throw new RangeError(k);
}
const def = (v: unknown, fb: unknown) => (v === undefined ? fb : v);
const pick = (o: Rec, k: string, s: boolean, d?: unknown) =>
  s ? o[k] : def(o[k], d);
const bool = (v: unknown, k: string, fb?: boolean): boolean => {
  const x = fb === undefined ? v : def(v, fb);
  if (typeof x !== "boolean") throw new RangeError(k);
  return x;
};
const num = (v: unknown, k: string, pos = false, max = 1 / 0): number => {
  if (typeof v !== "number" || !Number.isFinite(v)) throw new RangeError(k);
  if ((pos ? v <= 0 : v < 0) || v > max) throw new RangeError(k);
  return v || 0;
};
const int = (v: unknown, k: string, min: number): number => {
  if (typeof v !== "number" || !Number.isSafeInteger(v) || v < min)
    throw new RangeError(k);
  return v || 0;
};
const str = (v: unknown, k: string, empty = false, noProto = false): string => {
  if (typeof v !== "string") throw new RangeError(k);
  for (let i = 0; i < v.length; i += 1) {
    const c = v.charCodeAt(i);
    if (c <= 0x1f || (c >= 0x7f && c <= 0x9f)) throw new RangeError(k);
  }
  const s = v.trim();
  if ((!empty && !s) || (noProto && PROTO.has(s))) throw new RangeError(k);
  return s;
};
const id = (v: unknown, k = "id") => str(v, k, false, true);
const hex = (v: unknown, k: string): string => {
  if (typeof v !== "string" || !HEX_RE.test(v)) throw new RangeError(k);
  return v.toUpperCase();
};
const asp = (v: unknown): AspectRatio => {
  if (typeof v !== "string" || PROTO.has(v) || !Object.hasOwn(ASPECT_RATIOS, v))
    throw new RangeError("aspectRatio");
  return v as AspectRatio;
};
function parseDims(raw: unknown): Record<string, DimPair> | undefined {
  if (raw === undefined) return undefined;
  const o = obj(raw, "sourceDims");
  const out = Object.create(null) as Record<string, DimPair>;
  for (const k of Object.keys(o)) {
    const d = o[k];
    const arr = Array.isArray(d) ? (d as unknown[]) : null;
    const m = arr ? null : obj(d, "dim");
    const w = arr ? (arr.length === 2 ? arr[0] : NaN) : m?.width;
    out[id(k, "k")] = [int(w, "sw", 1), int(arr ? arr[1] : m?.height, "sh", 1)];
  }
  return out;
}
function lt(o: Rec, strict: boolean): LowerThirdContent {
  return {
    kind: "lower_third",
    speakerId: id(o.speakerId, "speakerId"),
    displayName: str(o.displayName, "displayName"),
    subtitle: str(pick(o, "subtitle", strict, ""), "subtitle", true),
    alignment: oneOf(pick(o, "alignment", strict, "left"), ALIGNS, "alignment"),
    fadeInSec: num(pick(o, "fadeInSec", strict, 0.25), "fadeInSec"),
    fadeOutSec: num(pick(o, "fadeOutSec", strict, 0.25), "fadeOutSec"),
  };
}
function media(
  o: Rec,
  kind: "broll" | "still",
  strict: boolean,
): MediaOverlayContent {
  const src = num(pick(o, "sourceStartSec", strict, 0), "sourceStartSec");
  if (kind === "still" && src !== 0) throw new RangeError("sourceStartSec");
  return {
    kind,
    assetId: id(o.assetId, "assetId"),
    sourceStartSec: src,
    fitMode: oneOf(pick(o, "fitMode", strict, "cover"), FITS, "fitMode"),
    opacity: num(pick(o, "opacity", strict, 1), "opacity", true, 1),
    muteAudio: bool(o.muteAudio, "muteAudio", strict ? undefined : true),
    fadeInSec: num(pick(o, "fadeInSec", strict, 0), "fadeInSec"),
    fadeOutSec: num(pick(o, "fadeOutSec", strict, 0), "fadeOutSec"),
  };
}
function ovRec(
  overlayId: string,
  kind: OverlayKind,
  o: Rec,
  content: LowerThirdContent | MediaOverlayContent,
  endOverride?: number,
  strict = false,
): VideoOverlay {
  const s = num(o.startSec, "startSec");
  const e = endOverride === undefined ? num(o.endSec, "endSec") : endOverride;
  if (!Number.isFinite(e) || e <= s) throw new RangeError("endSec");
  const row = int(strict ? o.row : def(o.row, 0), "r", 0);
  const pinned = bool(o.pinned, "p", strict ? undefined : false);
  return { overlayId, kind, row, startSec: s, endSec: e, content, pinned };
}
function parseOv(raw: unknown): VideoOverlay {
  const o = obj(raw, "overlay");
  const kind = oneOf(o.kind, KINDS, "kind");
  const c = obj(o.content, "content");
  if (c.kind !== kind) throw new RangeError("content.kind");
  const ct = kind === "lower_third" ? lt(c, true) : media(c, kind, true);
  return ovRec(id(o.overlayId), kind, o, ct, undefined, true);
}
const parseList = (raw: unknown): readonly VideoOverlay[] => {
  if (!Array.isArray(raw)) throw new RangeError("overlays");
  return raw.map(parseOv);
};
const overlap = (a: VideoOverlay, b: VideoOverlay) =>
  a.startSec < b.endSec - EPS && b.startSec < a.endSec - EPS;
const cmpOv = (a: VideoOverlay, b: VideoOverlay): number =>
  a.row - b.row ||
  a.startSec - b.startSec ||
  (a.overlayId < b.overlayId ? -1 : a.overlayId > b.overlayId ? 1 : 0);
function checkList(
  list: readonly VideoOverlay[],
  maxRows?: number,
): readonly VideoOverlay[] {
  if (maxRows !== undefined) int(maxRows, "maxRows", 1);
  const sorted = [...list].sort(cmpOv);
  const seen = new Set<string>();
  const prevRow = new Map<number, VideoOverlay>();
  for (const ov of sorted) {
    if (seen.has(ov.overlayId)) throw new RangeError("duplicate overlayId");
    seen.add(ov.overlayId);
    if (maxRows !== undefined && ov.row >= maxRows) throw new RangeError("row");
    const prev = prevRow.get(ov.row);
    if (prev && overlap(ov, prev)) throw new RangeError("overlap");
    prevRow.set(ov.row, ov);
  }
  return sorted;
}
function findList(
  overlays: readonly VideoOverlay[],
  rawId: string,
): [VideoOverlay[], number] {
  const list = [...parseList(overlays)];
  const key = id(rawId, "overlayId");
  const idx = list.findIndex((o) => o.overlayId === key);
  if (idx < 0) throw new RangeError(`missing overlay ${key}`);
  return [list, idx];
}

/** Creates and validates a show-level brand template with canonical defaults. */
export function createBrandTemplate(p?: Partial<BrandTemplate>): BrandTemplate {
  const o = p === undefined ? {} : obj(p, "template");
  const g = (k: keyof BrandTemplate, d: unknown) => def(o[k], d);
  return {
    name: str(g("name", "Default Brand"), "name"),
    fontFamily: str(g("fontFamily", "Inter"), "fontFamily"),
    primaryColor: hex(g("primaryColor", "#1D4ED8"), "primaryColor"),
    secondaryColor: hex(g("secondaryColor", "#0F172A"), "secondaryColor"),
    textColor: hex(g("textColor", "#FFFFFF"), "textColor"),
    backgroundColor: hex(g("backgroundColor", "#0F172AE6"), "backgroundColor"),
    backgroundOpacity: num(g("backgroundOpacity", 0.9), "op", false, 1),
    captionStylePreset: str(g("captionStylePreset", "clean"), "preset"),
    cornerRadiusPx: int(g("cornerRadiusPx", 12), "radius", 0),
    lowerThirdDurationSec: num(g("lowerThirdDurationSec", 4), "ltDur", true),
  };
}

/** Builds a validated speaker lower-third overlay from speaker identity and template. */
export function createSpeakerLowerThird(
  input: OptMeta &
    Readonly<{
      overlayId?: string;
      speakerId: string;
      displayName: string;
      subtitle?: string;
      startSec: number;
      template?: BrandTemplate;
      alignment?: LowerThirdAlignment;
      durationSec?: number;
    }>,
): VideoOverlay {
  const o = obj(input, "input");
  const tpl = createBrandTemplate(o.template as Partial<BrandTemplate>);
  const c = lt(o, false);
  const s = num(o.startSec, "startSec");
  const dur = num(def(o.durationSec, tpl.lowerThirdDurationSec), "dur", true);
  const raw = c.speakerId.replace(ID_RE, "-").replace(/^-+|-+$/g, "");
  const dflt = `lt-${raw || "speaker"}-${Math.round(s * 1000)}`;
  return ovRec(id(def(o.overlayId, dflt)), "lower_third", o, c, s + dur);
}

/** Builds a validated b-roll or still image overlay. */
export function createMediaOverlay(
  input: OptMeta &
    Readonly<{
      overlayId: string;
      kind: "broll" | "still";
      assetId: string;
      startSec: number;
      endSec: number;
      sourceStartSec?: number;
      fitMode?: OverlayFitMode;
      opacity?: number;
      muteAudio?: boolean;
    }>,
): VideoOverlay {
  const o = obj(input, "input");
  const kind = oneOf(o.kind, MEDIA, "kind");
  return ovRec(id(o.overlayId), kind, o, media(o, kind, false));
}

/** Adds an overlay enforcing unique IDs, row bounds, and no same-row overlaps. */
export function addOverlay(
  overlays: readonly VideoOverlay[],
  overlay: VideoOverlay,
  options?: Readonly<{ maxRows?: number }>,
): readonly VideoOverlay[] {
  const opt = options === undefined ? {} : obj(options, "options");
  const max = opt.maxRows === undefined ? undefined : int(opt.maxRows, "m", 1);
  return checkList([...parseList(overlays), parseOv(overlay)], max);
}

/** Moves an overlay to a new start time (and optional row), preserving duration. */
export function moveOverlay(
  overlays: readonly VideoOverlay[],
  overlayId: string,
  options: Readonly<{ newStartSec: number; newRow?: number; maxRows?: number }>,
): readonly VideoOverlay[] {
  const [list, idx] = findList(overlays, overlayId);
  const opt = obj(options, "options");
  const s = num(opt.newStartSec, "newStartSec");
  const ov = list[idx] as VideoOverlay;
  const e = s + (ov.endSec - ov.startSec);
  if (!Number.isFinite(e) || e <= s) throw new RangeError("endSec");
  const row = int(def(opt.newRow, ov.row), "r", 0);
  list[idx] = { ...ov, row, startSec: s, endSec: e };
  const max = opt.maxRows === undefined ? undefined : int(opt.maxRows, "m", 1);
  return checkList(list, max);
}

/** Trims overlay edges; advances b-roll sourceStartSec on leading-edge trim. */
export function trimOverlay(
  overlays: readonly VideoOverlay[],
  overlayId: string,
  opts?: Readonly<{
    newStartSec?: number;
    newEndSec?: number;
    minDurationSec?: number;
  }>,
): readonly VideoOverlay[] {
  const [list, idx] = findList(overlays, overlayId);
  const opt = opts === undefined ? {} : obj(opts, "options");
  const minD = num(def(opt.minDurationSec, 0.05), "minD", true);
  const ov = list[idx] as VideoOverlay;
  const s = num(def(opt.newStartSec, ov.startSec), "newStartSec");
  const e = num(def(opt.newEndSec, ov.endSec), "newEndSec");
  if (e - s < minD - EPS || e <= s) throw new RangeError("duration");
  let c = ov.content;
  if (c.kind === "broll") {
    const next = c.sourceStartSec + (s - ov.startSec);
    if (next < -EPS) throw new RangeError("sourceStartSec");
    c = { ...c, sourceStartSec: next <= 0 ? 0 : next };
  }
  list[idx] = { ...ov, startSec: s, endSec: e, content: c };
  return checkList(list);
}

/** Removes an overlay by ID; throws RangeError if missing. */
export function removeOverlay(
  overlays: readonly VideoOverlay[],
  overlayId: string,
): readonly VideoOverlay[] {
  const [list, idx] = findList(overlays, overlayId);
  list.splice(idx, 1);
  return checkList(list);
}

/** Projects overlays onto Phone Edit's single overlay row (row === 0). */
export function enforcePhoneSingleRow(
  overlays: readonly VideoOverlay[],
  opts?: Readonly<{ dropConflicts?: boolean }>,
): readonly VideoOverlay[] {
  const o = opts === undefined ? {} : obj(opts, "opts");
  const drop = bool(o.dropConflicts, "dropConflicts", false);
  const out: VideoOverlay[] = [];
  for (const ov of checkList(parseList(overlays))) {
    if (out.some((ex) => overlap(ov, ex))) {
      if (drop) continue;
      throw new RangeError("phone single-row conflict");
    }
    out.push({ ...ov, row: 0 });
  }
  return checkList(out, PHONE_MAX_OVERLAY_ROWS);
}

const even = (v: number, min: number, max: number): number => {
  const hi = max - (max % 2);
  const lo = min + (min % 2);
  return hi < lo
    ? Math.max(0, hi)
    : Math.max(lo, Math.min(hi, Math.floor(v / 2 + 0.5) * 2));
};

/** Computes an even-aligned PixelRect strictly inside the target canvas. */
export function resolveOverlayRect(
  input: BaseCanvas &
    Readonly<{
      kind: OverlayKind;
      fitMode?: OverlayFitMode;
      sourceWidth?: number;
      sourceHeight?: number;
      alignment?: LowerThirdAlignment;
    }>,
): PixelRect {
  const o = obj(input, "input");
  const kind = oneOf(o.kind, KINDS, "kind");
  const ratio = asp(o.aspectRatio);
  const cw = int(o.canvasWidth, "cw", 2);
  const ch = int(o.canvasHeight, "ch", 2);
  const [cwE, chE] = [cw - (cw % 2), ch - (ch % 2)];
  const fit = oneOf(def(o.fitMode, "cover"), FITS, "fitMode");
  const align = oneOf(def(o.alignment, "left"), ALIGNS, "align");
  const sw = int(def(o.sourceWidth, cw), "sw", 1);
  const sh = int(def(o.sourceHeight, ch), "sh", 1);
  if (kind === "lower_third") {
    const [wf = 0, hf = 0, bf = 0, sf = 0] = SPEC[ratio];
    const [w, h] = [even(cw * wf, 2, cwE), even(ch * hf, 2, chE)];
    const mx = Math.max(0, cwE - w);
    const side = even(cw * sf, 0, mx);
    const bot = even(ch * bf, 0, chE - h);
    const cx = even(mx / 2, 0, mx);
    const x =
      align === "right" ? cwE - side - w : align === "center" ? cx : side;
    return { x, y: chE - bot - h, width: w, height: h };
  }
  if (fit === "cover") return { x: 0, y: 0, width: cwE, height: chE };
  const s = Math.min(cwE / sw, chE / sh);
  const [w, h] = [even(sw * s, 2, cwE), even(sh * s, 2, chE)];
  const x = even((cwE - w) / 2, 0, cwE - w);
  const y = even((chE - h) / 2, 0, chE - h);
  return { x, y, width: w, height: h };
}

/** Computes effective overlay alpha at tSec over half-open [startSec, endSec). */
export function computeOverlayAlpha(
  overlay: VideoOverlay,
  tSec: number,
): number {
  const ov = parseOv(overlay);
  const t = num(tSec, "tSec");
  if (t < ov.startSec || t >= ov.endSec) return 0;
  const base = ov.content.kind === "lower_third" ? 1 : ov.content.opacity;
  const dur = ov.endSec - ov.startSec;
  const [fi, fo] = [ov.content.fadeInSec, ov.content.fadeOutSec];
  const sc = fi + fo > dur ? dur / (fi + fo) : 1;
  const aIn = fi * sc <= 0 ? 1 : Math.min(1, (t - ov.startSec) / (fi * sc));
  const aOut = fo * sc <= 0 ? 1 : Math.min(1, (ov.endSec - t) / (fo * sc));
  return Math.max(0, Math.min(base, base * Math.min(aIn, aOut)));
}

function parseFrame(o: Rec, defAr?: AspectRatio): FrameCtx {
  const ar = asp(defAr ? def(o.aspectRatio, defAr) : o.aspectRatio);
  const [, , , , dw, dh] = SPEC[ar];
  const cw = int(defAr ? def(o.canvasWidth, dw) : o.canvasWidth, "cw", 2);
  const ch = int(defAr ? def(o.canvasHeight, dh) : o.canvasHeight, "ch", 2);
  return { ar, cw, ch, dims: parseDims(o.sourceDims) };
}

function planActive(list: readonly VideoOverlay[], t: number, cfg: FrameCtx) {
  const b = { aspectRatio: cfg.ar, canvasWidth: cfg.cw, canvasHeight: cfg.ch };
  return list
    .filter((ov) => ov.startSec <= t && t < ov.endSec)
    .sort(cmpOv)
    .map((ov, zIndex) => {
      const c = ov.content;
      const d = c.kind === "lower_third" ? undefined : cfg.dims?.[c.assetId];
      const rIn =
        c.kind === "lower_third"
          ? { ...b, kind: ov.kind, alignment: c.alignment }
          : {
              ...b,
              kind: ov.kind,
              fitMode: c.fitMode,
              sourceWidth: d?.[0],
              sourceHeight: d?.[1],
            };
      const rect = resolveOverlayRect(rIn);
      return { overlay: ov, rect, alpha: computeOverlayAlpha(ov, t), zIndex };
    });
}

/** Plans active overlay layers at tSec in deterministic (row, startSec, overlayId) z-order. */
export function planOverlayFrameLayers(
  input: FrameTarget &
    Readonly<{ overlays: readonly VideoOverlay[]; tSec: number }>,
): readonly ActiveOverlayLayer[] {
  const o = obj(input, "input");
  return planActive(parseList(o.overlays), num(o.tSec, "tSec"), parseFrame(o));
}

/** Builds overlay editor state, enforcing audio-only sovereignty and phone single-row. */
export function buildOverlayEditorState(
  input: Partial<FrameTarget> &
    Readonly<{
      hasVideo: boolean;
      overlays: readonly VideoOverlay[];
      template?: BrandTemplate;
      isPhone?: boolean;
      tSec?: number;
    }>,
): OverlayEditorState {
  const o = obj(input, "input");
  const hasVideo = bool(o.hasVideo, "hasVideo");
  const isPhone = bool(o.isPhone, "isPhone", false);
  const maxRows = isPhone ? PHONE_MAX_OVERLAY_ROWS : null;
  const template = createBrandTemplate(o.template as Partial<BrandTemplate>);
  const parsed = parseList(o.overlays);
  const tSec = o.tSec === undefined ? undefined : num(o.tSec, "tSec");
  const frame = parseFrame(o, isPhone ? "9:16" : "16:9");
  const overlays = hasVideo ? checkList(parsed, maxRows ?? undefined) : [];
  const active =
    hasVideo && tSec !== undefined ? planActive(overlays, tSec, frame) : [];
  return {
    visible: hasVideo,
    isPhone,
    maxRows,
    canAddOverlay: hasVideo,
    overlays,
    activeLayers: active,
    template,
  };
}
