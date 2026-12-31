import {
  type BoundaryGeometryClip,
  loadBoundaryContext,
  restoreAppliedEdit,
  rollClipJoin,
  setClipJoin,
} from "../api";
import { refreshDocumentProject } from "../document/applyDocumentUpdate";
import { appliedMuteRestorePlan } from "../edit/appliedMute";
import { goneCutWords } from "../edit/cutWords";
import { cutSeamsInWords } from "../edit/editSelection";
import { appliedJoinLength } from "../edit/joinRender";
import { rollJoinInterval } from "../edit/rollLimits";
import {
  type CutSeam,
  keepPlan,
  keepPlanForSeams,
  type Seam,
  seamById,
  seamsOnTrack,
} from "../edit/seam";
import {
  isTrackAutoEditRecord,
  trackAutoEditRestorePlan,
} from "../edit/trackAutoEdits";
import { canApplyPass12 } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { trackEditSave } from "../state/documentSendOrder";
import { inspectorOpenFor } from "../state/selection";
import type {
  HistoryEntryId,
  JoinMode,
  ProjectView,
  Selection,
} from "../types/project";
import { ApiError, errorMessage } from "../utils/apiError";
import { appliedEditTitle, isMuteRecord } from "../utils/appliedRecords";
import { joinModeOf } from "../utils/editMarkerRegistry";
import { toastCopy } from "../utils/toastCatalog";
import { trackWordTexts } from "../utils/transcript";
import { playSpan } from "./playSpan";
import type { ExecuteResult } from "./types";

export const HEAR_ACROSS_SEC = 2;
export const EDITING_OFF_REASON = "Editing is off for this link";

export type SeamCommit =
  | { status: "done" }
  | { status: "skipped" }
  | { status: "queued" }
  | { status: "failed"; message: string };

const SKIPPED: SeamCommit = { status: "skipped" };

export const ROLL_QUEUED_MESSAGE =
  "The roll is queued. It saves when you reconnect.";
export const ROLL_GAP_MESSAGE =
  "The clips no longer touch, so the seam cannot roll. Nothing changed.";
export const ROLL_BUSY_MESSAGE =
  "Another seam save is still running. Try the roll again in a moment.";

export const ROLL_CONFLICT_MESSAGE =
  "The seam moved before the roll saved. Nothing changed.";
const MIN_ROLL_MS = 0.05;

const BOUNDARY_CHANGED_CODE = "boundary_changed";

export function isSeamConflict(error: unknown): boolean {
  return error instanceof ApiError && error.code === BOUNDARY_CHANGED_CODE;
}

export function rollFailure(error: unknown): string {
  return isSeamConflict(error) ? ROLL_CONFLICT_MESSAGE : errorMessage(error);
}

export function hearAcross(
  seam: Seam,
  opts?: { keepFollow?: boolean },
): ExecuteResult {
  return playSpan(
    Math.max(0, seam.joinSec - HEAR_ACROSS_SEC),
    seam.joinSec + HEAR_ACROSS_SEC,
    0,
    undefined,
    opts,
  );
}

export function replayIfInspected(seamId: string): void {
  const s = useDawStore.getState();
  const comparing = s.sourcePreview?.ownerId === `seam-ab:${seamId}`;
  const open =
    !comparing &&
    s.selection?.kind === "seam" &&
    s.selection.id === seamId &&
    inspectorOpenFor(s.selection, s.inspectorKey);
  const seam = s.project ? seamById(s.project, seamId) : null;
  if (open && seam && !s.isPlaying) hearAcross(seam, { keepFollow: true });
}

export async function setSeamJoin(
  seam: Seam,
  mode: JoinMode,
  lengthMs: number | null,
): Promise<SeamCommit> {
  const store = useDawStore.getState();
  const { projectPath, projectEpoch, project } = store;
  if (
    !project ||
    !canApplyPass12(projectPath, store.guestMode, store.shareCapabilities) ||
    store.joinMutationInFlight
  ) {
    return SKIPPED;
  }
  const current = seamById(project, seam.id);
  if (!current) return SKIPPED;
  const { left, right } = current;
  const range = appliedJoinLength(left, right);
  let sent: number | null = null;
  if (mode === "crossfade") {
    if (range.max < 1 || right.join_crossfade_blocked) return SKIPPED;
    sent = Math.min(range.max, Math.max(1, lengthMs ?? range.saved));
  } else if (mode === "fade" && lengthMs != null) {
    sent = Math.min(range.max, Math.max(0, lengthMs));
  }
  if (mode === joinModeOf(right) && (sent == null || sent === range.saved)) {
    return SKIPPED;
  }
  store.setJoinMutationInFlight(true);
  try {
    await trackEditSave(
      projectPath,
      setClipJoin(projectPath, left.id, right.id, mode, sent),
    );
    return { status: "done" };
  } catch (error) {
    const message = errorMessage(error);
    if (useDawStore.getState().projectEpoch === projectEpoch) {
      useDawStore.getState().announceStatus(message, { tone: "error" });
    }
    return { status: "failed", message };
  } finally {
    if (useDawStore.getState().projectEpoch === projectEpoch) {
      useDawStore.getState().setJoinMutationInFlight(false);
    }
  }
}

