import {
  deleteClips,
  duplicateSegment,
  moveClips,
  pasteSegment,
  rippleDeleteClips,
  splitAtTime,
} from "../api";
import {
  pendingDocumentRecovery,
  redisplayDrafts,
} from "../document/applyDocumentUpdate";
import {
  type DocumentScope,
  documentAuthority,
  documentScope,
  isCurrentDocumentScope,
} from "../document/authorityState";
import { currentDocumentSeq } from "../document/cursor";
import { revertOptimisticIfUnchanged } from "../document/optimisticRevert";
import { getClipboard, setClipboard } from "../edit/clipboard";
import { clipPlacementIsCurrent } from "../edit/clipPlacement";
import { rangeIsCurrent } from "../edit/rangeSelection";
import {
  payloadFromSelection,
  replacesBetween,
  wordsApart,
} from "../edit/selectionClipboard";
import {
  canApplyPass12,
  canSuggestStructuralOnProject,
  isGuestSession,
} from "../shareMode";
import { ownHearing } from "../state/agentAudition";
import { useDawStore } from "../state/dawStore";
import {
  clipsSelection,
  inspectorOpenFor,
  isRangeSelection,
  selectedClipIdsOf,
  selectedTrackIdsOf,
} from "../state/selection";
import {
  clearScriptSelection,
  localSelectionWriteSignal,
} from "../state/selectionSlice";
import {
  SOLO_OFF_ANNOUNCEMENT,
  SOLO_ON_ANNOUNCEMENT,
  soloSeveralAnnouncement,
} from "../tracks/trackMuteCopy";
import { parseHistoryEntryId } from "../types/project";
import { ApiError, errorMessage } from "../utils/apiError";
import { anySolo } from "../utils/audio";
import { bladeTrackIds, dialogueTrackIds } from "../utils/bladeTracks";
import { formatTime } from "../utils/time";
import { toastCopy } from "../utils/toastCatalog";
import { openCreateMenu } from "./createMenuHost";
import { inProject } from "./envelopes";
import { registerCommand } from "./execute";
import { runFocusedClipHandle } from "./focusedClipHandle";
import {
  focusAcrossLanes,
  focusAdjacentStop,
  focusLaneJump,
} from "./itemStops";
import { runRangeAction } from "./rangeActions";
import { noteSplitPieces, rememberConsumedRange } from "./rangeUndo";
import { resolveTrackIds } from "./targets";
import { enqueueTrackMutate } from "./trackMutation";
import type { ExecuteResult } from "./types";

type DawState = ReturnType<typeof useDawStore.getState>;
type SplitPieces = Parameters<typeof clipsSelection>[0];

function canSuggestStructuralFor(s: DawState): boolean {
  return canSuggestStructuralOnProject(
    s.projectPath,
    s.guestMode,
    s.shareCapabilities,
    s.project != null,
  );
}

let cancelPendingSplitSelection: (() => void) | null = null;

function splitSelectionIntent(
  scope: DocumentScope,
  held: DawState["selection"],
) {
  cancelPendingSplitSelection?.();
  let active = true;
  let target: { pieces: SplitPieces; minimum: number } | null = null;
  const signal = documentAuthority.abort.signal;
  const localWrite = localSelectionWriteSignal(useDawStore.getState);
  const cancel = () => {
    active = false;
    unsubscribe();
    signal.removeEventListener("abort", cancel);
    localWrite.removeEventListener("abort", cancel);
    if (cancelPendingSplitSelection === cancel)
      cancelPendingSplitSelection = null;
  };
  const selectWhenReady = () => {
    if (
      !active ||
      !target ||
      !isCurrentDocumentScope(scope) ||
      localWrite.aborted ||
      documentAuthority.phase.kind !== "ready" ||
      currentDocumentSeq() < target.minimum
    )
      return;
    const { pieces } = target;
    cancel();
    selectRightPieces(scope, held, pieces);
  };
  const unsubscribe = useDawStore.subscribe((now, previous) => {
    if (now.selection !== previous.selection || !isCurrentDocumentScope(scope))
      cancel();
    else selectWhenReady();
  });
  signal.addEventListener("abort", cancel, { once: true });
  localWrite.addEventListener("abort", cancel, { once: true });
  cancelPendingSplitSelection = cancel;
  return {
    cancel,
    apply(pieces: SplitPieces) {
      if (!active) return;
      target = {
        pieces,
        minimum:
          documentAuthority.phase.kind === "recovering"
            ? documentAuthority.phase.minimum
            : currentDocumentSeq(),
      };
      selectWhenReady();
      if (!active) return;
      const recovery = pendingDocumentRecovery(scope);
      if (recovery)
        void recovery.then(() => {
          selectWhenReady();
          cancel();
        }, cancel);
      else cancel();
    },
  };
}

