import type { EditFacts, EditKind } from "../edit/editSelection";
import { envelopePointTime, trackHearSpan } from "../edit/hearSpan";
import { joinTypeChoices } from "../edit/joinType";
import {
  insertTargetOf,
  lastClipEndSec,
  replaceableSpan,
} from "../edit/pickupTarget";
import { resolveSelectionRange } from "../edit/rangeSelection";
import { seamById } from "../edit/seam";
import {
  SEGMENT_HOST_ONLY,
  SEGMENT_INSERT_HOST_ONLY,
  segmentSelectionOf,
} from "../edit/segmentSelection";
import {
  canApplyPass12,
  canManageProjects,
  hasShareCapability,
} from "../shareMode";
import { useDawStore } from "../state/dawStore";
import {
  inspectorOpenFor,
  selectedClipIdsOf,
  selectedTrackIdsOf,
} from "../state/selection";
import type { BarItem, SPLIT_OPTIONS_ARG } from "../system/actionBarSlots";
import { type BarId, resolveBar } from "../system/editActionSets";
import { BUSY_REASON } from "../ui/disabledReason";
import { joinModeOf } from "../utils/editMarkerRegistry";
import {
  oneWordOf,
  wordSelection,
  wordSelectionOf,
} from "../utils/rangeSelect";
import {
  siblingSplitLanes,
  speakerLaneMoveTarget,
} from "../utils/speakerSplit";
import { toastCopy } from "../utils/toastCatalog";
import { bounceRunning, exportBusyReason } from "./bounceRunnerHandle";
import { bleedKeepReason } from "./clipBleed";
import { runDeleteClips } from "./editing";
import {
  approveSocial,
  commentVerb,
  exportVerb,
  openTrackLevel,
  removeMarker,
  resolveComment,
  runMuteVerb,
  setJoinType,
  smoothJoins,
} from "./editVerbActions";
import {
  currentEditFacts,
  currentSeam,
  type DawState,
  disabled,
  editFactsOf,
  HEAR_PAD_SEC,
  LEVEL_ONE_TRACK,
  MARKER_HEAR_SEC,
  moveToSpeakerReason,
  moveTrackReason,
  OK,
  RESTORE_IGNORED_LABEL,
  SAVING_SHOT,
  SMOOTH_ONE_TRACK,
  selectedPendingId,
  splitPlan,
  trackRemoveReason,
  type VerbArg,
  withFacts,
} from "./editVerbFacts";
import {
  decidePending,
  hearSide,
  inspectPending,
  keepVerb,
  pendingVerbReason,
  seekPending,
} from "./editVerbPending";
import { registerCommand } from "./execute";
import { fixTextAvailability } from "./fixTextAvailability";
import { pendingBarWords } from "./pendingDecision";
import { playSpan } from "./playSpan";
import { executePointerCommand } from "./pointer";
import {
  armRangeDraft,
  PLAY_FULL_MIX_LABEL,
  rangeActionDescriptors,
  runRangeAction,
} from "./rangeActions";
import { openRecordWith, recordBarItem, recordOver } from "./recordVerbs";
import { announceRefusal } from "./refusal";
import { removeComment, removeOverlay, removeSocial } from "./removeSelected";
import {
  appliedMuteKeepReason,
  EDITING_OFF_REASON,
  hearAcross,
  hearAppliedMute,
  seamKeepReason,
} from "./seamCommands";
import { requestInlineEdit } from "./transcriptWord";
import type { ExecuteResult } from "./types";
import { wordsRestoreAvailability } from "./wordsRestoreAvailability";
import { wordUnderPlayhead } from "./wordUnderPlayhead";

export { currentEditFacts, editFactsOf, splitPlan };

const OPTIONS_ARG: typeof SPLIT_OPTIONS_ARG = "options";

