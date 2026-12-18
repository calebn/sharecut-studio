/**
 * Pure view models for VID-09 multi-camera Program UI (`#6139`):
 * first-run "Direct the show" card, Desktop angle strip, Program toolbar,
 * and Inspector "Shot" view model. Zero DOM/window/storage dependencies.
 */

import {
  buildDirectorReviewQueue,
  type DirectorReviewShotInput,
  explainShotAngle,
  PROGRAM_GRID_CYCLE,
  type ProgramGridLayout,
  type ProgramPinTarget,
  type ProgramSwitchState,
} from "./programSwitchState";

export const PROGRAM_MODES = ["auto_director", "assisted", "manual"] as const;
export type ProgramMode = (typeof PROGRAM_MODES)[number];
export const PROGRAM_LAYOUTS = [
  "single",
  "wide",
  ...PROGRAM_GRID_CYCLE,
] as const;
export type ProgramLayout = (typeof PROGRAM_LAYOUTS)[number];
export type ProgramCameraDescriptor = {
  readonly cameraId: string;
  readonly label: string;
  readonly synced: boolean;
  readonly speakerName?: string;
};
export type DirectShowHiddenReason =
  | "audio_only"
  | "no_cameras"
  | "single_camera_only"
  | "waiting_for_sync"
  | "manual_mode"
  | "already_directed"
  | "dismissed";
