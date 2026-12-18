/**
 * Pure live-switching keyboard resolver (AZERTY-safe via `event.code`),
 * live pin & paused override state machine, director switch review queue,
 * and plain-English "Why this angle" inspector explainer (`#6109`, VID-09).
 *
 * Zero DOM/window/storage dependencies.
 */

export const PROGRAM_GRID_CYCLE = [
  "split_2up",
  "grid_3up",
  "grid_4up",
] as const;
export type ProgramGridLayout = (typeof PROGRAM_GRID_CYCLE)[number];

export type ProgramPinTarget =
  | {
      readonly kind: "camera";
      readonly cameraIndex: number;
      readonly cameraId?: string;
    }
  | { readonly kind: "wide" }
  | { readonly kind: "grid"; readonly layout: ProgramGridLayout };
export type ProgramSwitchState = {
  readonly hasVideo: boolean;
  readonly isPlaying: boolean;
  readonly activeLivePin: {
    readonly target: ProgramPinTarget;
    readonly startedAtSec: number;
  } | null;
  readonly previewCameraIndex: number | null;
  readonly activeGridLayout: ProgramGridLayout;
};
type CamDigit = { readonly cameraIndex: number; readonly digit: number };
export type ProgramSwitchKeyIntent =
  | ({ readonly kind: "pin_camera" } & CamDigit)
  | ({ readonly kind: "preview_camera" } & CamDigit)
  | ({
      readonly kind: "camera_out_of_range";
      readonly cameraCount: number;
    } & CamDigit)
  | { readonly kind: "pin_wide" }
  | { readonly kind: "pin_grid" }
  | { readonly kind: "end_live_pin" }
  | { readonly kind: "clear_preview" };
export type ProgramSwitchKeyResolution =
  | { readonly handled: false; readonly intent: null }
  | { readonly handled: true; readonly intent: ProgramSwitchKeyIntent };
export type PinShotCommand = {
  readonly type: "PinShot";
  readonly target: ProgramPinTarget;
  readonly startSec: number;
  readonly endSec: number;
};
export type SetShotAngleCommand = {
  readonly type: "SetShotAngle";
  readonly shotId: string | null;
  readonly target: ProgramPinTarget;
  readonly atSec: number;
};
export type ProgramSwitchCommand = PinShotCommand | SetShotAngleCommand;
export type DirectorReviewShotInput = {
  readonly id: string;
  readonly startSec: number;
  readonly endSec: number;
  readonly origin: "auto" | "pinned";
  readonly kind: "camera" | "hold" | "no_camera";
  readonly reviewed?: boolean;
};
export type DirectorReviewQueue = {
  readonly unreviewedCount: number;
  readonly totalAutoCount: number;
  readonly bannerLabel: string;
  readonly shotIds: readonly string[];
  readonly currentIndex: number;
  readonly currentShotId: string | null;
  readonly canPrev: boolean;
  readonly canNext: boolean;
};
export type ShotAngleReasonCode =
  | "active_speaker"
  | "cut_lead"
  | "interjection_hold"
  | "monologue_cutaway"
  | "seam_cover"
  | "hole_hold"
  | "hole_fallback"
  | "no_camera_slate"
  | "manual_pin"
  | "live_switch"
  | "layout_override"
  | "default_wide"
  | "hold_primary"
  | "director_choice";
export type ShotAngleExplanation = {
  readonly reasonCode: ShotAngleReasonCode;
  readonly title: string;
  readonly explanation: string;
  readonly lockBadge: string | null;
  readonly detail: string;
};

const UNHANDLED: ProgramSwitchKeyResolution = { handled: false, intent: null };
const DIGIT_RE = /^Digit([1-9])$/;
const INTENT_SET = new Set(
  "pin_camera,preview_camera,camera_out_of_range,pin_wide,pin_grid,end_live_pin,clear_preview".split(
    ",",
  ),
);
const tr = (
  state: ProgramSwitchState,
  command: ProgramSwitchCommand | null = null,
  audio_only_blocked = false,
) => ({ state, command, audio_only_blocked });
const fail = (msg: string): never => {
  throw new RangeError(msg);
};
function oneOf<T extends string>(
  v: unknown,
  list: readonly T[],
  name: string,
): T {
  for (const item of list) if (v === item) return item;
  return fail(`invalid ${name} (${String(v)})`);
}
const reqBool = (v: unknown, n: string) =>
  typeof v === "boolean" ? v : fail(`${n} must be boolean`);