export function seamGeometry({ left, right }: Seam): BoundaryGeometryClip[] {
  return [left, right].map(
    ({ id, source_start, source_end, timeline_start, source_id }) => ({
      id,
      source_start,
      source_end,
      timeline_start,
      source_id,
    }),
  );
}

export function rollSkipMessage(seam: Seam, deltaMs: number): string | null {
  if (!Number.isFinite(deltaMs) || Math.abs(deltaMs) < MIN_ROLL_MS) return null;
  const { joinMutationInFlight, project } = useDawStore.getState();
  if (joinMutationInFlight) return ROLL_BUSY_MESSAGE;
  const touching =
    project &&
    rollJoinInterval(
      project.clips.tracks[seam.trackId] ?? [],
      seam.left.id,
      seam.right.id,
    );
  return touching ? null : ROLL_GAP_MESSAGE;
}

export async function rollSeam(
  seam: Seam,
  deltaMs: number,
): Promise<SeamCommit> {
  const store = useDawStore.getState();
  const { projectPath, projectEpoch, project } = store;
  if (
    !project ||
    !canApplyPass12(projectPath, store.guestMode, store.shareCapabilities) ||
    store.joinMutationInFlight ||
    !Number.isFinite(deltaMs) ||
    Math.abs(deltaMs) < MIN_ROLL_MS
  ) {
    return SKIPPED;
  }
  const live = rollJoinInterval(
    project.clips.tracks[seam.trackId] ?? [],
    seam.left.id,
    seam.right.id,
  );
  if (!live) return SKIPPED;
  const { left, right } = seam;
  store.setJoinMutationInFlight(true);
  try {
    const queued = await trackEditSave(
      projectPath,
      (async () => {
        const context = await loadBoundaryContext(
          projectPath,
          { kind: "roll", left_clip_id: left.id, right_clip_id: right.id },
          seamGeometry(seam),
        );
        const now = useDawStore.getState();
        if (
          now.projectPath !== projectPath ||
          now.projectEpoch !== projectEpoch
        )
          throw new Error("The project changed during the roll");
        const present = now.project ? seamById(now.project, seam.id) : null;
        if (
          !present ||
          JSON.stringify(seamGeometry(present)) !==
            JSON.stringify(seamGeometry(seam))
        )
          throw new ApiError(ROLL_CONFLICT_MESSAGE, BOUNDARY_CHANGED_CODE);
        return rollClipJoin(
          projectPath,
          left.id,
          right.id,
          deltaMs / 1000,
          context.token,
        );
      })(),
    );
    return { status: queued.queued ? "queued" : "done" };
  } catch (error) {
    return { status: "failed", message: rollFailure(error) };
  } finally {
    if (useDawStore.getState().projectEpoch === projectEpoch) {
      useDawStore.getState().setJoinMutationInFlight(false);
    }
  }
}

type KeepPolicyState = Pick<
  ReturnType<typeof useDawStore.getState>,
  "projectPath" | "guestMode" | "shareCapabilities" | "project" | "selection"
>;

let restoreInFlight = false;

async function runRestoreIds(
  projectPath: string,
  projectEpoch: number,
  ids: readonly string[],
  toast: string,
  clearSelection = true,
): Promise<ExecuteResult> {
  if (restoreInFlight) {
    return { status: "disabled", reason: "Keeping is already in progress" };
  }
  restoreInFlight = true;
  try {
    return await sendRestoreIds(
      projectPath,
      projectEpoch,
      ids,
      toast,
      clearSelection,
    );
  } finally {
    restoreInFlight = false;
  }
}

/** What is picked, whatever else about the selection a new version of the show changes. */
function pickedNow(): string {
  const { selection } = useDawStore.getState();
  if (!selection) return "";
  return `${selection.kind}:${"id" in selection ? selection.id : ""}`;
}

async function sendRestoreIds(
  projectPath: string,
  projectEpoch: number,
  ids: readonly string[],
  toast: string,
  clearSelection: boolean,
): Promise<ExecuteResult> {
  const picked = pickedNow();
  let head: HistoryEntryId | null;
  try {
    head = await trackEditSave(
      projectPath,
      restoreAppliedEdit(projectPath, ids),
    );
  } catch (error) {
    const reason = errorMessage(error);
    if (useDawStore.getState().projectEpoch === projectEpoch) {
      await refreshDocumentProject(projectPath).catch(() => undefined);
      useDawStore.getState().announceStatus(reason, { tone: "error" });
    }
    return { status: "disabled", reason, told: true };
  }
  const live = useDawStore.getState();
  if (live.projectEpoch === projectEpoch) {
    if (clearSelection && pickedNow() === picked) live.setSelection(null, null);
    live.announceStatus(toast, { undo: head });
  }
  return { status: "ok" };
}

