/**
 * Pure phone edit angle sheet, half-detent script-floor clamp, compact reframe
 * row, touch-gesture button twin registry & 360p guard (`#6039` VID-12).
 */
import type { VideoCameraResponse } from "../api";
import {
  type AspectRatio,
  PHONE_MONITOR_HEIGHTS_PX,
  type PhoneMonitorLayoutInput,
  type PhoneMonitorLayoutResult,
  type PhoneMonitorSize,
  type PhoneSheetDetent,
  resolvePhoneMonitorLayout,
} from "./compositorLayout";
import {
  type AvailableVideoTiers,
  type FrameSourceTierDecision,
  type MonitorInteractionMode,
  selectFrameSourceTier,
} from "./frameSourceTiers";
import { resolveSavedCameraFraming } from "./videoReframeMath";

export const MIN_TAP_TARGET_PX = 44;
export const ANGLE_TILE_MIN_WIDTH_PX = 56;
export const ANGLE_TILE_MIN_HEIGHT_PX = 44;
export const PHONE_MAX_OVERLAY_ROWS = 1;
export const HEADER_PINNED_CONTROLS = ["undo", "redo"] as const;
export type HeaderPinnedControl = (typeof HEADER_PINNED_CONTROLS)[number];

const T = MIN_TAP_TARGET_PX;
const W0 = ANGLE_TILE_MIN_WIDTH_PX;
const H0 = ANGLE_TILE_MIN_HEIGHT_PX;
const PIN = HEADER_PINNED_CONTROLS;
const RATIOS = ["16:9", "9:16", "1:1", "4:5"] as const;
const SIZES = ["off", "mini", "full"] as const;
const DETENTS = ["collapsed", "half", "expanded"] as const;
const MODES = ["playing", "paused", "scrubbing", "reframing"] as const;
const PAN_DIRS = ["left", "right", "up", "down"] as const;
const PROTO = new Set([
  "__proto__",
  "prototype",
  ...Object.getOwnPropertyNames(Object.prototype),
]);

export type PanDirection = (typeof PAN_DIRS)[number];
export type AngleSheetLayoutKind = "wide" | "grid";
type Shell = Readonly<{
  visible: boolean;
  overlayRowCount: number;
  headerPinnedControls: readonly HeaderPinnedControl[];
  meetsAllTapFloors: boolean;
}>;
type TileShared = Readonly<{
  label: string;
  hasFaceThumbnail: boolean;
  synced: boolean;
  active: boolean;
}>;
export type ClampPhoneSheetInput = Omit<
  PhoneMonitorLayoutInput,
  "requestedSize"
> &
  Readonly<{ requestedMonitorSize?: PhoneMonitorSize }>;
export type ClampPhoneSheetResult = Readonly<{
  visible: boolean;
  sheetDetent: PhoneSheetDetent;
  sheetHeightPx: number;
  headerPinnedControls: readonly HeaderPinnedControl[];
  monitor: PhoneMonitorLayoutResult;
  clamped: boolean;
  visibleScriptLines: number;
  meetsScriptFloor: boolean;
}>;
export type PhoneAngleCameraInput = TileShared &
  Readonly<{ cameraId: string; speakerName?: string }>;
export type PlanPhoneAngleSheetInput = ClampPhoneSheetInput &
  Readonly<{
    cameras: readonly PhoneAngleCameraInput[];
    sheetPaddingPx?: number;
    tileGapPx?: number;
    includeLayoutTiles?: boolean;
  }>;
export type PhoneAngleTile = TileShared &
  Readonly<{
    tileId: string;
    kind: "camera" | "layout";
    cameraId: string | null;
    layout: AngleSheetLayoutKind | null;
    speakerName: string | null;
    ariaLabel: string;
    disabled: boolean;
    tileWidthPx: number;
    tileHeightPx: number;
    overlayRowCount: number;
  }>;
