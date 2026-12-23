/**
 * Pure view models for VID-09 multi-camera Program UI (`#6139`):
 * first-run "Direct the show" card, Desktop angle strip, Program toolbar,
 * and Inspector "Shot" view model. Zero DOM/window/storage dependencies.
 */

import type {
  ProgramCameraView,
  ProgramShotView,
  ProgramView,
} from "../types/project.generated";
import {
  gridLabel,
  gridOf,
  gridSize,
  gridsFor,
  isGrid,
  PROGRAM_GRIDS,
} from "./programGrids";
import type { ProgramMode, ProgramPick } from "./programPayloads";
import {
  buildDirectorReviewQueue,
  explainShotAngle,
  inGridCycle,
  nextGridLayout,
  type ProgramGridLayout,
  type ProgramSwitchState,
  shotReason,
} from "./programSwitchState";

export type { ProgramMode };
export const PROGRAM_MODES = [
  "auto",
  "manual",
] as const satisfies readonly ProgramMode[];
type ProgramInput = Pick<ProgramView, "mode" | "cameras" | "shots">;
export const PROGRAM_LAYOUTS = ["single", "wide", ...PROGRAM_GRIDS] as const;
export type ProgramLayout = (typeof PROGRAM_LAYOUTS)[number];
export type DirectShowHiddenReason =
  | "audio_only"
  | "no_cameras"
  | "single_camera_only"
  | "waiting_for_sync"
  | "directing"
  | "already_directed"
  | "dismissed";
const LOCK_SOURCES = ["pin", "reviewed", "comment"] as const;
export type ShotLockSource = (typeof LOCK_SOURCES)[number];
export type ShotInspectorExtras = {
  readonly commentCount?: number;
  readonly overlayCount?: number;
  readonly cutLeadMs?: number;
  readonly speakerName?: string | null;
};

const fail = (m: string): never => {
  throw new RangeError(m);
};
function oneOf<T extends string>(v: unknown, list: readonly T[], n: string): T {
  for (const item of list) if (v === item) return item;
  return fail(`invalid ${n} (${String(v)})`);
}
function optOneOf<T extends string>(v: unknown, list: readonly T[], n: string) {
  return v === undefined || v === null ? null : oneOf(v, list, n);
}
const reqBool = (v: unknown, n: string) =>
  typeof v === "boolean" ? v : fail(`${n} bool`);
const reqNonNeg = (v: unknown, n: string, int = false) =>
  typeof v === "number" &&
  Number.isFinite(v) &&
  v >= 0 &&
  (!int || Number.isInteger(v))
    ? v
    : fail(`${n} range`);
const optInt = (v: unknown, n: string) =>
  v === undefined ? 0 : reqNonNeg(v, n, true);
const reqStr = (v: unknown, n: string) =>
  typeof v === "string" && v.trim().length > 0 ? v : fail(`${n} str`);
const optStr = (v: unknown, n: string) =>
  v === undefined || v === null
    ? null
    : typeof v === "string"
      ? v.trim() || null
      : fail(`${n} str`);
function reqObj<T extends object = Record<string, unknown>>(
  v: unknown,
  n: string,
): T {
  if (v === null || typeof v !== "object" || Array.isArray(v))
    return fail(`${n} obj`);
  return v as T;
}

function validateCameras(cameras: unknown): readonly ProgramCameraView[] {
  if (!Array.isArray(cameras)) return fail("cameras array");
  const seen = new Set<string>();
  return cameras.map((raw, i) => {
    const p = `cameras[${String(i)}]`;
    const c = reqObj<ProgramCameraView>(raw, p);
    if (typeof c.id !== "string" || c.id.length === 0) fail(`${p}.id str`);
    if (seen.has(c.id)) fail(`duplicate camera id (${c.id})`);
    seen.add(c.id);
    if (typeof c.label !== "string") fail(`${p}.label str`);
    reqBool(c.synced, `${p}.synced`);
    reqBool(c.wide, `${p}.wide`);
    return c;
  });
}