function selectRightPieces(
  scope: DocumentScope,
  held: DawState["selection"],
  pieces: SplitPieces,
): void {
  const now = useDawStore.getState();
  if (
    !isCurrentDocumentScope(scope) ||
    now.selection !== held ||
    !now.project ||
    !pieces.length
  )
    return;
  if (
    pieces.every((piece) =>
      now.project!.clips.tracks[piece.trackId]?.some(
        (clip) => clip.id === piece.id,
      ),
    )
  ) {
    now.setSelection(clipsSelection(pieces), null);
  }
}

async function runSplitAt(
  atTime: number,
  extraAtTimes: readonly number[],
  trackIds: readonly string[] | null,
  atRangeEdges: boolean,
): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (!s.project || !canSuggestStructuralFor(s)) {
    return { status: "disabled", reason: "Structural edits not allowed" };
  }
  const tids = trackIds?.length
    ? [...trackIds]
    : bladeTrackIds(
        selectedTrackIdsOf(s.selection),
        dialogueTrackIds(s.project.tracks ?? []),
      );
  const scope = documentScope();
  const held = s.selection;
  // The Split verb splits a range or words at their own edges; its Undo brings the range back.
  const consumesRange = atRangeEdges && isRangeSelection(held);
  const selection = splitSelectionIntent(scope, held);
  let waitingForDisplay = false;
  try {
    const outcome = await splitAtTime(
      s.projectPath,
      atTime,
      tids,
      null,
      extraAtTimes,
    );
    if (!isCurrentDocumentScope(scope) || outcome.kind === "queued") {
      return { status: "ok" };
    }
    const announce = useDawStore.getState().announceStatus;
    if (outcome.kind === "unavailable") {
      announce(toastCopy("edit.splitUnavailable"));
      return { status: "ok" };
    }
    const where = outcome.times.map((t) => formatTime(t)).join(" and ");
    if (outcome.kind === "suggested") {
      announce(toastCopy("edit.splitSuggested", where));
    } else {
      announce(toastCopy("edit.splitAt", where), {
        undo: outcome.undo,
        kind: "split",
      });
      if (consumesRange) rememberConsumedRange(outcome.undo, held);
      if (outcome.pieces) {
        noteSplitPieces(outcome.undo, outcome.pieces);
        selection.apply(outcome.pieces);
        waitingForDisplay = true;
      }
    }
    return { status: "ok" };
  } catch (e) {
    if (!isCurrentDocumentScope(scope)) return { status: "ok" };
    const code = e instanceof ApiError ? e.code : undefined;
    const reason =
      code === "no_clip_at_time"
        ? "There is no clip at that time to split"
        : errorMessage(e);
    return { status: "disabled", reason };
  } finally {
    if (!waitingForDisplay) selection.cancel();
  }
}

function resolveClipIds(args: Record<string, unknown>): string[] {
  if (typeof args.clipId === "string" && args.clipId) {
    return [args.clipId];
  }
  return [...selectedClipIdsOf(useDawStore.getState().selection)];
}