export type PhoneAngleSheetPlan = Shell &
  Readonly<{
    sheet: ClampPhoneSheetResult;
    tiles: readonly PhoneAngleTile[];
    columns: number;
  }>;
export type CompactReframeState = Readonly<{
  aspectRatio: AspectRatio;
  focalX: number;
  focalY: number;
  zoom: number;
  autoFramed: boolean;
  isDirty: boolean;
}>;
export type CompactReframeAction =
  | Readonly<{ type: "set_aspect"; aspectRatio: AspectRatio }>
  | Readonly<{ type: "zoom_in" | "zoom_out"; step?: number }>
  | Readonly<{ type: "step_zoom"; delta: number }>
  | Readonly<{ type: "nudge_pan"; direction: PanDirection; step?: number }>
  | Readonly<{
      type: "auto_frame_face";
      focalX?: number;
      focalY?: number;
      zoom?: number;
    }>
  | Readonly<{ type: "reset" }>;
export type CompactReframeRowInput = Readonly<{
  state: CompactReframeState;
  hasVideo: boolean;
  viewportWidth?: number;
}>;
export type CompactReframeButton = Readonly<{
  id: string;
  kind: "aspect" | "zoom" | "pan" | "auto_frame" | "reset";
  label: string;
  ariaLabel: string;
  active: boolean;
  disabled: boolean;
  hitWidthPx: number;
  hitHeightPx: number;
}>;
export type CompactReframeRowPlan = Shell &
  Readonly<{ buttons: readonly CompactReframeButton[] }>;