const reqNonNeg = (v: unknown, n: string, int = false) =>
  typeof v === "number" &&
  Number.isFinite(v) &&
  v >= 0 &&
  (!int || Number.isInteger(v))
    ? v
    : fail(`${n} out of range`);
const reqStr = (v: unknown, n: string) =>
  typeof v === "string" && v.trim().length > 0
    ? v
    : fail(`${n} must be non-empty string`);
function reqObj<T extends Record<string, unknown>>(v: unknown, n: string): T {
  if (v === null || typeof v !== "object" || Array.isArray(v))
    return fail(`${n} must be object`);
  return v as T;
}
function reqArr<T>(v: unknown, n: string): readonly T[] {
  return Array.isArray(v) ? (v as readonly T[]) : fail(`${n} must be array`);
}

const optBool = (v: unknown, n: string) =>
  v === undefined ? false : reqBool(v, n);
const optStr = (v: unknown, n: string) =>
  v === undefined || v === null
    ? null
    : typeof v === "string"
      ? v.trim() || null
      : fail(`${n} must be string`);

export function createProgramSwitchState(input: {
  readonly hasVideo: boolean;
  readonly isPlaying?: boolean;
  readonly activeGridLayout?: ProgramGridLayout;
}): ProgramSwitchState {
  reqObj(input, "input");
  const { hasVideo, isPlaying, activeGridLayout: grid } = input;
  return {
    hasVideo: reqBool(hasVideo, "hasVideo"),
    isPlaying: optBool(isPlaying, "isPlaying"),
    activeLivePin: null,
    previewCameraIndex: null,
    activeGridLayout:
      grid === undefined
        ? "split_2up"
        : oneOf(grid, PROGRAM_GRID_CYCLE, "activeGridLayout"),
  };
}

export function resolveProgramSwitchKey(input: {
  readonly code: string;
  readonly key?: string;
  readonly altKey?: boolean;
  readonly ctrlKey?: boolean;
  readonly metaKey?: boolean;
  readonly shiftKey?: boolean;
  readonly repeat?: boolean;
  readonly hasVideo: boolean;
  readonly isTextInputFocused?: boolean;
  readonly cameraCount: number;
  readonly hasActiveLivePin?: boolean;
  readonly hasActivePreview?: boolean;
}): ProgramSwitchKeyResolution {
  reqObj(input, "input");
  const hasVideo = reqBool(input.hasVideo, "hasVideo");
  const cameraCount = reqNonNeg(input.cameraCount, "cameraCount", true);
  if (typeof input.code !== "string") fail("code must be string");
  if (
    !hasVideo ||
    input.isTextInputFocused ||
    input.ctrlKey ||
    input.metaKey ||
    input.repeat
  )
    return UNHANDLED;
  const alt = Boolean(input.altKey);
  const shift = Boolean(input.shiftKey);
  const m = DIGIT_RE.exec(input.code);
  if (m && !shift) {
    const digit = Number(m[1]);
    const cameraIndex = digit - 1;
    return {
      handled: true,
      intent:
        cameraIndex >= cameraCount
          ? { kind: "camera_out_of_range", cameraIndex, digit, cameraCount }
          : { kind: alt ? "preview_camera" : "pin_camera", cameraIndex, digit },
    };
  }
  if (!alt && !shift) {
    if (input.code === "KeyW")
      return { handled: true, intent: { kind: "pin_wide" } };
    if (input.code === "KeyG")
      return { handled: true, intent: { kind: "pin_grid" } };
    if (
      input.code === "Escape" &&
      (input.hasActiveLivePin || input.hasActivePreview)
    ) {
      return {
        handled: true,
        intent: {
          kind: input.hasActiveLivePin ? "end_live_pin" : "clear_preview",
        },
      };
    }
  }
  return UNHANDLED;
}