function joinTypeItem(s: DawState): BarItem | null {
  const { project, selection } = s;
  if (
    !project ||
    selection?.kind !== "seam" ||
    !canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities)
  )
    return null;
  const seam = seamById(project, selection.id);
  if (!seam?.abuts) return null;
  const mode = joinModeOf(seam.right);
  return {
    id: "joinType",
    ...(s.joinMutationInFlight ? { disabledReason: BUSY_REASON } : {}),
    options: joinTypeChoices(seam).map((option) => ({
      ...option,
      pressed: option.value === mode,
    })),
  };
}

async function hearVerb(facts: EditFacts): Promise<ExecuteResult> {
  switch (facts.kind) {
    case "words":
    case "range":
      return executePointerCommand("range.play");
    case "clip":
      return facts.span
        ? playSpan(facts.span.start, facts.span.end, 0)
        : disabled("Select a clip to hear it");
    case "overlay":
      return facts.span
        ? playSpan(facts.span.start, facts.span.end, 0)
        : disabled("This overlay is gone");
    case "seam": {
      const seam = currentSeam();
      return seam ? hearAcross(seam) : disabled("This seam is gone");
    }
    case "appliedMute":
      return hearAppliedMute(facts.span, HEAR_PAD_SEC);
    case "chapter":
    case "social":
    case "comment":
      return facts.span
        ? playSpan(facts.span.start, facts.span.start + MARKER_HEAR_SEC, 0)
        : disabled("Nothing to hear here");
    case "suggestion":
      return hearSide(facts, null);
    case "track": {
      const s = useDawStore.getState();
      const span = trackHearSpan(
        s.project,
        selectedTrackIdsOf(s.selection),
        s.playheadSec,
      );
      return span
        ? playSpan(span.start, span.end, 0)
        : disabled("This track has no audio to hear");
    }
    case "envelopePoint": {
      const s = useDawStore.getState();
      const at = envelopePointTime(s.project, s.selection);
      return at === null
        ? disabled("Nothing to hear here")
        : playSpan(Math.max(0, at - HEAR_PAD_SEC), at + HEAR_PAD_SEC, 0);
    }
    default:
      return disabled("Nothing to hear here");
  }
}

async function runCutSelection(
  args: Record<string, unknown> = {},
): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  const selection = s.selection;
  if (typeof args.clipId === "string" && args.clipId)
    return runDeleteClips([args.clipId], false);
  const word = wordSelectionOf(args.word);
  if (word) {
    s.setSelection(word, null);
    return runRangeAction("cut");
  }
  switch (selection?.kind) {
    case "clip":
      return runDeleteClips([...selectedClipIdsOf(selection)], false);
    case "range":
    case "transcriptRange":
      return runRangeAction("cut");
    case "pending":
      return decidePending("approve", BUSY_REASON);
    case "chapter":
    case "envelopePoint":
      return removeMarker(selection);
    case "overlay":
      return removeOverlay(selection.id);
    default:
      if (!selection && s.isPlaying && s.stage === "edit")
        return selectWordUnderPlayhead();
      return disabled(
        selection
          ? "There is nothing to cut in this selection"
          : "No clip selected",
      );
  }
}

function selectWordUnderPlayhead(): ExecuteResult {
  const s = useDawStore.getState();
  const word = s.project
    ? wordUnderPlayhead(
        s.project,
        s.playheadSec,
        s.rangeDraft?.trackIds ?? null,
        s,
      )
    : null;
  if (!word) return disabled("No word under the playhead");
  s.stopFollow("local");
  s.setIsPlaying(false);
  s.setSelection(wordSelection(word), null);
  s.announceStatus(toastCopy("edit.selectedWord", word.text));
  return OK;
}

async function split(facts: EditFacts): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (!s.project) return disabled("No project loaded");
  const plan = splitPlan(facts, s.selection, s.project, s.playheadSec);
  if (typeof plan === "string") return disabled(plan);
  const atRangeEdges = facts.kind === "words" || facts.kind === "range";
  return executePointerCommand(
    "edit.bladeCut",
    atRangeEdges ? { ...plan, atRangeEdges } : plan,
  );
}

export async function recordHere(atSec?: number): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (!canManageProjects(s.projectPath))
    return disabled("Only the host can record");
  if (lastClipEndSec(s.project) === undefined)
    return executePointerCommand("stage.record");
  return openRecordWith(insertTargetOf(atSec ?? s.playheadSec, s.project));
}