export async function runDeleteClips(
  clipIds: readonly string[],
  ripple: boolean,
): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (!clipIds.length) {
    return { status: "disabled", reason: "No clip selected" };
  }
  if (!canSuggestStructuralFor(s)) {
    return { status: "disabled", reason: "Structural edits not allowed" };
  }
  const project = s.projectEditBasis();
  const known = new Set(
    project
      ? Object.values(project.clips.tracks)
          .flat()
          .map((clip) => clip.id)
      : [],
  );
  if (!project || clipIds.some((id) => !known.has(id))) {
    return { status: "disabled", reason: "Unknown clip" };
  }
  try {
    const outcome = ripple
      ? await rippleDeleteClips(s.projectPath, [...clipIds])
      : {
          undo: await deleteClips(s.projectPath, [...clipIds]),
          droppedChapterTitles: [],
        };
    if (!inProject(s)) return { status: "ok" };
    const store = useDawStore.getState();
    // Another clip may have been picked, or added, while these were being deleted.
    const picked = selectedClipIdsOf(store.selection);
    if (picked.length > 0 && picked.every((id) => clipIds.includes(id)))
      store.setSelection(null, null);
    store.announceStatus(
      toastCopy("edit.clipsDeleted", ripple, clipIds.length),
      {
        undo: outcome.undo,
        kind: "delete",
        ...(outcome.droppedChapterTitles.length
          ? { droppedChapterTitles: outcome.droppedChapterTitles }
          : {}),
      },
    );
    return { status: "ok" };
  } catch (e) {
    const msg = errorMessage(e);
    if (inProject(s))
      useDawStore
        .getState()
        .announceStatus(toastCopy("action.failed", "Delete", msg), {
          tone: "error",
        });
    return { status: "disabled", reason: msg, told: true };
  }
}

function announceSolo(message: string): void {
  const s = useDawStore.getState();
  s.announceStatus(
    message,
    isGuestSession(s.projectPath, s.guestMode) ? {} : { toast: false },
  );
}

export function registerPrimaryEditingCommands(): void {
  registerCommand("edit.bladeCut", async (args, ctx) => {
    const raw = args.atTime;
    const atTime =
      raw === undefined || raw === null ? ctx.playheadSec : Number(raw);
    if (!Number.isFinite(atTime)) {
      return { status: "disabled", reason: "atTime must be a number" };
    }
    const s = useDawStore.getState();
    if (!s.project || !canSuggestStructuralFor(s)) {
      return { status: "disabled", reason: "Structural edits not allowed" };
    }
    const extra = Array.isArray(args.extraAtTimes)
      ? args.extraAtTimes.map(Number).filter(Number.isFinite)
      : [];
    const trackIds = Array.isArray(args.trackIds)
      ? args.trackIds.filter((id): id is string => typeof id === "string")
      : null;
    return runSplitAt(atTime, extra, trackIds, args.atRangeEdges === true);
  });

  registerCommand("create.menu", () =>
    openCreateMenu()
      ? { status: "ok" }
      : { status: "disabled", reason: "No track to create on" },
  );

  registerCommand("edit.clearSelection", (args) => {
    const s = useDawStore.getState();
    if (args.from === "script" || args.from === "bar") {
      if (args.from === "bar") s.setRangeArmed(false);
      clearScriptSelection(s);
      return { status: "ok" };
    }
    if (s.rangeArmed) {
      s.setRangeArmed(false);
      return { status: "ok" };
    }
    if (inspectorOpenFor(s.selection, s.inspectorKey)) {
      s.setInspectorOpen(false);
      return { status: "ok" };
    }
    s.setSelection(null, null);
    return { status: "ok" };
  });

  registerCommand("edit.rippleDelete", (args) =>
    runDeleteClips(resolveClipIds(args), true),
  );

  registerCommand("track.selectAll", () => {
    const s = useDawStore.getState();
    if (!s.project) {
      return { status: "disabled", reason: "No project" };
    }
    s.selectTracks(
      s.project.tracks.map((t) => t.id),
      null,
    );
    return { status: "ok" };
  });

  registerCommand("track.deselectAll", () => {
    const s = useDawStore.getState();
    if (!s.project) {
      return { status: "disabled", reason: "No project" };
    }
    if (s.selection?.kind === "track") {
      s.setSelection(null, null);
    }
    return { status: "ok" };
  });

  registerCommand("track.soloToggle", (args) => {
    const ids = resolveTrackIds(args);
    if (!ids.length) {
      return { status: "disabled", reason: "No track selected" };
    }
    const s = useDawStore.getState();
    const wasOn = anySolo(s.soloTracks);
    const solo = ids.some((id) => !s.soloTracks[id]);
    s.setSoloMap({
      ...ownHearing(s).soloTracks,
      ...Object.fromEntries(ids.map((id) => [id, solo])),
    });
    const on = anySolo(useDawStore.getState().soloTracks);
    if (ids.length > 1 && on) {
      announceSolo(soloSeveralAnnouncement(ids.length, solo));
    } else if (on !== wasOn) {
      announceSolo(on ? SOLO_ON_ANNOUNCEMENT : SOLO_OFF_ANNOUNCEMENT);
    }
    return { status: "ok" };
  });

  registerCommand("track.clearSolo", () => {
    const s = useDawStore.getState();
    if (!anySolo(s.soloTracks)) {
      return { status: "disabled", reason: "No track is soloed" };
    }
    s.setSoloMap({});
    announceSolo(SOLO_OFF_ANNOUNCEMENT);
    return { status: "ok" };
  });
}