export function hearAppliedMute(
  span: { start: number; end: number } | null,
  padSec = 1,
): ExecuteResult {
  return span
    ? playSpan(Math.max(0, span.start - padSec), span.end + padSec, 0)
    : { status: "disabled", reason: "Nothing to hear here" };
}

export function seamKeepReason(s: KeepPolicyState): string | null {
  if (!canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities)) {
    return EDITING_OFF_REASON;
  }
  const seam =
    s.project && s.selection?.kind === "seam"
      ? seamById(s.project, s.selection.id)
      : null;
  const plan =
    seam?.kind === "cut"
      ? keepPlan(seam, s.guestMode ? "guest" : "host")
      : null;
  return plan?.kind === "disabled" ? plan.reason : null;
}

export function appliedMuteKeepReason(s: KeepPolicyState): string | null {
  if (!canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities)) {
    return EDITING_OFF_REASON;
  }
  const selectionId =
    s.selection?.kind === "appliedMute" ? s.selection.id : null;
  const record = selectionId
    ? s.project?.applied_edits.records.find((r) => r.id === selectionId)
    : undefined;
  const plan = record
    ? appliedMuteRestorePlan(record, s.guestMode ? "guest" : "host")
    : null;
  return plan?.kind === "disabled" ? plan.reason : null;
}

export async function keepSelectedAppliedMute(): Promise<ExecuteResult> {
  const selection = useDawStore.getState().selection;
  if (selection?.kind !== "appliedMute") {
    return { status: "disabled", reason: "Nothing was muted here" };
  }
  return restoreAppliedMute(selection.id);
}

export async function restoreSeam(seam: CutSeam): Promise<ExecuteResult> {
  const store = useDawStore.getState();
  const { projectPath, projectEpoch, project } = store;
  if (
    !project ||
    !canApplyPass12(projectPath, store.guestMode, store.shareCapabilities)
  ) {
    return { status: "disabled", reason: EDITING_OFF_REASON };
  }
  const current = seamById(project, seam.id);
  if (current?.kind !== "cut") {
    return { status: "disabled", reason: "Nothing was cut here" };
  }
  const plan = keepPlan(current, store.guestMode ? "guest" : "host");
  if (plan.kind === "disabled") {
    return { status: "disabled", reason: plan.reason };
  }
  return runRestoreIds(
    projectPath,
    projectEpoch,
    plan.ids,
    toastCopy("edit.seamRestored", current.removedSec, plan.trackCount),
  );
}

export async function restoreCutWords(
  selection: Extract<Selection, { kind: "transcriptRange" }>,
): Promise<ExecuteResult> {
  const store = useDawStore.getState();
  const { projectPath, projectEpoch, project } = store;
  if (
    !project ||
    !canApplyPass12(projectPath, store.guestMode, store.shareCapabilities)
  ) {
    return { status: "disabled", reason: EDITING_OFF_REASON };
  }
  const seams = cutSeamsInWords(selection, project).filter(
    (seam) => seam.records.length > 0,
  );
  if (seams.length === 0) {
    return { status: "disabled", reason: "Nothing was cut here" };
  }
  const audience = store.guestMode ? "guest" : "host";
  const plan = keepPlanForSeams(seams, audience);
  if (plan.kind === "disabled") {
    return { status: "disabled", reason: plan.reason };
  }
  const recordIds = new Set<string>(plan.ids);
  const words = new Set<string>();
  const gone = goneCutWords(
    project.transcript?.utterances ?? [],
    project.edit_boundaries ?? [],
  );
  for (const [row, goneWords] of gone) {
    const holds = seamsOnTrack(project, row.track_id).some(
      (seam) =>
        seam.id === row.id &&
        seam.kind === "cut" &&
        seam.records.some((record) => recordIds.has(record.id)),
    );
    if (!holds) continue;
    for (const word of goneWords) {
      words.add(`${word.track_id}:${word.source_id ?? ""}:${word.word_index}`);
    }
  }
  const skippedIds = new Set<string>(plan.skipped.map((seam) => seam.id));
  let skipped = 0;
  for (const [row, goneWords] of gone) {
    if (skippedIds.has(row.id)) skipped += goneWords.length;
  }
  const restoredSec = plan.restored.reduce((sum, s) => sum + s.removedSec, 0);
  let message = toastCopy("edit.wordsKept", words.size, plan.trackCount);
  if (plan.skipped.length > 0) {
    message = toastCopy(
      "edit.wordsKeptSome",
      words.size,
      skipped,
      audience,
      restoredSec,
    );
  } else if (words.size === 0) {
    message = toastCopy("edit.seamRestored", restoredSec, plan.trackCount);
  }
  const result = await runRestoreIds(
    projectPath,
    projectEpoch,
    plan.ids,
    message,
    false,
  );
  if (result.status === "ok")
    reselectWhenRestored(selection, project, projectEpoch);
  return result;
}