function validatePick(raw: unknown): ProgramPick {
  const p = reqObj<Record<string, unknown>>(raw, "pin.pick");
  if (typeof p.cam !== "string" || p.cam.length === 0) fail("pin.cam str");
  if (!Array.isArray(p.also)) return fail("pin.also array");
  return { cam: p.cam as string, also: p.also as readonly string[] };
}

function validateSwitchState(state: unknown): ProgramSwitchState {
  const s = reqObj<ProgramSwitchState>(state, "switchState");
  const hasVideo = reqBool(s.hasVideo, "switchState.hasVideo");
  const isPlaying = reqBool(s.isPlaying, "switchState.isPlaying");
  const activeGridLayout =
    s.activeGridLayout === null
      ? null
      : oneOf(s.activeGridLayout, PROGRAM_GRIDS, "gridLayout");
  const pIdx =
    s.previewCameraIndex === null
      ? null
      : reqNonNeg(s.previewCameraIndex, "preview", true);
  let activeLivePin: ProgramSwitchState["activeLivePin"] = null;
  if (s.activeLivePin !== null) {
    const pin = reqObj<Record<string, unknown>>(s.activeLivePin, "livePin");
    activeLivePin = {
      kind: oneOf(pin.kind, ["camera", "wide", "grid"], "livePin.kind"),
      pick: validatePick(pin.pick),
      startedAtSec: reqNonNeg(pin.startedAtSec, "sec"),
    };
  }
  return {
    hasVideo,
    isPlaying,
    activeLivePin,
    previewCameraIndex: pIdx,
    activeGridLayout,
  };
}

export function buildDirectTheShowCard(input: {
  readonly hasVideo: boolean;
  readonly program: ProgramInput;
  readonly cardDismissed: boolean;
}) {
  reqObj(input, "input");
  const hasVideo = reqBool(input.hasVideo, "hasVideo");
  const cameras = validateCameras(input.program.cameras);
  const cardDismissed = reqBool(input.cardDismissed, "cardDismissed");
  const mode = oneOf(input.program.mode, PROGRAM_MODES, "programMode");
  const shotCount = reqNonNeg(input.program.shots.length, "shots", true);
  const syncedRaw = cameras.filter((c) => c.synced).length;
  const syncedCameraCount = hasVideo ? syncedRaw : 0;
  const unsyncedCount = hasVideo ? cameras.length - syncedRaw : 0;
  const hiddenReason: DirectShowHiddenReason | null = !hasVideo
    ? "audio_only"
    : cameras.length === 0
      ? "no_cameras"
      : cameras.length < 2
        ? "single_camera_only"
        : syncedCameraCount < 2
          ? "waiting_for_sync"
          : mode === "auto"
            ? "directing"
            : shotCount > 0
              ? "already_directed"
              : cardDismissed
                ? "dismissed"
                : null;
  const wait = `Waiting for ${String(unsyncedCount)} camera${unsyncedCount === 1 ? "" : "s"} to finish syncing.`;
  const summary =
    hiddenReason === null
      ? `Automatically switch ${String(syncedCameraCount)} synced cameras by active speaker, then review any cut.`
      : hiddenReason === "waiting_for_sync"
        ? wait
        : "";
  return {
    visible: hiddenReason === null,
    title: "Direct the show" as const,
    ctaLabel: "Direct the show" as const,
    secondaryLabel: "Keep manual" as const,
    summary,
    syncedCameraCount,
    unsyncedCount,
    hiddenReason,
  };
}

export const syncedCameraCount = (
  view: Pick<ProgramView, "cameras"> | null | undefined,
): number => view?.cameras.filter((c) => c.synced).length ?? 0;

export const hasUnreviewed = (
  view: Pick<ProgramView, "shots"> | null | undefined,
): boolean =>
  view?.shots.some((s) => s.source === "auto" && !s.reviewed) ?? false;

export const canDirect = (
  view: Pick<ProgramView, "cameras" | "mode"> | null | undefined,
): boolean =>
  view != null && view.mode === "manual" && syncedCameraCount(view) >= 2;

