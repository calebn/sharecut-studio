/** Pure compact reframe row and frame-source pick of the phone's video controls (`#6039` VID-12). */
import type { AspectRatio } from "./compositorLayout";
import {
  type AvailableVideoTiers,
  type FrameSourceTierDecision,
  type MonitorInteractionMode,
  selectFrameSourceTier,
} from "./frameSourceTiers";

const RATIOS = ["16:9", "9:16", "1:1", "4:5"] as const;
const MODES = ["playing", "paused", "scrubbing", "reframing"] as const;
const PAN_DIRS = ["left", "right", "up", "down"] as const;
const PROTO = new Set([
  "__proto__",
  "prototype",
  ...Object.getOwnPropertyNames(Object.prototype),
]);

export type PanDirection = (typeof PAN_DIRS)[number];
export type CompactReframeState = Readonly<{
  aspectRatio: AspectRatio;
  focalX: number;
  focalY: number;
  zoom: number;
  /** All of the picture shows. The crop stays beside it. */
  whole: boolean;
  autoFramed: boolean;
  isDirty: boolean;
}>;
export type CompactReframeAction =
  | Readonly<{ type: "zoom_in" | "zoom_out"; step?: number }>
  | Readonly<{ type: "step_zoom"; delta: number }>
  | Readonly<{ type: "nudge_pan"; direction: PanDirection; step?: number }>
  | Readonly<{
      type: "auto_frame_face";
      focalX?: number;
      focalY?: number;
      zoom?: number;
    }>
  | Readonly<{ type: "toggle_whole" }>
  | Readonly<{ type: "reset" }>;
export type CompactReframeRowInput = Readonly<{
  state: CompactReframeState;
  hasVideo: boolean;
}>;
export type CompactReframeButton = Readonly<{
  id: string;
  kind: "aspect" | "whole" | "zoom" | "pan" | "auto_frame" | "reset";
  label: string;
  ariaLabel: string;
  active: boolean;
  disabled: boolean;
}>;
export type PhoneEditorVideoTierInput = Readonly<{
  mode: MonitorInteractionMode;
  hasCameraMedia: boolean;
  availableTiers: AvailableVideoTiers;
  online?: boolean;
}>;

function assertObj(v: unknown, k: string): Record<string, unknown> {
  if (typeof v !== "object" || v === null || Array.isArray(v))
    throw new RangeError(k);
  const p = Object.getPrototypeOf(v);
  if ((p !== Object.prototype && p !== null) || Object.hasOwn(v, "__proto__"))
    throw new RangeError(k);
  for (const x of Object.keys(v)) if (PROTO.has(x)) throw new RangeError(k);
  return v as Record<string, unknown>;
}
function oneOf<S extends string>(v: unknown, list: readonly S[], k: string): S {
  for (const x of list) if (v === x) return x;
  throw new RangeError(k);
}
function bool(v: unknown, k: string, fb?: boolean): boolean {
  if (v === undefined && fb !== undefined) return fb;
  if (typeof v !== "boolean") throw new RangeError(k);
  return v;
}
const bnd = (v: unknown, k: string, min = 0, inc = false, max = 1 / 0) => {
  if (typeof v !== "number" || !Number.isFinite(v)) throw new RangeError(k);
  if ((inc ? v < min : v <= min) || v > max) throw new RangeError(k);
  return v;
};
const pos = (v: unknown, k: string) => bnd(v, k, 0, false);
const unit = (v: unknown, k: string) => bnd(v, k, 0, true, 1);
const clamp = (n: number, lo: number, hi: number) =>
  Math.min(hi, Math.max(lo, n));
const r4 = (n: number) => Math.round(n * 1e4) / 1e4;
function parseReframeState(v: unknown, strict: boolean): CompactReframeState {
  const o = assertObj(v, "state");
  const g = (k: keyof CompactReframeState, fb: unknown): unknown =>
    strict ? o[k] : (o[k] ?? fb);
  const base = {
    aspectRatio: oneOf(g("aspectRatio", "16:9"), RATIOS, "ratio"),
    focalX: unit(g("focalX", 0.5), "fx"),
    focalY: unit(g("focalY", 0.5), "fy"),
    zoom: bnd(g("zoom", 1.0), "zoom", 1, true, 4),
    whole: bool(g("whole", false), "whole"),
    autoFramed: bool(g("autoFramed", false), "auto"),
  };
  const isDirty = isReframeDirty(base);
  if (bool(strict ? o.isDirty : (o.isDirty ?? isDirty), "dirty") !== isDirty)
    throw new RangeError("isDirty");
  return { ...base, isDirty };
}

/** Creates and validates a compact reframe controller state. */
export const createCompactReframeState = (
  initial?: Partial<CompactReframeState>,
): CompactReframeState => parseReframeState(initial ?? {}, false);