const RESELECT_WAIT_MS = 5000;

function reselectWhenRestored(
  selection: Extract<Selection, { kind: "transcriptRange" }>,
  before: ProjectView,
  projectEpoch: number,
): void {
  const reflects = (project: ProjectView | null) =>
    project !== null &&
    project.meta?.hydration?.transcript_words !== false &&
    (project.transcript?.utterances !== before.transcript?.utterances ||
      project.edit_boundaries !== before.edit_boundaries);
  if (reflects(useDawStore.getState().project)) {
    reselectAfterKeep(selection, before, projectEpoch);
    return;
  }
  const stop = useDawStore.subscribe((state) => {
    if (
      state.projectEpoch !== projectEpoch ||
      (state.selection !== null && state.selection !== selection)
    ) {
      stop();
      clearTimeout(timer);
      return;
    }
    if (!reflects(state.project)) return;
    stop();
    clearTimeout(timer);
    reselectAfterKeep(selection, before, projectEpoch);
  });
  const timer = setTimeout(stop, RESELECT_WAIT_MS);
}

function reselectAfterKeep(
  selection: Extract<Selection, { kind: "transcriptRange" }>,
  before: ProjectView,
  projectEpoch: number,
): void {
  const live = useDawStore.getState();
  if (live.projectEpoch !== projectEpoch || !live.project) return;
  const sourceId = selection.sourceId ?? null;
  const was = trackWordTexts(before, selection.trackId, sourceId);
  const now = trackWordTexts(live.project, selection.trackId, sourceId);
  const grew = now.size - was.size;
  const lo = Math.min(selection.startWordIndex, selection.endWordIndex);
  const hi = Math.max(selection.startWordIndex, selection.endWordIndex);
  if (
    grew < 0 ||
    now.get(lo) !== was.get(lo) ||
    now.get(hi + grew) !== was.get(hi)
  ) {
    return;
  }
  const reversed = selection.startWordIndex > selection.endWordIndex;
  const next = {
    ...selection,
    startWordIndex: reversed ? hi + grew : lo,
    endWordIndex: reversed ? lo : hi + grew,
  };
  const current = live.selection;
  if (
    current?.kind === "transcriptRange" &&
    current.trackId === next.trackId &&
    current.startWordIndex === next.startWordIndex &&
    current.endWordIndex === next.endWordIndex
  ) {
    return;
  }
  live.setSelection(next, null);
}

export async function restoreAppliedMute(
  recordId: string,
): Promise<ExecuteResult> {
  const store = useDawStore.getState();
  const { projectPath, projectEpoch, project } = store;
  if (
    !project ||
    !canApplyPass12(projectPath, store.guestMode, store.shareCapabilities)
  ) {
    return { status: "disabled", reason: EDITING_OFF_REASON };
  }
  const record = project.applied_edits.records.find((r) => r.id === recordId);
  if (!record || !isMuteRecord(record)) {
    return { status: "disabled", reason: "Nothing was muted here" };
  }
  const plan = appliedMuteRestorePlan(
    record,
    store.guestMode ? "guest" : "host",
  );
  if (plan.kind === "disabled") {
    return { status: "disabled", reason: plan.reason };
  }
  return runRestoreIds(
    projectPath,
    projectEpoch,
    [record.id],
    toastCopy("edit.muteRestored", plan.durationSec, plan.trackCount),
  );
}

export async function restoreTrackAutoEdit(
  recordId: string,
): Promise<ExecuteResult> {
  const store = useDawStore.getState();
  const { projectPath, projectEpoch, project } = store;
  if (
    !project ||
    !canApplyPass12(projectPath, store.guestMode, store.shareCapabilities)
  ) {
    return { status: "disabled", reason: EDITING_OFF_REASON };
  }
  const record = project.applied_edits.records.find((r) => r.id === recordId);
  if (!record || !isTrackAutoEditRecord(record)) {
    return {
      status: "disabled",
      reason: "Automatic edit is no longer on the track",
    };
  }
  const plan = trackAutoEditRestorePlan(
    record,
    store.guestMode ? "guest" : "host",
  );
  if (plan.kind === "disabled") {
    return { status: "disabled", reason: plan.reason };
  }
  return runRestoreIds(
    projectPath,
    projectEpoch,
    [record.id],
    toastCopy(
      "edit.trackAutoEditRestored",
      appliedEditTitle(record),
      plan.trackCount,
    ),
    false,
  );
}