/** Nothing cut yet: the time to offer the director as a card. */
export const isFirstRun = (
  view: Pick<ProgramView, "cameras" | "shots" | "mode"> | null | undefined,
): boolean => canDirect(view) && view?.shots.length === 0;

export const programShown = (
  view: Pick<ProgramView, "cameras" | "shots"> | null | undefined,
): view is Pick<ProgramView, "cameras" | "shots"> =>
  view != null && (syncedCameraCount(view) >= 2 || view.shots.length > 0);

const camName = (cam: ProgramCameraView, idx: number) =>
  cam.label.trim() || `Camera ${String(idx + 1)}`;

function toCameraTile(
  cam: ProgramCameraView,
  idx: number,
  live: ProgramSwitchState["activeLivePin"],
  eff: ProgramLayout | null,
  activeId: string | null,
  previewIdx: number | null,
) {
  const hint = idx < 9 ? String(idx + 1) : null;
  const pinned =
    live !== null && live.kind === "camera" && live.pick.cam === cam.id;
  const name = camName(cam, idx);
  const previewing = previewIdx === idx;
  const active =
    pinned || (!live && (!eff || eff === "single") && activeId === cam.id);
  const tag = !cam.synced
    ? "Unsynced"
    : pinned
      ? "Live pinned"
      : previewing
        ? "Previewing"
        : active
          ? "Active"
          : null;
  return {
    id: cam.id,
    tileKind: "camera" as "camera" | "wide" | "grid",
    label: name,
    hotkeyHint: hint,
    cameraId: cam.id as string | null,
    cameraIndex: idx as number | null,
    synced: cam.synced,
    disabled: !cam.synced,
    statusLabel: (cam.synced ? null : "Unsynced") as string | null,
    isActive: active,
    isLivePinned: pinned,
    isPreviewing: previewing,
    gridLayout: null as ProgramGridLayout | null,
    /** The one grid this button shows, past those that G steps through. */
    ownGrid: null as ProgramGridLayout | null,
    ariaLabel: [name, hint && `Shortcut ${hint}`, tag]
      .filter(Boolean)
      .join(", "),
  };
}
export type AngleStripItem = ReturnType<typeof toCameraTile>;

function toLayoutTile(
  k: "wide" | "grid" | ProgramGridLayout,
  isActive: boolean,
  isLivePinned: boolean,
  gridLayout: ProgramGridLayout | null,
): AngleStripItem {
  const ownGrid = isGrid(k) ? k : null;
  const label = ownGrid ? gridLabel(ownGrid) : k === "wide" ? "Wide" : "Grid";
  const hotkeyHint = ownGrid ? null : k === "wide" ? "W" : "G";
  const aria = [
    `${label} layout`,
    hotkeyHint && `Shortcut ${hotkeyHint}`,
    isLivePinned ? "Live pinned" : isActive ? "Active" : null,
  ];
  return {
    id: `layout:${k}`,
    tileKind: k === "wide" ? "wide" : "grid",
    label,
    hotkeyHint,
    cameraId: null,
    cameraIndex: null,
    synced: true,
    disabled: false,
    statusLabel: null,
    isActive,
    isLivePinned,
    isPreviewing: false,
    gridLayout,
    ownGrid,
    ariaLabel: aria.filter(Boolean).join(", "),
  };
}