type CamRef = { readonly cameraId?: string; readonly id?: string };
type CamList = readonly (CamRef | string)[];
function resolvePinTarget(
  intent: ProgramSwitchKeyIntent,
  layout: ProgramGridLayout,
  cameras?: CamList,
) {
  if (intent.kind === "pin_wide")
    return { target: { kind: "wide" } as const, nextGridLayout: layout };
  if (intent.kind === "pin_grid") {
    const cyc = PROGRAM_GRID_CYCLE;
    const next = cyc[(cyc.indexOf(layout) + 1) % cyc.length] ?? "split_2up";
    return {
      target: { kind: "grid", layout: next } as const,
      nextGridLayout: next,
    };
  }
  const cameraIndex = (intent as CamDigit).cameraIndex;
  const e = cameras?.[cameraIndex];
  const raw =
    typeof e === "string"
      ? e
      : e && typeof e === "object"
        ? (e.cameraId ?? e.id)
        : undefined;
  const cameraId = typeof raw === "string" && raw.trim() ? raw : undefined;
  return {
    target: cameraId
      ? { kind: "camera" as const, cameraIndex, cameraId }
      : { kind: "camera" as const, cameraIndex },
    nextGridLayout: layout,
  };
}

function validateLivePin(state: ProgramSwitchState): number | null {
  reqObj(state, "state");
  reqBool(state.hasVideo, "state.hasVideo");
  if (state.activeLivePin === null) return null;
  const pin = reqObj(state.activeLivePin, "state.activeLivePin");
  reqObj(pin.target, "state.activeLivePin.target");
  return reqNonNeg(pin.startedAtSec, "activeLivePin.startedAtSec");
}

export function closeLivePinAt(state: ProgramSwitchState, endSec: number) {
  const started = validateLivePin(state);
  const end = reqNonNeg(endSec, "endSec");
  if (!state.hasVideo) return tr(state, null, true);
  if (!state.activeLivePin || started === null) return tr(state);
  if (end < started)
    fail(`endSec (${String(end)}) < startedAtSec (${String(started)})`);
  const cmd: PinShotCommand | null =
    end > started
      ? {
          type: "PinShot",
          target: state.activeLivePin.target,
          startSec: started,
          endSec: end,
        }
      : null;
  return tr({ ...state, activeLivePin: null }, cmd);
}

function checkCamDigit(
  intent: Record<string, unknown>,
  outOfRange: boolean,
): void {
  const idx = reqNonNeg(intent.cameraIndex, "intent.cameraIndex", true);
  if ("digit" in intent && intent.digit !== undefined) {
    const d = reqNonNeg(intent.digit, "intent.digit", true);
    if (d < 1 || d > 9 || d !== idx + 1) fail("invalid intent.digit");
  }
  if (
    outOfRange &&
    idx < reqNonNeg(intent.cameraCount, "intent.cameraCount", true)
  )
    fail("cameraIndex < cameraCount");
}

export function applyProgramSwitchIntent(input: {
  readonly state: ProgramSwitchState;
  readonly intent: ProgramSwitchKeyIntent;
  readonly playheadSec: number;
  readonly cameras?: CamList;
  readonly activeShotId?: string | null;
}) {
  reqObj(input, "input");
  const { state, intent, cameras, activeShotId } = input;
  validateLivePin(state);
  reqBool(state.isPlaying, "state.isPlaying");
  oneOf(state.activeGridLayout, PROGRAM_GRID_CYCLE, "state.activeGridLayout");
  const playheadSec = reqNonNeg(input.playheadSec, "playheadSec");
  if (cameras !== undefined) reqArr(cameras, "cameras");
  if (
    activeShotId !== undefined &&
    activeShotId !== null &&
    typeof activeShotId !== "string"
  )
    fail("invalid activeShotId");
  const raw = reqObj(intent, "intent");
  if (typeof raw.kind !== "string" || !INTENT_SET.has(raw.kind))
    fail("invalid intent.kind");
  if (intent.kind === "camera_out_of_range") checkCamDigit(raw, true);
  else if (intent.kind === "preview_camera" || intent.kind === "pin_camera")
    checkCamDigit(raw, false);

  if (!state.hasVideo) return tr(state, null, true);
  if (intent.kind === "camera_out_of_range") return tr(state);
  if (intent.kind === "preview_camera")
    return tr({ ...state, previewCameraIndex: intent.cameraIndex });
  if (intent.kind === "clear_preview")
    return tr({ ...state, previewCameraIndex: null });
  if (intent.kind === "end_live_pin") return closeLivePinAt(state, playheadSec);

  const { target, nextGridLayout } = resolvePinTarget(
    intent,
    state.activeGridLayout,
    cameras,
  );
  const nextBase = {
    activeGridLayout: nextGridLayout,
    previewCameraIndex: null,
  };
  if (!state.isPlaying) {
    return tr(
      { ...state, ...nextBase },
      {
        type: "SetShotAngle",
        shotId: activeShotId ?? null,
        target,
        atSec: playheadSec,
      },
    );
  }
  const closed = closeLivePinAt(state, playheadSec);
  return tr(
    {
      ...closed.state,
      ...nextBase,
      activeLivePin: { target, startedAtSec: playheadSec },
    },
    closed.command,
  );
}