export type PhoneVideoGestureTwin = Readonly<{
  gestureId: string;
  touchHint: string;
  visibleTwinButtonId: string;
  visibleTwinLabel: string;
  minHitWidthPx: number;
  minHitHeightPx: number;
  keyboardTwin: string;
}>;
export type GestureTwinAuditResult = Readonly<{
  valid: boolean;
  totalGestures: number;
  missingTwinIds: readonly string[];
  subFloorTargetIds: readonly string[];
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
const nonNeg = (v: unknown, k: string) => bnd(v, k, 0, true);
const unit = (v: unknown, k: string) => bnd(v, k, 0, true, 1);
const clamp = (n: number, lo: number, hi: number) =>
  Math.min(hi, Math.max(lo, n));
const r4 = (n: number) => Math.round(n * 1e4) / 1e4;
const reqStr = (v: unknown, k: string, allowEmpty = false, noProto = false) => {
  if (typeof v !== "string") throw new RangeError(k);
  for (let i = 0; i < v.length; i += 1)
    if (v.charCodeAt(i) <= 0x1f || v.charCodeAt(i) === 0x7f)
      throw new RangeError(k);
  const s = v.trim();
  if ((!allowEmpty && !s) || (noProto && PROTO.has(s))) throw new RangeError(k);
  return s;
};

/** Clamps phone half-detent sheet height to preserve the Script line floor. */
export function clampPhoneSheetHeightPx(
  input: ClampPhoneSheetInput,
): ClampPhoneSheetResult {
  const o = assertObj(input, "input");
  const colH = Math.round(nonNeg(o.sheetCollapsedHeightPx ?? 56, "col"));
  const f = bnd(o.sheetHalfHeightFraction ?? 0.42, "f", 0, false, 1);
  const p = {
    requestedSize: oneOf(o.requestedMonitorSize ?? "mini", SIZES, "mon"),
    hasVideo: bool(o.hasVideo, "hasVideo"),
    viewportWidth: pos(o.viewportWidth, "vw"),
    viewportHeight: pos(o.viewportHeight, "vh"),
    sheetDetent: oneOf(o.sheetDetent ?? "half", DETENTS, "detent"),
    caretInScript: bool(o.caretInScript, "caret", false),
    textScale: pos(o.textScale ?? 1, "ts"),
    baseLineHeightPx: pos(o.baseLineHeightPx ?? 24, "lh"),
    headerHeightPx: nonNeg(o.headerHeightPx ?? 48, "hh"),
    controlsHeightPx: nonNeg(o.controlsHeightPx ?? 64, "ch"),
    sheetCollapsedHeightPx: colH,
    sheetHalfHeightFraction: f,
  };
  const vh = p.viewportHeight;
  const rawH = Math.round(vh * p.sheetHalfHeightFraction);
  const monH = p.requestedSize === "off" ? 0 : PHONE_MONITOR_HEIGHTS_PX.mini;
  const reqPx =
    (p.viewportWidth <= 360 || vh <= 600 ? 2 : 4) *
    p.baseLineHeightPx *
    p.textScale;
  const cap = Math.floor(
    vh - p.headerHeightPx - p.controlsHeightPx - monH - reqPx,
  );
  const h = !p.hasVideo
    ? 0
    : p.sheetDetent === "half"
      ? Math.min(rawH, Math.max(colH, cap))
      : p.sheetDetent === "collapsed"
        ? colH
        : Math.max(rawH, Math.round(vh - p.headerHeightPx));
  const clamped = p.hasVideo && p.sheetDetent === "half" && h < rawH;
  const frac = h === 0 ? 1e-9 : Math.min(1, h / vh);
  const m = resolvePhoneMonitorLayout(
    clamped ? { ...p, sheetHalfHeightFraction: frac } : p,
  );
  return {
    visible: p.hasVideo,
    sheetDetent: p.sheetDetent,
    sheetHeightPx: h,
    headerPinnedControls: PIN,
    monitor: m,
    clamped,
    visibleScriptLines: m.visibleScriptLines,
    meetsScriptFloor: m.meetsScriptFloor,
  };
}

function parseCameras(raw: unknown): readonly PhoneAngleCameraInput[] {
  if (!Array.isArray(raw)) throw new RangeError("cameras");
  const seen = new Set<string>();
  return raw.map((item, i) => {
    const c = assertObj(item, `c[${i}]`);
    const id = reqStr(c.cameraId, "id", false, true);
    if (seen.has(id)) throw new RangeError(id);
    seen.add(id);
    return {
      cameraId: id,
      label: reqStr(c.label, "lbl"),
      speakerName:
        c.speakerName === undefined ? undefined : reqStr(c.speakerName, "spk"),
      hasFaceThumbnail: bool(c.hasFaceThumbnail, "face"),
      synced: bool(c.synced, "sync"),
      active: bool(c.active, "act"),
    };
  });
}

/** Plans the phone angle-switcher tile grid enforcing >= 56x44 px tiles. */
export function planPhoneAngleSheet(
  input: PlanPhoneAngleSheetInput,
): PhoneAngleSheetPlan {
  const o = assertObj(input, "input");
  const cams = parseCameras(o.cameras);
  const pad = nonNeg(o.sheetPaddingPx ?? 16, "pad");
  const gap = nonNeg(o.tileGapPx ?? 8, "gap");
  const incLay = bool(o.includeLayoutTiles, "incLay", true);
  const sheet = clampPhoneSheetHeightPx(input);
  const total = cams.length + (incLay ? 2 : 0);
  let tiles: PhoneAngleTile[] = [];
  let cols = 0;
  if (sheet.visible && total > 0) {
    const vw = pos(o.viewportWidth, "vw");
    const ts = pos(o.textScale ?? 1, "ts");
    const innerW = Math.max(W0, vw - 2 * pad);
    const colsFor = (cw: number) =>
      innerW < cw ? 1 : 1 + Math.floor((innerW - cw) / (cw + gap));
    cols = clamp(
      Math.min(colsFor(W0), colsFor(ts >= 1.5 ? 104 : vw <= 360 ? 84 : 72)),
      1,
      total,
    );
    const b = {
      cameraId: null,
      layout: null,
      speakerName: null,
      hasFaceThumbnail: false,
      synced: true,
      active: false,
      disabled: false,
      tileWidthPx: Math.max(W0, Math.floor((innerW - gap * (cols - 1)) / cols)),
      tileHeightPx: Math.max(H0, Math.round(H0 * clamp(ts, 1, 1.5))),
      overlayRowCount: PHONE_MAX_OVERLAY_ROWS,
    };
    const mk = (
      x: Pick<PhoneAngleTile, "tileId" | "kind" | "label" | "ariaLabel"> &
        Partial<PhoneAngleTile>,
    ): PhoneAngleTile => ({ ...b, ...x });
    tiles = cams.map((c) =>
      mk({
        tileId: `camera:${c.cameraId}`,
        kind: "camera",
        cameraId: c.cameraId,
        label: c.label,
        speakerName: c.speakerName ?? null,
        ariaLabel: `${c.label} camera${!c.synced ? ", syncing" : c.active ? ", active" : ""}`,
        hasFaceThumbnail: c.hasFaceThumbnail,
        synced: c.synced,
        active: c.active,
        disabled: !c.synced,
      }),
    );
    if (incLay) {
      const lay = (k: AngleSheetLayoutKind, n: string, a: string) => ({
        ...b,
        tileId: `layout:${k}`,
        kind: "layout" as const,
        layout: k,
        label: n,
        ariaLabel: a,
      });
      tiles.push(
        lay("wide", "Wide", "Wide shot layout"),
        lay("grid", "Grid", "Grid layout"),
      );
    }
  }
  return {
    visible: sheet.visible,
    sheet,
    tiles,
    columns: cols,
    overlayRowCount: sheet.visible ? PHONE_MAX_OVERLAY_ROWS : 0,
    headerPinnedControls: PIN,
    meetsAllTapFloors: tiles.every(
      (t) => t.tileWidthPx >= W0 && t.tileHeightPx >= H0,
    ),
  };
}

function parseReframeState(v: unknown, strict: boolean): CompactReframeState {
  const o = assertObj(v, "state");
  const g = (k: keyof CompactReframeState, fb: unknown): unknown =>
    strict ? o[k] : (o[k] ?? fb);
  const base = {
    aspectRatio: oneOf(g("aspectRatio", "16:9"), RATIOS, "ratio"),
    focalX: unit(g("focalX", 0.5), "fx"),
    focalY: unit(g("focalY", 0.5), "fy"),
    zoom: bnd(g("zoom", 1.0), "zoom", 1, true, 4),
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

/** Hydrates compact phone reframe state from persisted `camera.framing_default`. */
export function hydrateCompactReframeFromCamera(
  camera: VideoCameraResponse | null | undefined,
): CompactReframeState {
  const saved = resolveSavedCameraFraming(camera);
  if (!saved) {
    return createCompactReframeState();
  }
  return createCompactReframeState({
    aspectRatio: saved.aspect,
    focalX: saved.framing.cx,
    focalY: saved.framing.cy,
    zoom: saved.framing.zoom,
    autoFramed: false,
  });
}

const isReframeDirty = (n: Omit<CompactReframeState, "isDirty">) =>
  n.aspectRatio !== "16:9" ||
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
  if (t === "set_aspect")
    return done({ aspectRatio: oneOf(act.aspectRatio, RATIOS, "ratio") });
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

/** Plans single-row compact phone reframe controls (>= 44x44 px hit targets). */
export function planCompactReframeRow(
  input: CompactReframeRowInput,
): CompactReframeRowPlan {
  const o = assertObj(input, "input");
  const s = parseReframeState(o.state, true);
  const hasVideo = bool(o.hasVideo, "hasVideo");
  if (o.viewportWidth !== undefined) pos(o.viewportWidth, "vw");
  const buttons: CompactReframeButton[] = [];
  if (hasVideo) {
    const add = (
      id: string,
      kind: CompactReframeButton["kind"],
      label: string,
      disabled = false,
      w = T,
      active = false,
    ) =>
      buttons.push({
        id,
        kind,
        label,
        ariaLabel: kind === "aspect" ? `Aspect ${label}` : label,
        active,
        disabled,
        hitWidthPx: Math.max(T, w),
        hitHeightPx: T,
      });
    for (const r of RATIOS)
      add(`aspect:${r}`, "aspect", r, false, 48, s.aspectRatio === r);
    add("zoom_out", "zoom", "Zoom out", s.zoom <= 1);
    add("zoom_in", "zoom", "Zoom in", s.zoom >= 4);
    const fl = [s.focalX <= 0, s.focalX >= 1, s.focalY <= 0, s.focalY >= 1];
    const lb = ["Left", "Right", "Up", "Down"];
    for (let i = 0; i < 4; i += 1)
      add(`pan_${PAN_DIRS[i] ?? "left"}`, "pan", lb[i] ?? "", fl[i]);
    add("auto_frame", "auto_frame", "Auto-frame", false, 72, s.autoFramed);
    add("reset", "reset", "Reset", !s.isDirty, 56);
  }
  return {
    visible: hasVideo,
    overlayRowCount: hasVideo ? 1 : 0,
    headerPinnedControls: PIN,
    buttons,
    meetsAllTapFloors: buttons.every(
      (x) => x.hitWidthPx >= T && x.hitHeightPx >= T,
    ),
  };
}

export const PHONE_VIDEO_TOUCH_GESTURES: readonly PhoneVideoGestureTwin[] = (
  [
    ["pinch_reframe_zoom", "Pinch", "zoom_in", "Zoom", "+/-"],
    ["drag_reframe_pan", "Drag", "pan_nudge", "Pan", "Arrows"],
    ["swipe_angle_sheet_detent", "Swipe", "angle_sheet_toggle", "Angles", "A"],
    ["tap_monitor_size_toggle", "Tap", "monitor_size_toggle", "Monitor", "M"],
    ["long_press_shot_pin", "Hold", "shot_pin_tile", "Pin shot", "P", W0],
  ] as const
).map((r) => ({
  gestureId: r[0],
  touchHint: r[1],
  visibleTwinButtonId: r[2],
  visibleTwinLabel: r[3],
  minHitWidthPx: r[5] ?? T,
  minHitHeightPx: T,
  keyboardTwin: r[4],
}));

/** Verifies every phone touch gesture has a unique visible button twin >= 44x44 px. */
export function verifyPhoneVideoGestureTwins(
  gestures: readonly PhoneVideoGestureTwin[] = PHONE_VIDEO_TOUCH_GESTURES,
): GestureTwinAuditResult {
  if (!Array.isArray(gestures)) throw new RangeError("gestures");
  const seen = new Set<string>();
  const miss: string[] = [];
  const sub: string[] = [];
  let dup = false;
  const mark = (k: string) => {
    dup = dup || seen.has(k);
    seen.add(k);
  };
  for (const item of gestures) {
    const row = assertObj(item, "gesture");
    const gid = reqStr(row.gestureId, "gid", false, true);
    reqStr(row.touchHint, "hint");
    const tid = reqStr(row.visibleTwinButtonId, "tid", true, true);
    const lbl = reqStr(row.visibleTwinLabel, "lbl", true);
    const key = reqStr(row.keyboardTwin, "key", true);
    mark(`g:${gid}`);
    if (!tid || !lbl || !key) miss.push(gid);
    else mark(`t:${tid}`);
    if (pos(row.minHitWidthPx, "w") < T || pos(row.minHitHeightPx, "h") < T)
      sub.push(gid);
  }
  return {
    valid: gestures.length > 0 && !dup && !miss.length && !sub.length,
    totalGestures: gestures.length,
    missingTwinIds: miss,
    subFloorTargetIds: sub,
  };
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