const LOCK_SOURCES = ["pin", "reviewed", "comment"] as const;
export type ShotLockSource = (typeof LOCK_SOURCES)[number];
export type ShotInspectorInputData = {
  readonly shotId: string;
  readonly startSec: number;
  readonly endSec: number;
  readonly origin: "auto" | "pinned";
  readonly kind: "camera" | "hold" | "no_camera";
  readonly cameraId?: string | null;
  readonly layout?: ProgramLayout | null;
  readonly reason: string;
  readonly pinned: boolean;
  readonly reviewed: boolean;
  readonly commentCount?: number;
  readonly cutLeadMs?: number;
  readonly overlayCount?: number;
  readonly speakerName?: string | null;
  readonly lockedBy?: ShotLockSource | null;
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
function reqObj<T extends Record<string, unknown>>(v: unknown, n: string): T {
  if (v === null || typeof v !== "object" || Array.isArray(v))
    return fail(`${n} obj`);
  return v as T;
}

function validateCameras(cameras: unknown): readonly ProgramCameraDescriptor[] {
  if (!Array.isArray(cameras)) return fail("cameras array");
  const seen = new Set<string>();
  return cameras.map((raw, i) => {
    const p = `cameras[${String(i)}]`;
    const c = reqObj<ProgramCameraDescriptor>(raw, p);
    const cameraId = reqStr(c.cameraId, `${p}.cameraId`);
    if (seen.has(cameraId)) fail(`duplicate cameraId (${cameraId})`);
    seen.add(cameraId);
    const label = reqStr(c.label, `${p}.label`);
    const synced = reqBool(c.synced, `${p}.synced`);
    const speakerName = optStr(c.speakerName, `${p}.speakerName`);
    return speakerName
      ? { cameraId, label, synced, speakerName }
      : { cameraId, label, synced };
  });
}

function validatePinTarget(raw: unknown): ProgramPinTarget {
  const t = reqObj<Record<string, unknown>>(raw, "pin.target");
  const kind = oneOf(t.kind, ["camera", "wide", "grid"] as const, "pin.kind");
  if (kind === "wide") return { kind };
  if (kind === "grid")
    return { kind, layout: oneOf(t.layout, PROGRAM_GRID_CYCLE, "pin.layout") };
  const idx = reqNonNeg(t.cameraIndex, "pin.cameraIndex", true);
  const cid = t.cameraId === undefined ? undefined : reqStr(t.cameraId, "id");
  return cid !== undefined
    ? { kind, cameraIndex: idx, cameraId: cid }
    : { kind, cameraIndex: idx };
}

function validateSwitchState(state: unknown): ProgramSwitchState {
  const s = reqObj<ProgramSwitchState>(state, "switchState");
  const hasVideo = reqBool(s.hasVideo, "switchState.hasVideo");
  const isPlaying = reqBool(s.isPlaying, "switchState.isPlaying");
  const activeGridLayout = oneOf(
    s.activeGridLayout,
    PROGRAM_GRID_CYCLE,
    "gridLayout",
  );
  const pIdx =
    s.previewCameraIndex === null
      ? null
      : reqNonNeg(s.previewCameraIndex, "preview", true);
  let activeLivePin: ProgramSwitchState["activeLivePin"] = null;
  if (s.activeLivePin !== null) {
    const pin = reqObj<Record<string, unknown>>(s.activeLivePin, "livePin");
    activeLivePin = {
      target: validatePinTarget(pin.target),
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
  readonly cameras: readonly ProgramCameraDescriptor[];
  readonly directorHasRun: boolean;
  readonly cardDismissed: boolean;
  readonly programMode: ProgramMode;
}) {
  reqObj(input, "input");
  const hasVideo = reqBool(input.hasVideo, "hasVideo");
  const cameras = validateCameras(input.cameras);
  const directorHasRun = reqBool(input.directorHasRun, "directorHasRun");
  const cardDismissed = reqBool(input.cardDismissed, "cardDismissed");
  const mode = oneOf(input.programMode, PROGRAM_MODES, "programMode");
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
          : mode === "manual"
            ? "manual_mode"
            : directorHasRun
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

const isGrid = (l: ProgramLayout | null): l is ProgramGridLayout =>
  l === "split_2up" || l === "grid_3up" || l === "grid_4up";

function toCameraTile(
  cam: ProgramCameraDescriptor,
  idx: number,
  live: ProgramPinTarget | null,
  eff: ProgramLayout | null,
  activeId: string | null,
  previewIdx: number | null,
) {
  const hint = idx < 9 ? String(idx + 1) : null;
  const pinned =
    live?.kind === "camera" &&
    (live.cameraId ? live.cameraId === cam.cameraId : live.cameraIndex === idx);
  const previewing = previewIdx === idx;
  const active =
    pinned ||
    (!live && (!eff || eff === "single") && activeId === cam.cameraId);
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
    id: cam.cameraId,
    tileKind: "camera" as "camera" | "wide" | "grid",
    label: cam.label,
    hotkeyHint: hint,
    cameraId: cam.cameraId as string | null,
    cameraIndex: idx as number | null,
    speakerName: (cam.speakerName ?? null) as string | null,
    synced: cam.synced,
    disabled: !cam.synced,
    statusLabel: (cam.synced ? null : "Unsynced") as string | null,
    isActive: active,
    isLivePinned: pinned,
    isPreviewing: previewing,
    gridLayout: null as ProgramGridLayout | null,
    ariaLabel: [
      cam.label,
      cam.speakerName ?? null,
      hint && `Shortcut ${hint}`,
      tag,
    ]
      .filter(Boolean)
      .join(", "),
  };
}
export type AngleStripItem = ReturnType<typeof toCameraTile>;

function toLayoutTile(
  k: "wide" | "grid",
  isActive: boolean,
  isLivePinned: boolean,
  gridLayout: ProgramGridLayout | null,
): AngleStripItem {
  const label = k === "wide" ? "Wide" : "Grid";
  const hotkeyHint = k === "wide" ? "W" : "G";
  const aria = [
    `${label} layout`,
    `Shortcut ${hotkeyHint}`,
    isLivePinned ? "Live pinned" : isActive ? "Active" : null,
  ];
  return {
    id: `layout:${k}`,
    tileKind: k,
    label,
    hotkeyHint,
    cameraId: null,
    cameraIndex: null,
    speakerName: null,
    synced: true,
    disabled: false,
    statusLabel: null,
    isActive,
    isLivePinned,
    isPreviewing: false,
    gridLayout,
    ariaLabel: aria.filter(Boolean).join(", "),
  };
}

export function buildAngleStripItems(input: {
  readonly hasVideo: boolean;
  readonly cameras: readonly ProgramCameraDescriptor[];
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
  const live = state.activeLivePin?.target ?? null;
  const eff: ProgramLayout | null = live
    ? live.kind === "camera"
      ? "single"
      : live.kind === "wide"
        ? "wide"
        : live.layout
    : activeLayout;
  const syncedCount = cameras.filter((c) => c.synced).length;
  const items = cameras.map((cam, i) =>
    toCameraTile(cam, i, live, eff, activeId, state.previewCameraIndex),
  );
  if (withLayouts) {
    const grid =
      live?.kind === "grid"
        ? live.layout
        : isGrid(eff)
          ? eff
          : state.activeGridLayout;
    const wPin = live?.kind === "wide";
    const gPin = live?.kind === "grid";
    items.push(
      toLayoutTile("wide", wPin || eff === "wide", wPin, null),
      toLayoutTile("grid", gPin || isGrid(eff), gPin, grid),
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
  "auto_director|Auto director|Switches cameras automatically by active speaker, then queues switches to review.",
  "assisted|Assisted|Suggests camera cuts while you pin or adjust shots.",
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
  readonly programMode: ProgramMode;
  readonly cameras: readonly ProgramCameraDescriptor[];
  readonly switchState: ProgramSwitchState;
  readonly shots: readonly DirectorReviewShotInput[];
  readonly currentReviewShotId?: string | null;
}) {
  reqObj(input, "input");
  const hasVideo = reqBool(input.hasVideo, "hasVideo");
  const programMode = oneOf(input.programMode, PROGRAM_MODES, "programMode");
  const cameras = validateCameras(input.cameras);
  const state = validateSwitchState(input.switchState);
  const curId = input.currentReviewShotId;
  if (curId !== undefined && curId !== null && typeof curId !== "string")
    fail("invalid currentReviewShotId");
  const reviewQueue = buildDirectorReviewQueue(input.shots, curId);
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
        : `Previewing ${cameras[idx]?.label ?? `Camera ${String(idx + 1)}`} · Esc to return`,
  };
}

const pairMap = (s: string) =>
  new Map(s.split(",").map((p) => p.split(":") as [string, string]));
const LAYOUT_LABELS = pairMap(
  "single:Single camera,wide:Wide,split_2up:2-up split,grid_3up:3-up grid,grid_4up:4-up grid",
);
const LOCK_LABELS = pairMap(
  "pin:Locked by pin,comment:Locked by comment,reviewed:Locked by review",
);
const BASE_INSPECTOR = {
  hasShot: false,
  heading: "Shot" as const,
  whyHeading: "Why this angle" as const,
  shotId: null as string | null,
  origin: null as "auto" | "pinned" | null,
  kind: null as "camera" | "hold" | "no_camera" | null,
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

function validateShotInput(raw: unknown) {
  const s = reqObj<ShotInspectorInputData>(raw, "shot");
  const shotId = reqStr(s.shotId, "shot.shotId");
  const startSec = reqNonNeg(s.startSec, "shot.startSec");
  const endSec = reqNonNeg(s.endSec, "shot.endSec");
  if (endSec < startSec) fail(`shot ${shotId} endSec < startSec`);
  return {
    meta: {
      shotId,
      origin: oneOf(s.origin, ["auto", "pinned"] as const, "origin"),
      kind: oneOf(s.kind, ["camera", "hold", "no_camera"] as const, "kind"),
      cameraId: optStr(s.cameraId, "shot.cameraId"),
      layout: optOneOf(s.layout, PROGRAM_LAYOUTS, "layout"),
      pinned: reqBool(s.pinned, "shot.pinned"),
      reviewed: reqBool(s.reviewed, "shot.reviewed"),
      commentCount: optInt(s.commentCount, "comments"),
      overlayCount: optInt(s.overlayCount, "overlays"),
    },
    startSec,
    endSec,
    reason: reqStr(s.reason, "shot.reason"),
    cutLeadMs:
      s.cutLeadMs === undefined ? undefined : reqNonNeg(s.cutLeadMs, "lead"),
    speakerName: optStr(s.speakerName, "shot.speakerName"),
    lockedBy: optOneOf(s.lockedBy, LOCK_SOURCES, "lockedBy"),
  };
}

export function buildShotInspectorModel(input: {
  readonly hasVideo: boolean;
  readonly cameras: readonly ProgramCameraDescriptor[];
  readonly shot: ShotInspectorInputData | null;
}) {
  reqObj(input, "input");
  const hasVideo = reqBool(input.hasVideo, "hasVideo");
  const cameras = validateCameras(input.cameras);
  const shot = input.shot === null ? null : validateShotInput(input.shot);
  if (!hasVideo || cameras.length === 0) {
    return {
      ...BASE_INSPECTOR,
      visible: false,
      title: "",
      explanation: "",
      overlayPlaceholderVisible: false,
    };
  }
  if (shot === null) {
    return {
      ...BASE_INSPECTOR,
      visible: true,
      title: "No shot selected",
      explanation: "Move the playhead to a shot to inspect its angle choice.",
      overlayPlaceholderVisible: true,
    };
  }
  const { meta } = shot;
  const cam = meta.cameraId
    ? cameras.find((c) => c.cameraId === meta.cameraId)
    : undefined;
  const cameraLabel =
    cam?.label ??
    (meta.layout && meta.layout !== "single"
      ? (LAYOUT_LABELS.get(meta.layout) ?? null)
      : null);
  const speakerName = shot.speakerName ?? cam?.speakerName ?? null;
  const lockedBy: ShotLockSource | null =
    shot.lockedBy ??
    (meta.pinned
      ? "pin"
      : meta.commentCount > 0
        ? "comment"
        : meta.reviewed
          ? "reviewed"
          : null);
  const exp = explainShotAngle(shot.reason, {
    ...(speakerName ? { speakerName } : {}),
    ...(cameraLabel ? { cameraLabel } : {}),
    ...(shot.cutLeadMs !== undefined ? { cutLeadMs: shot.cutLeadMs } : {}),
    lockedBy,
  });
  const durationSec = Math.max(0, shot.endSec - shot.startSec);
  return {
    ...BASE_INSPECTOR,
    ...meta,
    ...exp,
    visible: true,
    hasShot: true,
    cameraLabel,
    speakerName,
    durationSec,
    durationLabel: `${durationSec.toFixed(1)} s`,
    lockedBy,
    lockStatus: lockedBy ? (LOCK_LABELS.get(lockedBy) ?? null) : null,
    canPin: !meta.pinned,
    canUnpin: meta.pinned,
    canMarkReviewed: meta.origin === "auto" && !meta.reviewed,
    overlayPlaceholderVisible: true,
  };
}
export type ShotInspectorModel = ReturnType<typeof buildShotInspectorModel>;