export async function runMute(): Promise<ExecuteResult> {
  return runMuteVerb();
}

export async function runEditVerb(
  id: BarId,
  facts: EditFacts,
  arg?: VerbArg,
): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  const live = currentEditFacts(s);
  if (!live || live.kind !== facts.kind)
    return announceRefusal(disabled("The selection changed. Try again."));
  return announceRefusal(await dispatch(id, live, arg));
}

async function dispatch(
  id: BarId,
  facts: EditFacts,
  arg: VerbArg,
): Promise<ExecuteResult> {
  switch (id) {
    case "hear":
      return hearVerb(facts);
    case "seek":
      return seekPending(facts);
    case "hearBefore":
      return hearSide(facts, "current");
    case "hearAfter":
      return hearSide(facts, "suggested");
    case "cut":
      return executePointerCommand("edit.delete");
    case "shorten":
    case "lower":
      return decidePending("approve", BUSY_REASON);
    case "keep":
      return keepVerb(facts, BUSY_REASON);
    case "split":
      return split(facts);
    case "addChapter":
      return executePointerCommand("edit.addChapter");
    case "comment":
      return commentVerb(facts);
    case "fixText": {
      // A chapter's text is its Title field, the Inspector's first control.
      if (facts.kind === "chapter")
        return executePointerCommand("edit.inspect", { open: true });
      const word = oneWordOf(useDawStore.getState().selection);
      return word
        ? requestInlineEdit(word.trackId, word.sourceId ?? null, word.wordIndex)
        : disabled("Select one word to fix its text");
    }
    case "record":
      if (facts.kind === "words" || facts.kind === "range")
        return recordOver(facts);
      return recordHere();
    case "paste":
      return executePointerCommand("edit.paste");
    case "selectWord":
      return executePointerCommand("edit.selectWord");
    case "export":
      return exportVerb(facts, arg, OPTIONS_ARG);
    case "remove": {
      const selection = useDawStore.getState().selection;
      if (selection?.kind === "social") return removeSocial(selection.id);
      if (selection?.kind === "comment") return removeComment(selection.id);
      if (selection?.kind === "overlay") return removeOverlay(selection.id);
      if (selection?.kind === "track")
        return executePointerCommand("track.remove");
      return selection?.kind === "chapter" ||
        selection?.kind === "envelopePoint"
        ? removeMarker(selection)
        : disabled("Nothing to remove here");
    }
    case "more":
      return executePointerCommand("edit.more");
    case "inspect":
      return facts.kind === "suggestion"
        ? inspectPending()
        : executePointerCommand("edit.inspect");
    case "copy":
      return executePointerCommand("edit.copy");
    case "saveSegment":
      return executePointerCommand("segment.save");
    case "insertSegment":
      return executePointerCommand("segment.insert");
    case "fillRoomTone":
      return executePointerCommand("range.fillRoomTone");
    case "moveToSpeaker":
      return executePointerCommand("range.moveSpeakerLane", {
        toLaneId: arg,
      });
    case "adjustBounds":
      return facts.kind === "suggestion"
        ? inspectPending(true)
        : executePointerCommand("edit.inspect", { open: true });
    // The angles are the first thing in a shot's Inspector.
    case "angle":
    case "fade":
    case "moveToTrack":
      return executePointerCommand("edit.inspect", { open: true });
    case "joinType":
      return setJoinType(arg);
    case "markReviewed": {
      const selection = useDawStore.getState().selection;
      return selection?.kind === "shot"
        ? executePointerCommand("video.markReviewed", { shotId: selection.id })
        : disabled("Select a shot to mark it reviewed");
    }
    case "level":
      return facts.count > 1 ? disabled(LEVEL_ONE_TRACK) : openTrackLevel();
    case "moveTrackUp":
      return executePointerCommand("track.moveUp");
    case "moveTrackDown":
      return executePointerCommand("track.moveDown");
    case "smoothJoins":
      return smoothJoins();
    case "approve":
      return facts.kind === "suggestion"
        ? decidePending("approve", BUSY_REASON)
        : approveSocial();
    case "resolve":
      return resolveComment();
    default:
      // A mute is a More row of its own id.
      if ((id as string) === "mute") return executePointerCommand("edit.mute");
      return disabled("That action is not available here yet");
  }
}