export function registerClipboardCommands(): void {
  registerCommand("edit.copy", (_args) => {
    const s = useDawStore.getState();
    if (!s.project) {
      return { status: "disabled", reason: "No project" };
    }
    const project = s.projectEditBasis();
    const apart = project && wordsApart(project, s.selection);
    if (apart) {
      // Said aloud, because the clipboard still holds what was copied before.
      s.announceStatus(apart, { tone: "error" });
      return { status: "disabled", reason: apart, told: true };
    }
    if (
      project &&
      s.selection?.kind === "range" &&
      !rangeIsCurrent(project, s.selection.target)
    ) {
      return {
        status: "disabled",
        reason: "Selected audio changed. Select the range again.",
      };
    }
    const payload = project
      ? payloadFromSelection(project, s.selection, "copy")
      : null;
    if (!payload) {
      return { status: "disabled", reason: "Nothing to copy" };
    }
    setClipboard(payload);
    if (payload.plainText !== undefined && typeof navigator !== "undefined") {
      void navigator.clipboard?.writeText?.(payload.plainText).catch(() => {});
    }
    s.announceStatus(
      toastCopy(
        "edit.copiedDuration",
        payload.timelineEnd - payload.timelineStart,
      ),
    );
    return { status: "ok" };
  });

  registerCommand("edit.cut", async (args) => {
    const held = useDawStore.getState();
    if (
      held.selection?.kind === "range" ||
      held.selection?.kind === "transcriptRange"
    )
      return runRangeAction("cut");
    const s = useDawStore.getState();
    if (
      "clipId" in args &&
      (typeof args.clipId !== "string" ||
        s.selection?.kind !== "clip" ||
        s.selection.id !== args.clipId)
    ) {
      return { status: "disabled", reason: "Selected clip changed" };
    }
    if (
      !canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities) ||
      !s.project
    ) {
      return { status: "disabled", reason: "Cut not allowed" };
    }
    const project = s.projectEditBasis();
    const payload =
      project && s.selection?.kind === "clip"
        ? payloadFromSelection(project, s.selection, "cut")
        : null;
    if (s.selection?.kind !== "clip" || !payload) {
      return { status: "disabled", reason: "Nothing to cut" };
    }
    setClipboard(payload);
    if (payload.plainText !== undefined && typeof navigator !== "undefined") {
      void navigator.clipboard?.writeText?.(payload.plainText).catch(() => {});
    }
    try {
      const { undo, droppedChapterTitles } = await rippleDeleteClips(
        s.projectPath,
        [...selectedClipIdsOf(s.selection)],
      );
      if (!inProject(s)) return { status: "ok" };
      const store = useDawStore.getState();
      store.setSelection(null, null);
      store.announceStatus(toastCopy("edit.cutToClipboard"), {
        undo,
        kind: "cut",
        ...(droppedChapterTitles.length ? { droppedChapterTitles } : {}),
      });
      return { status: "ok" };
    } catch (e) {
      const msg = errorMessage(e);
      if (inProject(s))
        useDawStore
          .getState()
          .announceStatus(toastCopy("action.failed", "Cut", msg), {
            tone: "error",
          });
      return { status: "disabled", reason: msg, told: true };
    }
  });

  registerCommand("edit.paste", async (args) => {
    const s = useDawStore.getState();
    if (
      !canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities) ||
      !s.project
    ) {
      return { status: "disabled", reason: "Paste not allowed" };
    }
    const clip = getClipboard();
    if (!clip) {
      return { status: "disabled", reason: "Clipboard empty" };
    }
    const held = args.atTime !== undefined && args.atTime !== null;
    const at = held ? Number(args.atTime) : s.playheadSec;
    if (!Number.isFinite(at)) {
      return { status: "disabled", reason: "atTime must be a number" };
    }
    const duration = clip.timelineEnd - clip.timelineStart;
    const roles = new Map(s.project.tracks.map((t) => [t.id, t.role]));
    // Music or an effect on its own goes over the playhead; the show doesn't move for it.
    const over =
      clip.extracts.length > 0 &&
      clip.extracts.every((e) =>
        ["music", "sfx"].includes(roles.get(e.track_id) ?? ""),
      );
    if (over && replacesBetween(s.project, clip, at)) {
      return {
        status: "disabled",
        reason:
          "Other clips lie between these here and would be replaced. Paste somewhere free, or copy one clip at a time.",
      };
    }
    try {
      const undo =
        clip.mode === "cut" || clip.extracts.length > 0
          ? await pasteSegment(
              s.projectPath,
              at,
              duration,
              clip.extracts as unknown as Array<Record<string, unknown>>,
              over ? "gap" : "ripple",
              clip.levels,
            )
          : await duplicateSegment(
              s.projectPath,
              clip.timelineStart,
              clip.timelineEnd,
              at,
            );
      if (!inProject(s)) return { status: "ok" };
      useDawStore
        .getState()
        .announceStatus(
          toastCopy("edit.pasted", held ? formatTime(at) : null),
          { undo },
        );
      return { status: "ok" };
    } catch (e) {
      const msg = errorMessage(e);
      if (inProject(s))
        useDawStore
          .getState()
          .announceStatus(toastCopy("action.failed", "Paste", msg), {
            tone: "error",
          });
      return { status: "disabled", reason: msg, told: true };
    }
  });
}