export function buildAngleStripItems(input: {
  readonly hasVideo: boolean;
  readonly cameras: readonly ProgramCameraView[];
  readonly switchState: ProgramSwitchState;
  readonly activeCameraId?: string | null;
  readonly activeLayout?: ProgramLayout | null;
  readonly includeLayoutTiles?: boolean;
}) {
  reqObj(input, "input");
  const hasVideo = reqBool(input.hasVideo, "hasVideo");
  const cameras = validateCameras(input.cameras);
  const state = validateSwitchState(input.switchState);
  const activeId = optStr(input.activeCameraId, "activeCameraId");
  const activeLayout = optOneOf(input.activeLayout, PROGRAM_LAYOUTS, "layout");
  const withLayouts =
    input.includeLayoutTiles === undefined
      ? true
      : reqBool(input.includeLayoutTiles, "tiles");
  if (!hasVideo || cameras.length === 0) {
    return {
      visible: false,
      items: [] as readonly AngleStripItem[],
      syncedCount: 0,
      unsyncedCount: 0,
    };
  }
  const live = state.activeLivePin;
  const liveGrid =
    live?.kind === "grid" ? gridOf(live.pick.also.length + 1) : null;
  const liveWide = live?.kind === "wide";
  const eff: ProgramLayout | null = live
    ? (liveGrid ?? (liveWide ? "wide" : "single"))
    : activeLayout;
  const syncedCount = cameras.filter((c) => c.synced).length;
  const items = cameras.map((cam, i) =>
    toCameraTile(cam, i, live, eff, activeId, state.previewCameraIndex),
  );
  if (withLayouts) {
    const shown = isGrid(eff) ? eff : null;
    const cycled = shown !== null && inGridCycle(shown) ? shown : null;
    items.push(
      toLayoutTile("wide", eff === "wide", liveWide, null),
      toLayoutTile(
        "grid",
        cycled !== null,
        cycled !== null && cycled === liveGrid,
        cycled ??
          nextGridLayout(cameras, state.activeGridLayout) ??
          "split_2up",
      ),
      ...gridsFor(Math.max(syncedCount, shown ? gridSize(shown) : 0))
        .filter((grid) => !inGridCycle(grid))
        .map((grid) =>
          toLayoutTile(grid, grid === shown, grid === liveGrid, grid),
        ),
    );
  }
  return {
    visible: true,
    items,
    syncedCount,
    unsyncedCount: cameras.length - syncedCount,
  };
}

const MODE_COPY = [
  "auto|Auto director|Switches cameras automatically by active speaker, then queues switches to review.",
  "manual|Manual|Only uses the camera angles and layouts you choose.",
].map((r) => r.split("|") as [ProgramMode, string, string]);
export type ProgramModeOption = {
  readonly mode: ProgramMode;
  readonly label: string;
  readonly description: string;
  readonly selected: boolean;
};

export function buildProgramToolbarState(input: {
  readonly hasVideo: boolean;
  readonly program: ProgramInput;
  readonly switchState: ProgramSwitchState;
  readonly currentReviewShotId?: string | null;
}) {
  reqObj(input, "input");
  const hasVideo = reqBool(input.hasVideo, "hasVideo");
  const programMode = oneOf(input.program.mode, PROGRAM_MODES, "programMode");
  const cameras = validateCameras(input.program.cameras);
  const state = validateSwitchState(input.switchState);
  const curId = input.currentReviewShotId;
  if (curId !== undefined && curId !== null && typeof curId !== "string")
    fail("invalid currentReviewShotId");
  const reviewQueue = buildDirectorReviewQueue(input.program.shots, curId);
  if (!hasVideo || cameras.length === 0) {
    return {
      visible: false,
      programMode,
      modeOptions: [] as readonly ProgramModeOption[],
      reviewQueue: null,
      livePinBanner: null,
      previewBanner: null,
    };
  }
  const modeOptions: ProgramModeOption[] = MODE_COPY.map(
    ([mode, label, description]) => ({
      mode,
      label,
      description,
      selected: mode === programMode,
    }),
  );
  const idx = state.previewCameraIndex;
  return {
    visible: true,
    programMode,
    modeOptions,
    reviewQueue,
    livePinBanner: state.activeLivePin ? "Live pin active · Esc to end" : null,
    previewBanner:
      idx === null
        ? null
        : `Previewing ${cameras[idx] ? camName(cameras[idx], idx) : `Camera ${String(idx + 1)}`} · Esc to return`,
  };
}

const pairMap = (s: string) =>
  new Map(s.split(",").map((p) => p.split(":") as [string, string]));