const isReframeDirty = (n: Omit<CompactReframeState, "isDirty">) =>
  n.aspectRatio !== "16:9" ||
  n.whole ||
  n.autoFramed ||
  Math.abs(n.focalX - 0.5) > 1e-9 ||
  Math.abs(n.focalY - 0.5) > 1e-9 ||
  Math.abs(n.zoom - 1) > 1e-9;

/** Applies a deterministic reframe action, clamping zoom and focal bounds. */
export function applyCompactReframeAction(
  state: CompactReframeState,
  action: CompactReframeAction,
): CompactReframeState {
  const cur = parseReframeState(state, true);
  const act = assertObj(action, "action");
  const t = act.type;
  const done = (p: Partial<CompactReframeState>): CompactReframeState => {
    const n = { ...cur, ...p };
    return { ...n, isDirty: isReframeDirty(n) };
  };
  if (t === "reset") return createCompactReframeState();
  if (t === "toggle_whole")
    return done({ whole: !cur.whole, autoFramed: false });
  if (t === "auto_frame_face")
    return done({
      focalX: unit(act.focalX ?? 0.5, "fx"),
      focalY: unit(act.focalY ?? 0.4, "fy"),
      zoom: bnd(act.zoom ?? Math.max(cur.zoom, 1.25), "zoom", 1, true, 4),
      autoFramed: true,
    });
  if (t === "nudge_pan") {
    const d = oneOf(act.direction, PAN_DIRS, "dir");
    const s = pos(act.step ?? 0.05, "step");
    const ax = d === "left" || d === "right" ? "focalX" : "focalY";
    return done({
      [ax]: clamp(r4(cur[ax] + (d === "left" || d === "up" ? -s : s)), 0, 1),
      autoFramed: false,
    });
  }
  if (t !== "step_zoom" && t !== "zoom_in" && t !== "zoom_out")
    throw new RangeError("action.type");
  const delta =
    t === "step_zoom"
      ? bnd(act.delta, "delta", -Infinity, true)
      : (t === "zoom_in" ? 1 : -1) * pos(act.step ?? 0.25, "step");
  return done({ zoom: clamp(r4(cur.zoom + delta), 1, 4), autoFramed: false });
}

/** Plans single-row compact phone reframe controls. */
export function planCompactReframeRow(
  input: CompactReframeRowInput,
): readonly CompactReframeButton[] {
  const o = assertObj(input, "input");
  const s = parseReframeState(o.state, true);
  const hasVideo = bool(o.hasVideo, "hasVideo");
  const buttons: CompactReframeButton[] = [];
  if (hasVideo) {
    const add = (
      id: string,
      kind: CompactReframeButton["kind"],
      label: string,
      disabled = false,
      active = false,
    ) =>
      buttons.push({
        id,
        kind,
        label,
        ariaLabel: kind === "aspect" ? `Aspect ${label}` : label,
        active,
        disabled,
      });
    for (const r of RATIOS)
      add(`aspect:${r}`, "aspect", r, false, s.aspectRatio === r);
    add("whole", "whole", "Show all of it", false, s.whole);
    add("zoom_out", "zoom", "Zoom out", s.whole || s.zoom <= 1);
    add("zoom_in", "zoom", "Zoom in", s.whole || s.zoom >= 4);
    const fl = [s.focalX <= 0, s.focalX >= 1, s.focalY <= 0, s.focalY >= 1];
    const lb = ["Left", "Right", "Up", "Down"];
    for (let i = 0; i < 4; i += 1)
      add(`pan_${PAN_DIRS[i] ?? "left"}`, "pan", lb[i] ?? "", s.whole || fl[i]);
    add("auto_frame", "auto_frame", "Auto-frame", s.whole, s.autoFramed);
    add("reset", "reset", "Reset", !s.isDirty);
  }
  return buttons;
}

/** Resolves video frame source tier for a share-link phone editor (360p guard). */
export function resolvePhoneEditorVideoTier(
  input: PhoneEditorVideoTierInput,
): FrameSourceTierDecision {
  const o = assertObj(input, "input");
  const t = assertObj(o.availableTiers, "availableTiers");
  const b = (k: keyof AvailableVideoTiers) => bool(t[k], k);
  b("proxy540p");
  b("proxy1080pLocal");
  return selectFrameSourceTier({
    mode: oneOf(o.mode, MODES, "mode"),
    hasCameraMedia: bool(o.hasCameraMedia, "hasCameraMedia"),
    online: bool(o.online, "online", true),
    deviceClass: "phone",
    isTunnelOrShare: true,
    hostLocal1080pOptIn: false,
    availableTiers: {
      proxy360p: b("proxy360p"),
      proxy540p: false,
      proxy1080pLocal: false,
      fullResStill: b("fullResStill"),
      spriteScrub: b("spriteScrub"),
    },
  });
}
