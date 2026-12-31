import { replyHistoryHead, submitDocumentCommand } from "../api/documentEdits";
import { hostFetch } from "../api/documentTransport";
import { apiSend } from "../api/http";
import { commentDraftFromRange } from "../comments/commentAnchor";
import { pendingDocumentRecovery } from "../document/applyDocumentUpdate";
import { documentAuthority, documentScope } from "../document/authorityState";
import { snapshotFromResult } from "../document/projectPatch";
import { readNow } from "../document/timesHead";
import { setClipboard } from "../edit/clipboard";
import { exportRequestNow } from "../edit/exportRange";
import {
  chosenInScript,
  cutClosesTime,
  type RangeResolution,
  rangeIsCurrent,
  resolveSelectionRange,
  seedRangeDraft,
  TRANSCRIPT_REFRESHING,
} from "../edit/rangeSelection";
import { roomToneGaps } from "../edit/roomToneGaps";
import { clipboardOf } from "../edit/selectionClipboard";
import {
  hasShareCapability,
  isShareProjectKey,
  rangeEditMode,
  shareTokenFromKey,
} from "../shareMode";
import type { AfterCut } from "../state/afterCutSlice";
import { useDawStore } from "../state/dawStore";
import { hostCauseNow } from "../state/hostReach";
import { isRangeSelection } from "../state/selection";
import { RECORD_NO_PLAYER_REASON } from "../state/transportAvailability";
import { episodeTransportBlocked } from "../state/transportSlice";
import type { DawState } from "../state/types";
import { DocumentCommand } from "../types/documentCommands.generated";
import type { ExactRangeTarget } from "../types/project";
import { ApiError, errorMessage, readApiError } from "../utils/apiError";
import { editOffReason } from "../utils/pausedShares";
import { siblingSplitLanes } from "../utils/speakerSplit";
import { toastCopy } from "../utils/toastCatalog";
import { scriptBodyFocused, WAIT_MS } from "./afterCutWindow";
import { startBounce } from "./bounceRunnerHandle";
import { openCommentDraft } from "./comments";
import { cutToastOf, selectedWordsOf } from "./cutToastHost";
import { registerCommand } from "./execute";
import { commandLabel } from "./labels";
import { peerSpeechCutLine } from "./peerSpeechCut";
import { rememberConsumedRange } from "./rangeUndo";
import { submitRangeEdit } from "./submitRangeEdit";
import type { ExecuteResult } from "./types";
import { noteWaitingRangeEdit } from "./waitingRangeEdits";

export const PLAY_DENIED_REASON = "This share cannot play audio";

export type RangeAction =
  "play" | "cut" | "mute" | "fillRoomTone" | "comment" | "bounce";
export const RANGE_ACTIONS: RangeAction[] = [
  "play",
  "cut",
  "mute",
  "fillRoomTone",
  "comment",
  "bounce",
];
export type RangeDescriptor = {
  action: RangeAction;
  commandId: string;
  label: string;
  reason: string | null;
};

export type RangeActionContext = Pick<
  DawState,
  | "project"
  | "projectPath"
  | "guestMode"
  | "shareCapabilities"
  | "frozenReview"
  | "rangeBusy"
  | "joinMutationInFlight"
  | "selection"
>;

const PUBLISHED_COPY_REASON =
  "This is a published copy. Ask the host for the latest version to suggest cuts.";
const PUBLISHED_RANGE_PLAY_REASON =
  "This is a published copy. Ask the host for a live link to play a range.";

export const PLAY_FULL_MIX_LABEL = "Play full mix";

export function rangeActionDescriptors(
  state: RangeActionContext,
  target: ExactRangeTarget | null,
  refreshing?: true,
): RangeDescriptor[] {
  const guest =
    isShareProjectKey(state.projectPath) || state.guestMode !== null;
  const mode = rangeEditMode(
    state.projectPath,
    state.shareCapabilities,
    state.frozenReview,
  );
  const noRangeReason = refreshing ? TRANSCRIPT_REFRESHING : "Choose a range";
  const base = !target
    ? noRangeReason
    : !state.project
      ? "Open a project"
      : state.rangeBusy
        ? "Range action in progress"
        : state.joinMutationInFlight
          ? "Wait for the join edit"
          : !rangeIsCurrent(state.project, target)
            ? "Selected audio changed. Select the range again."
            : null;
  return RANGE_ACTIONS.map((action) => {
    let reason = base;
    if (!reason && (action === "cut" || action === "mute")) {
      if (mode === "none")
        reason = state.frozenReview
          ? PUBLISHED_COPY_REASON
          : editOffReason(state.projectPath, "This share cannot suggest edits");
      else if (!target?.clips.length) reason = "No audible media in this range";
    }
    if (!reason && action === "fillRoomTone") {
      if (mode !== "edit")
        reason = editOffReason(
          state.projectPath,
          "Only editors can fill room tone",
        );
      else if (
        !state.project ||
        !target ||
        !roomToneGaps(state.project, target).length
      )
        reason = "No gap between clips in this range";
    }
    if (!reason && action === "bounce" && guest)
      reason = "Only the host can export selected tracks";
    if (!reason && action === "play" && guest) {
      if (!hasShareCapability(state.shareCapabilities, "play"))
        reason = PLAY_DENIED_REASON;
      else if (state.frozenReview) reason = PUBLISHED_RANGE_PLAY_REASON;
    }
    if (
      !reason &&
      action === "comment" &&
      guest &&
      !hasShareCapability(state.shareCapabilities, "comment")
    )
      reason = "This share cannot add comments";
    const commandId = `range.${action}`;
    const short = commandLabel(commandId, "short");
    const label =
      (action === "cut" || action === "mute") && mode !== "edit"
        ? `Suggest ${short.toLowerCase()}`
        : action === "play" && guest
          ? PLAY_FULL_MIX_LABEL
          : short;
    return { action, commandId, label, reason };
  });
}