const LOCK_LABELS = pairMap(
  "pin:Locked by pin,comment:Locked by comment,reviewed:Locked by review",
);
const BASE_INSPECTOR = {
  hasShot: false,
  heading: "Shot" as const,
  whyHeading: "Why this angle" as const,
  shotId: null as string | null,
  source: null as "auto" | "pinned" | null,
  cameraId: null as string | null,
  cameraLabel: null as string | null,
  layout: null as ProgramLayout | null,
  speakerName: null as string | null,
  detail: "",
  lockBadge: null as string | null,
  reasonCode: null as ReturnType<typeof explainShotAngle>["reasonCode"] | null,
  durationSec: 0,
  durationLabel: "0.0 s",
  lockedBy: null as ShotLockSource | null,
  lockStatus: null as string | null,
  pinned: false,
  reviewed: false,
  canPin: false,
  canUnpin: false,
  canMarkReviewed: false,
  commentCount: 0,
  overlayCount: 0,
};

export const layoutOf = (count: number): ProgramLayout | null =>
  count === 1 ? "single" : gridOf(count);

export function buildShotInspectorModel(input: {
  readonly hasVideo: boolean;
  readonly cameras: readonly ProgramCameraView[];
  readonly shot: ProgramShotView | null;
  readonly extras?: ShotInspectorExtras;
}) {
  reqObj(input, "input");
  const hasVideo = reqBool(input.hasVideo, "hasVideo");
  const cameras = validateCameras(input.cameras);
  if (!hasVideo || cameras.length === 0) {
    return {
      ...BASE_INSPECTOR,
      visible: false,
      title: "",
      explanation: "",
      overlayPlaceholderVisible: false,
    };
  }
  if (input.shot === null) {
    return {
      ...BASE_INSPECTOR,
      visible: true,
      title: "No shot at the playhead",
      explanation: "Move the playhead onto a shot to inspect its angle choice.",
      overlayPlaceholderVisible: true,
    };
  }
  const shot = reqObj<ProgramShotView>(input.shot, "shot");
  const extras = input.extras ?? {};
  const shotId = reqStr(shot.id, "shot.id");
  const durationSec = reqNonNeg(shot.end - shot.start, "shot.duration");
  const source = oneOf(shot.source, ["auto", "pinned"] as const, "source");
  const lockedBy = optOneOf(shot.locked_by, LOCK_SOURCES, "lockedBy");
  const layout = layoutOf(shot.layout);
  const camIdx = cameras.findIndex((c) => c.id === shot.cam);
  const camLabel = cameras[camIdx] ? camName(cameras[camIdx], camIdx) : null;
  const cameraLabel =
    layout === "split_2up"
      ? "2-up split"
      : isGrid(layout)
        ? `${gridLabel(layout)} grid`
        : camLabel;
  const speakerName = optStr(extras.speakerName, "speakerName");
  const exp = explainShotAngle(shotReason(shot), {
    ...(speakerName ? { speakerName } : {}),
    ...(cameraLabel ? { cameraLabel } : {}),
    ...(extras.cutLeadMs !== undefined ? { cutLeadMs: extras.cutLeadMs } : {}),
    lockedBy,
  });
  return {
    ...BASE_INSPECTOR,
    ...exp,
    visible: true,
    hasShot: true,
    shotId,
    source,
    cameraId: shot.cam,
    layout,
    cameraLabel,
    speakerName,
    durationSec,
    durationLabel: `${durationSec.toFixed(1)} s`,
    lockedBy,
    lockStatus: lockedBy ? (LOCK_LABELS.get(lockedBy) ?? null) : null,
    pinned: source === "pinned",
    reviewed: shot.reviewed,
    canPin: source !== "pinned",
    canUnpin: source === "pinned",
    canMarkReviewed: source === "auto" && !shot.reviewed,
    commentCount: optInt(extras.commentCount, "comments"),
    overlayCount: optInt(extras.overlayCount, "overlays"),
    overlayPlaceholderVisible: true,
  };
}
export type ShotInspectorModel = ReturnType<typeof buildShotInspectorModel>;