// The bar draws what resolveBar says minus what is not wired yet, so no button is a dead end.
export const WIRED_VERBS: Readonly<Record<EditKind, readonly BarId[]>> = {
  playhead: [
    "selectWord",
    "split",
    "addChapter",
    "record",
    "paste",
    "export",
    "insertSegment",
  ],
  words: [
    "hear",
    "keep",
    "split",
    "comment",
    "fixText",
    "record",
    "more",
    "inspect",
  ],
  range: ["hear", "split", "comment", "record", "export", "more", "inspect"],
  clip: ["hear", "split", "comment", "cut", "more", "inspect"],
  seam: ["hear", "joinType", "keep", "comment", "inspect"],
  appliedMute: ["hear", "keep", "inspect"],
  suggestion: ["hearBefore", "hearAfter", "keep", "comment", "more", "inspect"],
  chapter: ["hear", "fixText", "remove", "inspect"],
  social: ["hear", "comment", "remove", "inspect"],
  comment: ["remove", "inspect"],
  track: ["hear", "export", "remove", "more", "inspect"],
  envelope: ["inspect"],
  envelopePoint: ["hear", "remove", "inspect"],
  bleed: ["hearBefore", "hearAfter", "keep", "inspect"],
  shot: ["angle", "markReviewed", "inspect"],
  overlay: ["hear", "remove", "inspect"],
};

const WIRED_MORE: ReadonlySet<string> = new Set([
  "mute",
  "copy",
  "saveSegment",
  "insertSegment",
  "moveToSpeaker",
  "fillRoomTone",
  "adjustBounds",
  "seek",
  "fade",
  "moveToTrack",
  "level",
  "moveTrackUp",
  "moveTrackDown",
  "smoothJoins",
]);

const WIRED_PRIMARY: ReadonlySet<string> = new Set([
  "cut",
  "shorten",
  "lower",
  "approve",
  "resolve",
]);

export function registerEditVerbCommands(): void {
  registerCommand("edit.delete", (args) => runCutSelection(args));
  registerCommand("edit.hear", () => withFacts((facts) => hearVerb(facts)));
  registerCommand("edit.hearBefore", () =>
    withFacts((facts) => hearSide(facts, "current")),
  );
  registerCommand("edit.hearAfter", () =>
    withFacts((facts) => hearSide(facts, "suggested")),
  );
  registerCommand("edit.keep", () =>
    withFacts((facts) => keepVerb(facts, BUSY_REASON)),
  );
  registerCommand("edit.split", () => withFacts((facts) => split(facts)));
  registerCommand("edit.mute", () => runMute());
  registerCommand("record.here", (args) => {
    const at = args.atTime;
    if (at === undefined || at === null) return recordHere();
    if (typeof at !== "number" || !Number.isFinite(at) || at < 0)
      return disabled("atTime must be a time");
    return recordHere(at);
  });
  registerCommand("edit.inspect", (args) => {
    const s = useDawStore.getState();
    if (!s.selection) return armRangeDraft();
    // open: true is a double-click, which never closes it
    s.setInspectorOpen(
      args.open === true || !inspectorOpenFor(s.selection, s.inspectorKey),
    );
    return OK;
  });
  registerCommand("segment.save", () => {
    const s = useDawStore.getState();
    if (!canManageProjects(s.projectPath)) return disabled(SEGMENT_HOST_ONLY);
    const found = segmentSelectionOf(s.project, s.selection);
    if (!found.ok) return disabled(found.reason);
    s.setSaveSegmentOpen(true);
    return OK;
  });
  registerCommand("segment.insert", () => {
    const s = useDawStore.getState();
    if (!canManageProjects(s.projectPath))
      return disabled(SEGMENT_INSERT_HOST_ONLY);
    s.setInsertSegmentOpen(true);
    return OK;
  });
  registerCommand("edit.more", () => {
    const s = useDawStore.getState();
    const facts = currentEditFacts(s);
    if (!facts) return disabled("No project loaded");
    if (barModelOf(facts, s).more.length === 0)
      return disabled("There are no more actions here");
    s.requestMore();
    return OK;
  });
}