let previewUrl: string | null = null;

function resolveRangeAction(action: RangeAction, override?: ExactRangeTarget) {
  const state = useDawStore.getState();
  const resolved: RangeResolution = override
    ? { targets: [override], reason: null }
    : state.project
      ? resolveSelectionRange(state.project, state.selection)
      : { targets: [], reason: "Open a project" };
  const target = resolved.targets.length === 1 ? resolved.targets[0]! : null;
  const descriptor = rangeActionDescriptors(
    state,
    target,
    resolved.refreshing,
  ).find((d) => d.action === action)!;
  const reason =
    descriptor.reason ??
    (target && state.project
      ? null
      : (resolved.reason ?? "Choose the audible occurrence"));
  return { state, target, reason };
}

export function rangeActionReason(action: RangeAction): string | null {
  return resolveRangeAction(action).reason;
}

export async function runRangeAction(
  action: RangeAction,
  override?: ExactRangeTarget,
): Promise<ExecuteResult> {
  const { state, target, reason } = resolveRangeAction(action, override);
  if (reason || !target || !state.project)
    return {
      status: "disabled",
      reason: reason ?? "Choose the audible occurrence",
    };
  if (action === "comment") {
    openCommentDraft(commentDraftFromRange(target));
    return { status: "ok" };
  }
  if (action === "bounce") {
    const made = exportRequestNow(
      state.project,
      { intervals: target.intervals, trackIds: target.track_ids },
      state.soloTracks,
    );
    return made.ok
      ? startBounce(made.request)
      : { status: "disabled", reason: made.reason };
  }
  state.setRangeBusy(true);
  const epoch = state.projectEpoch;
  const selection = state.selection;
  let pendingAfterCut: AfterCut | null = null;
  try {
    if (action === "fillRoomTone")
      return await fillRoomToneInRange(
        state.projectPath,
        state.project,
        target,
        epoch,
        selection,
      );
    if (action === "cut" || action === "mute") {
      const editVisit = state.editVisit;
      const applies =
        rangeEditMode(
          state.projectPath,
          state.shareCapabilities,
          state.frozenReview,
        ) === "edit";
      const cutToast =
        action === "cut" && applies && selection?.kind === "transcriptRange"
          ? cutToastOf(state.project, selection, target, epoch)
          : null;
      const closesTime =
        action === "cut" && !override && cutClosesTime(selection);
      const { tracks } = state.project;
      const splitWords =
        action === "mute" &&
        !override &&
        chosenInScript(selection) &&
        target.track_ids.some((id) => siblingSplitLanes(tracks, id).length > 0);
      const baseHead = state.project.history?.head_id ?? null;
      const holdUntil = cutToast && !cutToast.follow ? 0 : Date.now() + WAIT_MS;
      const nextAfterCut: AfterCut | null =
        cutToast?.follow && selection?.kind === "transcriptRange"
          ? {
              ...cutToast.follow,
              fromSec: target.intervals[0]!.start,
              head: baseHead,
              baseHead,
              epoch,
              focused: scriptBodyFocused(),
              holdUntil,
              selected: null,
              at: null,
              startedAt: null,
              direction: null,
            }
          : null;
      if (state.afterCut) {
        state.setAfterCut({ ...state.afterCut, holdUntil });
      } else if (
        nextAfterCut?.focused &&
        editVisit !== null &&
        state.shellBreakpoint !== "phone" &&
        !override
      ) {
        pendingAfterCut = { ...nextAfterCut, holdTabOnly: true };
        state.setAfterCut(pendingAfterCut);
      }
      const offlineAtSend = navigator.onLine === false;
      const knownRecords = new Set(
        state.project.applied_edits.records.map((record) => record.id),
      );
      const result = await submitRangeEdit(
        action,
        [target],
        closesTime ? "ripple" : "gap",
        splitWords,
      );
      const live = useDawStore.getState();
      if (live.projectEpoch !== epoch) return { status: "ok" };
      if (action === "cut" && applies && result.type === "Applied") {
        const cut = clipboardOf(state.project, target.intervals, {
          mode: "cut",
          trackIds: target.track_ids,
        });
        if (cut) setClipboard(cut);
      }
      if (result.queued === true) {
        const suggestion =
          !applies || (isShareProjectKey(state.projectPath) && offlineAtSend);
        const picked =
          selection?.kind === "transcriptRange"
            ? selectedWordsOf(state.project, selection)
            : null;
        if (picked && typeof result.command_id === "string") {
          noteWaitingRangeEdit(result.command_id, {
            projectPath: state.projectPath,
            epoch,
            verb: action,
            suggestion,
            keys: picked.keys,
          });
          if (live.selection === selection) live.setSelection(null, null);
        }
        const shareToken = shareTokenFromKey(state.projectPath);
        const cause = shareToken
          ? hostCauseNow(shareToken)
          : navigator.onLine === false
            ? "device"
            : null;
        const subject = picked
          ? `"${picked.text}"`
          : selection?.kind === "clip"
            ? "this clip"
            : "this range";
        live.announceStatus(
          toastCopy("range.kept", action, subject, suggestion, cause),
          { tone: "error" },
        );
      } else {
        if (live.selection === selection) live.setSelection(null, null);
        if (
          action === "cut" &&
          applies &&
          !override &&
          result.type === "Applied" &&
          selection?.kind === "transcriptRange"
        )
          strikeUntilTranscriptLands(state.project, selection);
        if (
          action === "cut" &&
          applies &&
          !override &&
          result.type === "Applied"
        )
          rememberConsumedRange(replyHistoryHead(result), selection);
        const peerLine =
          result.type === "Applied" && applies && closesTime
            ? peerSpeechCutLine(
                useDawStore.getState().project?.applied_edits.records ?? [],
                knownRecords,
                target.track_ids,
              )
            : null;
        const applied = peerLine
          ? `${toastCopy("range.applied", action)} · ${peerLine}`
          : toastCopy("range.applied", action);
        const shown =
          result.type === "Applied" && cutToast
            ? peerLine
              ? { ...cutToast, message: `${cutToast.message} · ${peerLine}` }
              : cutToast
            : null;
        const current = useDawStore.getState();
        if (
          editVisit !== null &&
          current.editVisit === editVisit &&
          (pendingAfterCut === null || current.afterCut === pendingAfterCut)
        ) {
          const seq =
            typeof result.server_seq === "number"
              ? result.server_seq
              : snapshotFromResult(result)?.server_seq;
          current.setAfterCut(
            shown &&
              nextAfterCut &&
              (seq === undefined ||
                seq >= documentAuthority.editHeadChangeSeq) &&
              current.selection === null &&
              live.shellBreakpoint !== "phone"
              ? {
                  ...nextAfterCut,
                  head: replyHistoryHead(result),
                  holdUntil: Date.now() + WAIT_MS,
                }
              : null,
          );
        }
        live.announceStatus(
          shown
            ? shown.message
            : applies
              ? applied
              : toastCopy("range.suggestionSent"),
          applies
            ? {
                undo: replyHistoryHead(result),
                action: shown?.action,
                ...(action === "cut" ? { kind: "cut" as const } : {}),
              }
            : {},
        );
      }
      return { status: "ok" };
    }
    const init = {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target, action }),
    };
    const response = isShareProjectKey(state.projectPath)
      ? await apiSend(state.projectPath, { guest: "/daw/range-audio" }, init)
      : await hostFetch(
          `/api/range-audio?path=${encodeURIComponent(state.projectPath)}`,
          init,
        );
    if (!response.ok) throw new Error(await readApiError(response));
    const blob = await response.blob();
    const live = useDawStore.getState();
    if (
      live.projectEpoch !== epoch ||
      live.selection !== selection ||
      !live.project ||
      !rangeIsCurrent(live.project, target)
    ) {
      const reason = "Selection changed while audio was prepared";
      if (live.projectEpoch === epoch) {
        live.announceStatus(reason, { tone: "error" });
        return { status: "disabled", reason, told: true };
      }
      return { status: "disabled", reason };
    }
    if (episodeTransportBlocked(live)) {
      return { status: "disabled", reason: RECORD_NO_PLAYER_REASON };
    }
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = URL.createObjectURL(blob);
    live.beginSourcePreview({
      ownerId: "selected-range",
      media: { kind: "rendered", url: previewUrl },
      startSec: 0,
      endSec: target.intervals.at(-1)!.end - target.intervals[0]!.start,
    });
    return { status: "ok" };
  } catch (error) {
    const reason = errorMessage(error);
    if (useDawStore.getState().projectEpoch === epoch) {
      useDawStore.getState().announceStatus(reason, { tone: "error" });
      return { status: "disabled", reason, told: true };
    }
    if (action === "cut") return { status: "disabled", reason, told: true };
    return { status: "disabled", reason };
  } finally {
    const live = useDawStore.getState();
    if (live.projectEpoch === epoch) {
      if (pendingAfterCut && live.afterCut === pendingAfterCut)
        live.setAfterCut(null);
      live.setRangeBusy(false);
    }
  }
}