function validateDirectorShots(
  shots: readonly DirectorReviewShotInput[],
): Map<string, DirectorReviewShotInput> {
  reqArr(shots, "shots");
  const byId = new Map<string, DirectorReviewShotInput>();
  for (let i = 0; i < shots.length; i += 1) {
    const p = `shot[${String(i)}]`;
    const s = reqObj<DirectorReviewShotInput>(shots[i], p);
    const id = reqStr(s.id, `${p}.id`);
    if (byId.has(id)) fail(`duplicate shot id (${id})`);
    const startSec = reqNonNeg(s.startSec, `${p}.startSec`);
    if (reqNonNeg(s.endSec, `${p}.endSec`) < startSec)
      fail(`shot ${id} endSec < startSec`);
    oneOf(s.origin, ["auto", "pinned"], `${p}.origin`);
    oneOf(s.kind, ["camera", "hold", "no_camera"], `${p}.kind`);
    if (s.reviewed !== undefined) reqBool(s.reviewed, `${p}.reviewed`);
    byId.set(id, s);
  }
  return byId;
}

const cursorFields = (shotIds: readonly string[], idx: number) => ({
  shotIds,
  currentIndex: idx,
  currentShotId: idx >= 0 ? (shotIds[idx] ?? null) : null,
  canPrev: idx > 0,
  canNext: idx >= 0 && idx < shotIds.length - 1,
});

export function buildDirectorReviewQueue(
  shots: readonly DirectorReviewShotInput[],
  currentShotId?: string | null,
): DirectorReviewQueue {
  validateDirectorShots(shots);
  let totalAutoCount = 0;
  const shotIds: string[] = [];
  for (const s of shots) {
    if (s.origin === "auto") {
      totalAutoCount += 1;
      if (!s.reviewed) shotIds.push(s.id);
    }
  }
  const n = shotIds.length;
  const bannerLabel =
    n === 0
      ? "All director switches reviewed"
      : n === 1
        ? "Director made 1 switch · Review"
        : `Director made ${String(n)} switches · Review`;
  const matched =
    typeof currentShotId === "string" ? shotIds.indexOf(currentShotId) : -1;
  return {
    unreviewedCount: n,
    totalAutoCount,
    bannerLabel,
    ...cursorFields(shotIds, n === 0 ? -1 : matched >= 0 ? matched : 0),
  };
}

export function stepDirectorReview(
  queue: DirectorReviewQueue,
  direction: "prev" | "next",
): DirectorReviewQueue {
  reqObj(queue, "queue");
  oneOf(direction, ["prev", "next"], "direction");
  const shotIds = reqArr<string>(queue.shotIds, "queue.shotIds");
  shotIds.forEach((id, i) => reqStr(id, `queue.shotIds[${String(i)}]`));
  const n = shotIds.length;
  const idx = queue.currentIndex;
  if (typeof idx !== "number" || !Number.isInteger(idx))
    fail("invalid queue.currentIndex");
  if (n === 0 ? idx !== -1 : idx < 0 || idx >= n)
    fail("queue.currentIndex out of range");
  const nextIdx =
    n === 0
      ? -1
      : direction === "prev"
        ? Math.max(0, idx - 1)
        : Math.min(n - 1, idx + 1);
  return { ...queue, ...cursorFields(shotIds, nextIdx) };
}

export function markShotsReviewed(
  shots: readonly DirectorReviewShotInput[],
  targetShotIds?: readonly string[],
): { readonly type: "MarkShotsReviewed"; readonly shotIds: readonly string[] } {
  const byId = validateDirectorShots(shots);
  if (targetShotIds !== undefined) reqArr(targetShotIds, "targetShotIds");
  const unique = new Set<string>();
  const source =
    targetShotIds ??
    shots.filter((s) => s.origin === "auto" && !s.reviewed).map((s) => s.id);
  for (let i = 0; i < source.length; i += 1) {
    const id = reqStr(source[i], `targetShotIds[${String(i)}]`);
    if (!byId.has(id)) fail(`unknown targetShotId (${id})`);
    unique.add(id);
  }
  return { type: "MarkShotsReviewed", shotIds: [...unique] };
}