export function registerClipMoveCommands(): void {
  const moveFocusAmongStops = (direction: 1 | -1): ExecuteResult =>
    focusAdjacentStop(direction)
      ? { status: "ok" }
      : { status: "disabled", reason: "Focus a clip or suggestion first" };
  const acrossLanes = (direction: 1 | -1): ExecuteResult =>
    focusAcrossLanes(direction)
      ? { status: "ok" }
      : { status: "disabled", reason: "No lane that way" };
  const jumpAlongLane = (direction: 1 | -1): ExecuteResult =>
    focusLaneJump(direction)
      ? { status: "ok" }
      : { status: "disabled", reason: "Focus a clip or suggestion first" };
  registerCommand("timeline.focusLaneBelow", () => acrossLanes(1));
  registerCommand("timeline.focusLaneAbove", () => acrossLanes(-1));
  registerCommand("timeline.focusLaterItem", () => jumpAlongLane(1));
  registerCommand("timeline.focusEarlierItem", () => jumpAlongLane(-1));
  registerCommand("timeline.focusNextHandle", () => moveFocusAmongStops(1));
  registerCommand("timeline.focusPreviousHandle", () =>
    moveFocusAmongStops(-1),
  );

  registerCommand("edit.trimClipEdge", (args, ctx) => {
    if (!ctx.canApplyPass12)
      return { status: "disabled", reason: "Edits not allowed" };
    return runFocusedClipHandle("trim", args);
  });

  registerCommand("edit.rollClipJoin", () => {
    return {
      status: "disabled",
      reason: "Use the Seam diamond on the timeline or the Script's seam pill",
    };
  });

  registerCommand("edit.setClipFade", (args, ctx) => {
    if (!ctx.canApplyPass12)
      return { status: "disabled", reason: "Edits not allowed" };
    return runFocusedClipHandle("fade", args);
  });

  registerCommand("edit.setClipGain", () => {
    return {
      status: "disabled",
      reason: "Use the Gain field in the clip inspector",
    };
  });

  registerCommand("edit.setClipAutoReduction", () => {
    return {
      status: "disabled",
      reason: "Use the Auto reduction switch in the clip inspector",
    };
  });

  registerCommand("edit.setClipJoin", () => {
    return {
      status: "disabled",
      reason: "Use the Seam bar or the join controls in the clip inspector",
    };
  });

  registerCommand("edit.moveClips", async (args) => {
    const scope = documentScope();
    return enqueueTrackMutate(async () => {
      if (!isCurrentDocumentScope(scope))
        return { status: "disabled", reason: "The episode changed" };
      const s = useDawStore.getState();
      if (
        args.placementToken !== undefined &&
        (typeof args.placementToken !== "number" ||
          !clipPlacementIsCurrent(args.placementToken))
      ) {
        return {
          status: "disabled",
          reason: "The clip placement changed. Try the move again.",
        };
      }
      if (s.joinMutationInFlight) {
        return {
          status: "disabled",
          reason: "Wait for the join change to finish",
        };
      }
      if (!canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities)) {
        return { status: "disabled", reason: "Edits not allowed" };
      }
      const previous = s.projectEditBasis();
      if (!previous) {
        return { status: "disabled", reason: "No project" };
      }
      const raw = args.clips;
      if (!Array.isArray(raw) || raw.length === 0) {
        return { status: "disabled", reason: "clips must be a non-empty list" };
      }
      const clips: Array<{
        clip_id: string;
        timeline_start: number;
        track_id: string;
      }> = [];
      for (const item of raw) {
        if (!item || typeof item !== "object") {
          return {
            status: "disabled",
            reason: "each clip move must be an object",
          };
        }
        const rec = item as Record<string, unknown>;
        if (
          typeof rec.clip_id !== "string" ||
          typeof rec.track_id !== "string" ||
          typeof rec.timeline_start !== "number" ||
          !Number.isFinite(rec.timeline_start)
        ) {
          return { status: "disabled", reason: "invalid clip move" };
        }
        clips.push({
          clip_id: rec.clip_id,
          timeline_start: rec.timeline_start,
          track_id: rec.track_id,
        });
      }
      const existing = new Set(
        Object.values(previous.clips.tracks)
          .flat()
          .map((clip) => clip.id),
      );
      if (
        clips.some(
          (clip) =>
            !existing.has(clip.clip_id) ||
            !previous.tracks.some((track) => track.id === clip.track_id),
        )
      ) {
        return { status: "disabled", reason: "Unknown clip or track" };
      }
      const seqAtStart = currentDocumentSeq();
      // The command begins its draft before it first awaits, so showing the
      // drafts now shows the move at once.
      const sending = moveClips(
        s.projectPath,
        clips,
        parseHistoryEntryId(args.timesHeadId),
      );
      redisplayDrafts();
      const optimistic = useDawStore.getState().project;
      const sel = s.selection;
      if (sel?.kind === "clip") {
        const moved = clips.find((c) => c.clip_id === sel.id);
        if (moved) {
          s.setSelection({ ...sel, trackId: moved.track_id }, null);
        }
      }
      try {
        const undo = await sending;
        if (!isCurrentDocumentScope(scope))
          return { status: "disabled", reason: "The episode changed" };
        useDawStore
          .getState()
          .announceStatus(toastCopy("edit.movedClips"), { undo });
        return { status: "ok" };
      } catch (e) {
        if (!isCurrentDocumentScope(scope))
          return { status: "disabled", reason: "The episode changed" };
        if (optimistic)
          revertOptimisticIfUnchanged(
            previous,
            seqAtStart,
            s.projectPath,
            optimistic,
          );
        const msg = errorMessage(e);
        useDawStore
          .getState()
          .announceStatus(toastCopy("action.failed", "Move", msg), {
            tone: "error",
          });
        return { status: "disabled", reason: msg };
      }
    });
  });
}