function strikeUntilTranscriptLands(
  project: NonNullable<DawState["project"]>,
  selection: Extract<DawState["selection"], { kind: "transcriptRange" }>,
): void {
  const recovery = pendingDocumentRecovery(documentScope());
  const utterances = project.transcript?.utterances;
  const picked = selectedWordsOf(project, selection);
  if (!recovery || !utterances || !picked) return;
  useDawStore.getState().markLandedCut(utterances, picked.keys);
  const clear = () => useDawStore.getState().clearLandedCut(utterances);
  void recovery.then(clear, clear);
}

const NO_GAP_REASON = "No gap between clips in this range";
const ROOM_TONE_REFUSALS = new Map([
  ["no_source", "No usable room tone on this track to fill with"],
  ["nothing_to_fill", NO_GAP_REASON],
  ["track_has_no_media", "This track has no audio to take room tone from"],
  ["unknown_track", "This track is no longer in the project"],
]);

async function fillRoomToneInRange(
  projectPath: string,
  project: NonNullable<DawState["project"]>,
  target: ExactRangeTarget,
  epoch: number,
  selection: DawState["selection"],
): Promise<ExecuteResult> {
  const sends = new Map(
    roomToneGaps(project, target).map((g) => [
      `${g.track_id}:${g.interval}`,
      g,
    ]),
  );
  const readAt = readNow();
  let filled = 0;
  let head: ReturnType<typeof replyHistoryHead> = null;
  const skipped = new Set<string>();
  let stopped: string | null = null;
  let queued = 0;
  for (const { track_id, interval } of sends.values()) {
    if (useDawStore.getState().projectEpoch !== epoch) return { status: "ok" };
    const { start, end } = target.intervals[interval]!;
    try {
      const result = await submitDocumentCommand(
        projectPath,
        DocumentCommand.FillRoomTone,
        { track_id, start_sec: start, end_sec: end, ...readAt },
      );
      if (result.queued === true) {
        queued += 1;
        continue;
      }
      filled += 1;
      head = replyHistoryHead(result) ?? head;
    } catch (error) {
      const reason = ROOM_TONE_REFUSALS.get(
        error instanceof ApiError ? (error.code ?? "") : "",
      );
      if (reason === undefined) {
        stopped = errorMessage(error);
        break;
      }
      skipped.add(reason);
    }
  }
  const live = useDawStore.getState();
  if (live.projectEpoch !== epoch) return { status: "ok" };
  if (filled === 0 && queued > 0) {
    live.announceStatus(toastCopy("range.roomToneQueued"));
    return { status: "ok" };
  }
  if (filled === 0) {
    const reason = stopped ?? [...skipped][0] ?? NO_GAP_REASON;
    live.announceStatus(reason, { tone: "error" });
    return { status: "disabled", reason, told: true };
  }
  if (live.selection === selection) live.setSelection(null, null);
  live.announceStatus(
    toastCopy("range.roomToneFilled", filled, {
      stopped,
      skipped: [...skipped],
      queued,
    }),
    { undo: head },
  );
  return { status: "ok" };
}

/** Why a range cannot be armed now, or null when it can (or is armed and will disarm). */
export function armRangeReason(): string | null {
  const s = useDawStore.getState();
  if (!s.project || s.rangeBusy || s.joinMutationInFlight)
    return "Open a project and wait for the current edit";
  if (s.rangeArmed) return null;
  if (isRangeSelection(s.selection)) return "A range is already selected";
  return seedRangeDraft(s.project, s.playheadSec, s.selection)
    ? null
    : "Nothing to select yet";
}

export function armRangeDraft(): ExecuteResult {
  const reason = armRangeReason();
  if (reason) return { status: "disabled", reason };
  const s = useDawStore.getState();
  if (s.rangeArmed) {
    s.setRangeArmed(false);
    return { status: "ok" };
  }
  s.armRange(seedRangeDraft(s.project!, s.playheadSec, s.selection)!);
  return { status: "ok" };
}

export function registerRangeCommands(): void {
  for (const action of RANGE_ACTIONS)
    registerCommand(`range.${action}`, () => runRangeAction(action));
  registerCommand("range.arm", () => armRangeDraft());
}