type BarModel = {
  readonly leading: "scope" | "count" | null;
  readonly items: readonly BarItem[];
  readonly more: readonly BarItem[];
  readonly primary: (BarItem & { readonly disabledReason?: string }) | null;
};

export function barModelOf(
  facts: EditFacts,
  s: DawState,
  exporting: boolean = bounceRunning(),
  cancelReason: string | null = null,
): BarModel {
  const resolved = resolveBar(facts);
  const wired = WIRED_VERBS[facts.kind];
  const project = s.project;
  const rangeLike = facts.kind === "words" || facts.kind === "range";
  const resolution =
    project && rangeLike ? resolveSelectionRange(project, s.selection) : null;
  const target =
    resolution?.targets.length === 1 ? resolution.targets[0]! : null;
  const descriptors = resolution
    ? rangeActionDescriptors(s, target, resolution.refreshing)
    : [];
  const descriptor = (action: string) =>
    descriptors.find((d) => d.action === action);
  const readOnly = facts.role === "readOnly";
  const pendingId = selectedPendingId(s);
  const pendingEdit =
    facts.kind === "suggestion"
      ? project?.pending_edits.find((e) => e.id === pendingId)
      : undefined;
  const pendingWords = pendingEdit ? pendingBarWords(pendingEdit) : null;

  const items: BarItem[] = resolved.bar
    .filter((id) => readOnly || wired.includes(id))
    .filter(
      (id) =>
        id !== "fixText" ||
        facts.kind === "chapter" ||
        oneWordOf(s.selection) !== null,
    )
    .filter(
      (id) =>
        id !== "record" || !rangeLike || replaceableSpan(facts.span, project),
    )
    .map(
      (id) => (id === "joinType" ? joinTypeItem(s) : { id }) as BarItem | null,
    )
    .filter((item): item is BarItem => item !== null)
    .map((item): BarItem => {
      const { id } = item;
      const guestMix =
        id === "hear" && descriptor("play")?.label === PLAY_FULL_MIX_LABEL;
      if (guestMix) return { id, label: PLAY_FULL_MIX_LABEL };
      if (
        id === "comment" &&
        s.guestMode &&
        !hasShareCapability(s.shareCapabilities, "comment")
      )
        return { id, disabledReason: "This share cannot add comments" };
      if (id === "keep" && facts.kind === "seam") {
        const reason = seamKeepReason(s);
        return reason ? { id, disabledReason: reason } : item;
      }
      if (id === "keep" && facts.kind === "words") {
        return typeof facts.keep === "object" && facts.keep !== null
          ? { id, disabledReason: facts.keep.disabled }
          : item;
      }
      if (id === "keep" && facts.kind === "appliedMute") {
        const reason = appliedMuteKeepReason(s);
        return reason ? { id, disabledReason: reason } : item;
      }
      if (id === "keep" && facts.kind === "suggestion") {
        const reason = pendingVerbReason(facts, s, BUSY_REASON);
        return {
          id,
          label: pendingWords?.reject ?? "Keep",
          ...(reason ? { disabledReason: reason } : {}),
        };
      }
      if (id === "fixText" && facts.kind !== "chapter") {
        const available = fixTextAvailability(s);
        return available.ok ? item : { id, disabledReason: available.reason };
      }
      if (id === "keep" && facts.kind === "bleed") {
        const reason = bleedKeepReason();
        return reason ? { id, disabledReason: reason } : item;
      }
      if (id === "markReviewed") {
        const saving =
          s.selection?.kind === "shot" &&
          s.programSession?.inFlightShotIds.includes(s.selection.id);
        return saving ? { id, disabledReason: SAVING_SHOT } : item;
      }
      if (id === "remove" && facts.kind === "track") {
        const reason = trackRemoveReason(facts);
        return reason ? { id, disabledReason: reason } : item;
      }
      if (id === "record") return recordBarItem(facts, rangeLike);
      if (id === "export") {
        if (exporting)
          return {
            id,
            label: "Cancel export",
            pressed: true,
            icon: "square",
            ...(cancelReason ? { disabledReason: cancelReason } : {}),
          };
        const reason =
          exportBusyReason(s.activityJob) ?? descriptor("bounce")?.reason;
        return reason ? { id, disabledReason: reason } : item;
      }
      return item;
    });

  const more: BarItem[] = [];
  for (const id of resolved.more) {
    if (!WIRED_MORE.has(id)) continue;
    if (id === "mute") {
      if (facts.kind === "clip" && selectedClipIdsOf(s.selection).length !== 1)
        continue;
      const d = descriptor("mute");
      const restore =
        facts.kind === "words" ? wordsRestoreAvailability(s) : null;
      const label = restore
        ? RESTORE_IGNORED_LABEL
        : d && d.label !== "Mute"
          ? d.label
          : null;
      const reason = restore ? restore.reason : d?.reason;
      more.push({
        id,
        ...(label ? { label } : {}),
        ...(reason ? { disabledReason: reason } : {}),
      });
    } else if (id === "moveTrackUp" || id === "moveTrackDown") {
      const reason = moveTrackReason(id === "moveTrackUp");
      more.push(reason ? { id, disabledReason: reason } : { id });
    } else if (id === "level") {
      // A view-only link still opens the details, where the Level field says why it is read-only.
      more.push(
        facts.count > 1 ? { id, disabledReason: LEVEL_ONE_TRACK } : { id },
      );
    } else if (id === "smoothJoins") {
      const reason = !canApplyPass12(
        s.projectPath,
        s.guestMode,
        s.shareCapabilities,
      )
        ? EDITING_OFF_REASON
        : facts.count > 1
          ? SMOOTH_ONE_TRACK
          : null;
      more.push(reason ? { id, disabledReason: reason } : { id });
    } else if (id === "saveSegment") {
      const found = segmentSelectionOf(project ?? null, s.selection);
      more.push(found.ok ? { id } : { id, disabledReason: found.reason });
    } else if (id === "fillRoomTone") {
      const reason = descriptor("fillRoomTone")?.reason;
      more.push(reason ? { id, disabledReason: reason } : { id });
    } else if (id === "moveToSpeaker") {
      const move = project ? speakerLaneMoveTarget(project, target) : null;
      if (!move || !project) continue;
      const reason = moveToSpeakerReason(project, move, target, s, BUSY_REASON);
      for (const lane of siblingSplitLanes(project.tracks, move.fromLaneId)) {
        more.push({
          id,
          arg: lane.id,
          label: `Move to ${lane.label || lane.id}`,
          ...(reason ? { disabledReason: reason } : {}),
        });
      }
    } else {
      more.push({ id });
    }
  }
  const at = items.findIndex((item) => item.id === "more");
  if (!more.length && at >= 0) items.splice(at, 1);

  let primary: BarModel["primary"] = null;
  const id = resolved.primary;
  if (id && WIRED_PRIMARY.has(id)) {
    const cut = rangeLike ? descriptor("cut") : undefined;
    const reason =
      cut?.reason ??
      (facts.kind === "suggestion"
        ? pendingVerbReason(facts, s, BUSY_REASON)
        : facts.kind === "comment" && !canManageProjects(s.projectPath)
          ? "Only the host can resolve a comment"
          : undefined);
    const label =
      id === "approve" && pendingWords?.accept === "Leave"
        ? "Leave"
        : cut && cut.label !== "Cut"
          ? cut.label
          : undefined;
    primary = {
      id,
      ...(label ? { label } : {}),
      ...(reason ? { disabledReason: reason } : {}),
    };
  }
  return { leading: resolved.leading, items, more, primary };
}