const REASON_MAP = new Map<string, readonly string[]>();
for (const row of [
  "active_speaker|Active speaker|Switched to {v} while speaking.|Switched to the active speaker camera.|s|a|primary speaker",
  "cut_lead|Early speaker cut|Cut {ms} ms early as {v} began.|Cut {ms} ms early before speech.|s|a|cut lead 120ms",
  "interjection_hold|Held through aside|Stayed on {v} during a brief reaction.|Held shot through a brief reaction.|s|a",
  "seam_cover|Covered audio edit|Cut to {v} to cover an audio seam.|Switched angle over an audio edit seam.|c|a|seam cover",
  "monologue_cutaway|Long-turn cutaway|Cut briefly to {v} during a long turn.|Inserted a brief cutaway on a long turn.|c|a|long shot cutaway",
  "hole_hold|Held frame over gap||Held last frame across a gap of 0.5 s or less.|n|a|hole hold <= 0.5s",
  "hole_fallback|Fallback camera|Switched to {v} during a camera gap.|Switched to a fallback camera during a gap.|c|a|hole fallback",
  "no_camera_slate|No synced camera||No synced camera covers this span.|n|a|no synced camera media",
  "manual_pin|Pinned angle|You pinned {v} here.|You pinned this angle here.|c|m|pinned",
  "live_switch|Live switch|Recorded live switching to {v}.|Recorded during live switching.|c|m",
  "layout_override|Multi-camera layout|Showing the {v} layout for this shot.|Showing the chosen multi-camera layout.|c|m",
  "default_wide|Wide framing||Started on the wide camera until a speaker leads.|n|a|default wide",
  "hold_primary|Held primary angle||Kept the primary angle between speaker turns.|n|a|hold primary angle",
]) {
  const cols = row.split("|");
  REASON_MAP.set(cols[0] ?? "", cols);
  if (cols[6]) REASON_MAP.set(cols[6], cols);
}
const BADGE_MAP = new Map(
  "pin:Pinned,reviewed:Reviewed,comment:Has comment"
    .split(",")
    .map((p) => p.split(":") as [string, string]),
);
export function explainShotAngle(
  reason: string,
  options?: {
    readonly speakerName?: string;
    readonly cameraLabel?: string;
    readonly cutLeadMs?: number;
    readonly lockedBy?: "pin" | "reviewed" | "comment" | null;
  },
): ShotAngleExplanation {
  const normalized = reqStr(reason, "reason").trim();
  const o = options === undefined ? {} : reqObj(options, "options");
  const leadMs =
    o.cutLeadMs === undefined ? null : reqNonNeg(o.cutLeadMs, "cutLeadMs");
  const rawLock = o.lockedBy;
  const lockedBy =
    rawLock === undefined || rawLock === null
      ? null
      : oneOf(rawLock, ["pin", "reviewed", "comment"], "lockedBy");
  const speaker = optStr(o.speakerName, "speakerName");
  const camera = optStr(o.cameraLabel, "cameraLabel");
  const lockBadge = lockedBy ? (BADGE_MAP.get(lockedBy) ?? null) : null;
  const [code, title, withCtx, fallback, ctx, mode] =
    REASON_MAP.get(normalized) ?? [];
  const reasonCode = (code ?? "director_choice") as ShotAngleReasonCode;
  const subj = ctx === "s" ? speaker : ctx === "c" ? camera : null;
  const rawExp =
    subj && withCtx
      ? withCtx.replace("{v}", subj)
      : (fallback ?? "Selected by the director for this moment.");
  const parts = [
    camera && `Angle: ${camera}`,
    speaker && `Speaker: ${speaker}`,
    lockBadge,
  ].filter(Boolean);
  const fallbackDetail =
    lockBadge ??
    (mode === "m" ? "Manual angle choice" : "Automatic director switch");
  return {
    reasonCode,
    title: title ?? "Automatic angle choice",
    explanation: rawExp.replace("{ms}", String(leadMs ?? 120)),
    lockBadge,
    detail: parts.length > 0 ? parts.join(" · ") : fallbackDetail,
  };
}
