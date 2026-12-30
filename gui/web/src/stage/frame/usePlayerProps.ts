import { useCallback, useEffect, useMemo, useState } from "react";
import { dispatchComposer } from "../../commands/composer";
import { isSuggestionSelected } from "../../commands/context";
import { skipListen } from "../../commands/listenSeek";
import {
  executePointerCommand,
  runPointerCommand,
} from "../../commands/pointer";
import { seekTransport } from "../../commands/seek";
import { useTranscriptDetail } from "../../document/useTranscriptDetail";
import { useAutoMixPaused } from "../../hooks/autoMixPref";
import { editHeadOf } from "../../hooks/useAutoRefreshMix";
import { useCutTotal } from "../../hooks/useEditorCutTotal";
import { useStaleRenderBreakdown } from "../../hooks/useStaleRenderBreakdown";
import { followDetail } from "../../presence/followSync";
import { useFollowedIdentity } from "../../presence/personIdentity";
import { rosterEntry } from "../../presence/roster";
import { useReviewCanHear } from "../../review/reviewHear";
import { suggestionTimesOf } from "../../review/reviewItems";
import {
  canComment,
  canRefreshMix,
  canReviewPendingEdit,
  isGuestSession,
  isShareProjectKey,
  shareTokenFromKey,
} from "../../shareMode";
import {
  listenMiddleOf,
  listenScriptOf,
} from "../../stages/guest/listenLayout";
import { useDawStore } from "../../state/dawStore";
import { useHostCause } from "../../state/hostReach";
import {
  resolveLiveSyncStatus,
  useLiveReviewSync,
} from "../../state/liveReviewSync";
import {
  effectiveChosen,
  playbackSpeedRefusal,
  useProxyPitchStretchAvailable,
} from "../../state/playbackSpeed";
import { useReadsSavedCopy } from "../../state/savedCopy";
import { transportAvailability } from "../../state/transportAvailability";
import { useDaw } from "../../state/useDaw";
import { HEAR_MODES } from "../../system/hearModes";
import type { PlayerProps } from "../../system/Player";
import { soloPillCopy } from "../../tracks/trackMuteCopy";
import type { AuditionMode } from "../../types/session";
import {
  audioErrorLabel,
  isAudioWaiting,
  NO_PREVIEW_ERROR,
  RECONNECT_FOR_SAVED_AUDIO,
  SHARED_AUDIO_UNAVAILABLE,
} from "../../utils/audioErrorLabel";
import { isPipelineSlotBusy } from "../../utils/pipeline";
import { nextPlaybackSpeed } from "../../utils/playbackSpeedPref";
import { projectHasSourceAudio } from "../../utils/projectMedia";
import {
  guestMixBehind,
  guestMixRebuilding,
  mixRebuildKey,
  staleMixLabel,
} from "../../utils/staleRender";
import {
  clampToSession,
  formatTimeShort,
  transportTimecode,
} from "../../utils/time";
import { abKeysOf } from "./abKeys";
import { chooseAuditionSide } from "./auditionSide";
import {
  auditionOf,
  auditionSideOf,
  cutsLabel,
  hearModeOf,
  playerTicks,
} from "./playerModel";
import { TAB_LABELS } from "./tabLabels";
import { FRAME_ALERT_PRIORITY, useFrameAlert } from "./useFrameAlert";
import { usePlayerChapters } from "./usePlayerChapters";
import { useSaidAudioError } from "./useSaidAudioError";
import { useSeekFraction } from "./useSeekFraction";

const NONE: never[] = [];

function retryEpisodeAudio() {
  const state = useDawStore.getState();
  // Playback is only held: clearing the message asks for the audio again now.
  if (isAudioWaiting(state.audioError)) return state.setAudioError(null);
  if (state.audioError !== SHARED_AUDIO_UNAVAILABLE) state.setAudioError(null);
  runPointerCommand("transport.togglePlay", { episodeOnly: true });
}

/**
 * The Player's props from the transport, project and presence state. The
 * playhead is read here, so the bar re-renders on each tick and nothing
 * around it does.
 */
export function usePlayerProps(
  form: PlayerProps["form"],
  onFormChange: (form: PlayerProps["form"]) => void,
  { frameReconnect = false } = {},
): PlayerProps {
  const {
    project,
    projectPath,
    shareCapabilities,
    isPlaying,
    previewPlaying,
    playStartSec,
    audioError,
    auditionMode,
    editedAudition,
    renderPreviewBusy,
    mixRefreshFailed,
    projectEpoch,
    pipelineSlotBusy,
    guestMode,
    frozenReview,
    followingClientId,
    followDegraded,
    sessionClients,
    playbackRate,
    chosenPlaybackRate,
    shellBreakpoint,
    handheldLandscape,
    reviewPeaks,
    loadFailed,
    soloTracks,
    soloPreview,
    historyPreview,
  } = useDaw((s) => ({
    historyPreview: s.historyPreview,
    project: s.project,
    projectPath: s.projectPath,
    shareCapabilities: s.shareCapabilities,
    isPlaying: s.isPlaying,
    previewPlaying: s.sourcePreview?.playing,
    playStartSec: s.playStartSec,
    audioError: s.audioError,
    auditionMode: s.auditionMode,
    editedAudition: s.editedAudition,
    renderPreviewBusy: s.renderPreviewBusy,
    mixRefreshFailed: s.mixRefreshFailed,
    projectEpoch: s.projectEpoch,
    pipelineSlotBusy:
      isPipelineSlotBusy(s.pipelineJob) || isPipelineSlotBusy(s.activityJob),
    guestMode: s.guestMode,
    frozenReview: s.frozenReview,
    followingClientId: s.followingClientId,
    followDegraded: s.followDegraded,
    sessionClients: s.sessionClients,
    playbackRate: s.playbackRate,
    chosenPlaybackRate: s.chosenPlaybackRate,
    shellBreakpoint: s.shellBreakpoint,
    handheldLandscape: s.handheldLandscape,
    reviewPeaks: s.reviewPeaks,
    loadFailed: s.listenLoadFailed,
    soloTracks: s.soloTracks,
    soloPreview: s.soloPreview,
  }));
  const removedSeconds = useCutTotal(project?.edit_impact.total_removed_sec);
  const stage = useDawStore((s) => s.stage);
  const suggestionSelected = useDawStore((s) =>
    isSuggestionSelected(s.selection),
  );
  const reviewCanHear = useReviewCanHear();
  const playheadSec = useDawStore((s) => s.playheadSec);
  const pickHearMode = useCallback((mode: AuditionMode) => {
    const changed = mode !== useDawStore.getState().auditionMode;
    void executePointerCommand("transport.audition", { mode }).then(
      ({ status }) => {
        if (!changed || status !== "ok") return;
        const { label } = HEAR_MODES.find((m) => m.id === hearModeOf(mode))!;
        useDawStore
          .getState()
          .announceStatus(`Hearing: ${label}.`, { toast: false });
      },
    );
  }, []);
  const onHearOriginal = useCallback(
    (on: boolean) => chooseAuditionSide(on ? "A" : "B"),
    [],
  );

  const breakdown = useStaleRenderBreakdown(project);
  const { duration, chapters, current: chapter, seekTo } = usePlayerChapters();
  const { onSeek, onScrub } = useSeekFraction(duration);
  const detail = useTranscriptDetail();
  const chaptersFillMiddle =
    listenMiddleOf(
      listenScriptOf({
        loadFailed,
        detail: detail.kind,
        hasTranscript: (project?.transcript?.utterances?.length ?? 0) > 0,
      }),
      chapters.length > 0,
    ).kind === "chapters";
  const comments = project?.comments;
  const pendingEdits = project?.pending_edits;
  const suggestionsShown =
    isShareProjectKey(projectPath) &&
    canReviewPendingEdit(projectPath, shareCapabilities);
  const ticks = useMemo(
    () =>
      playerTicks(
        chapters,
        (comments ?? NONE).map((c) => c.timeline_start),
        duration,
        suggestionsShown ? suggestionTimesOf(pendingEdits ?? NONE, true) : NONE,
      ),
    [chapters, comments, duration, suggestionsShown, pendingEdits],
  );

  const clock =
    form === "dock"
      ? {
          current: formatTimeShort(playheadSec),
          total: formatTimeShort(duration),
        }
      : transportTimecode(playheadSec, duration);
  const guest = isGuestSession(projectPath, guestMode);
  const shareToken =
    guest && !frozenReview ? shareTokenFromKey(projectPath) : null;
  const hostCause = useHostCause(shareToken);
  const liveSyncSnapshot = useLiveReviewSync(shareToken);
  const readsSavedCopy = useReadsSavedCopy();
  const leader = followingClientId
    ? rosterEntry(sessionClients, followingClientId)
    : undefined;
  const damaged = audioError === SHARED_AUDIO_UNAVAILABLE;
  const frameRecovery =
    damaged || (frameReconnect && audioError === RECONNECT_FOR_SAVED_AUDIO);
  useFrameAlert(
    damaged ? FRAME_ALERT_PRIORITY.failed : FRAME_ALERT_PRIORITY.needsYou,
    frameRecovery
      ? {
          state: damaged ? "failed" : "needs-you",
          title: audioError,
          action: {
            label: "Retry",
            name: "Retry audio",
            onAction: retryEpisodeAudio,
          },
        }
      : null,
  );
  const hasAudioError =
    audioError !== null && audioError !== NO_PREVIEW_ERROR && !frameRecovery;
  useSaidAudioError(
    hasAudioError ? audioError : null,
    // It has room for the icon only, and touch shows no tooltip. A held
    // playback is always said in full.
    isAudioWaiting(audioError) ||
      (form !== "expanded" &&
        (shellBreakpoint === "phone" || handheldLandscape)),
  );
  const [, setRebuildTick] = useState(0);
  const guestOffline =
    guest &&
    !frozenReview &&
    (readsSavedCopy ||
      hostCause !== null ||
      liveSyncSnapshot.deviceOffline ||
      liveSyncSnapshot.wsConnected === false);
  const rebuildingUntil =
    guest && !frozenReview && !guestOffline
      ? project?.render_status.premix.rebuilding_until
      : undefined;
  const guestRebuilding =
    guest &&
    !frozenReview &&
    !guestOffline &&
    project != null &&
    guestMixRebuilding(project);
  useEffect(() => {
    if (!guestRebuilding || rebuildingUntil === undefined) return;
    const delayMs = Math.min(
      2_147_483_647,
      Math.max(1, Math.ceil(rebuildingUntil * 1000 - Date.now()) + 1),
    );
    const timer = window.setTimeout(() => {
      setRebuildTick((tick) => tick + 1);
    }, delayMs);
    return () => window.clearTimeout(timer);
  }, [guestRebuilding, rebuildingUntil]);
  const mixBehind =
    project != null &&
    !guestRebuilding &&
    (guest ? guestMixBehind(project) : breakdown.stale);
  const mayRefreshMix = canRefreshMix(
    projectPath,
    guestMode,
    shareCapabilities,
  );
  const autoMixPausedNow = useAutoMixPaused();
  const hasSource = project != null && projectHasSourceAudio(project);
  const autoMixRuns = !guest && mayRefreshMix && hasSource && !autoMixPausedNow;
  const mixFailure =
    autoMixRuns &&
    project != null &&
    mixRefreshFailed != null &&
    mixRefreshFailed.epoch === projectEpoch &&
    mixRefreshFailed.key === mixRebuildKey(breakdown) &&
    mixRefreshFailed.editHead === editHeadOf(project)
      ? mixRefreshFailed
      : null;
  const mixUpdatePending =
    mixBehind && autoMixRuns && !pipelineSlotBusy && mixFailure == null;
  const state: PlayerProps["state"] = frameRecovery
    ? "ready"
    : !project
      ? "loading"
      : hasAudioError
        ? "error"
        : renderPreviewBusy || guestRebuilding || mixUpdatePending
          ? "mix-updating"
          : "ready";
  const liveSync = resolveLiveSyncStatus({
    guest,
    frozenReview,
    hasProject: project != null,
    guestActive: guestMode !== null,
    readsSavedCopy,
    hostCause,
    sync: liveSyncSnapshot,
    guestRebuilding,
    mixBehind,
    hasAudioError,
    frameRecovery,
  });
  const soloIds = Object.keys(soloTracks).filter((id) => soloTracks[id]);
  const soloNames = useMemo(
    () =>
      (project?.tracks ?? NONE)
        .filter((t) => soloTracks[t.id])
        .map((t) => t.label || t.id),
    [project?.tracks, soloTracks],
  );
  const soloHidden = guest || (soloPreview && stage === "prepare");
  const soloCopy =
    soloIds.length > 0 && !soloHidden
      ? soloPillCopy(soloNames, soloIds.length - soloNames.length)
      : undefined;
  const playing = previewPlaying ?? isPlaying;
  // Why Play cannot start, else the mix's state. A missing mix is also what
  // `NO_PREVIEW_ERROR` reports when Play was pressed with nothing to play, so
  // it reads "No mix yet" and never as an audio error.
  const unavailable = transportAvailability({
    project,
    isPlaying: playing,
    playStartSec,
    stage,
    historyPreview,
  }).togglePlay;
  const mixStatus =
    audioError === NO_PREVIEW_ERROR
      ? staleMixLabel({ premixMissing: true })
      : mixBehind && !mixUpdatePending && mixFailure == null
        ? staleMixLabel(breakdown)
        : undefined;
  const mixAction: PlayerProps["mixAction"] =
    !mixBehind || audioError === NO_PREVIEW_ERROR
      ? undefined
      : mixFailure != null
        ? {
            kind: "retry",
            reason: mixFailure.reason,
            onAction: () => useDawStore.getState().setMixRefreshFailed(null),
          }
        : !autoMixRuns && mayRefreshMix && hasSource
          ? {
              kind: "refresh",
              onAction: () => runPointerCommand("render.refreshMix"),
            }
          : undefined;
  const mayComment = canComment(projectPath, guestMode, shareCapabilities);
  const followed = useFollowedIdentity(followingClientId);
  // Subscribe to runtime worklet availability so the speed button updates immediately
  // if a live link falls back to 1x even when playbackRate was already 1.
  useProxyPitchStretchAvailable();
  // The phone bar has no room for it; tapping the time opens the expanded card, which does.
  const showSpeed = !(form === "bar" && shellBreakpoint === "phone");
  const speedRefusal = playbackSpeedRefusal({ followingClientId, projectPath });
  const speedOf = (): PlayerProps["speed"] =>
    showSpeed
      ? {
          rate:
            followingClientId == null
              ? playbackRate
              : Math.round(playbackRate * 4) / 4,
          next: nextPlaybackSpeed(chosenPlaybackRate),
          scan:
            followingClientId == null &&
            playbackRate !==
              effectiveChosen({ chosenPlaybackRate, projectPath }),
          disabledReason:
            speedRefusal === undefined
              ? undefined
              : followingClientId == null
                ? speedRefusal
                : `Following ${followed.name}. Speed follows them.`,
          onCycle: () => runPointerCommand("transport.cyclePlaybackSpeed"),
        }
      : undefined;

  return {
    form,
    playing,
    time: clock.current,
    total: clock.total,
    cuts: removedSeconds === null ? undefined : cutsLabel(removedSeconds),
    speed: speedOf(),
    state,
    errorLabel: hasAudioError ? audioErrorLabel(audioError) : undefined,
    status: unavailable ?? mixStatus,
    mixAction,
    playUnavailable: unavailable !== undefined,
    hearOriginal: auditionSideOf(auditionMode) === "A",
    abKeys: abKeysOf(stage, { reviewCanHear, suggestionSelected }),
    solo: soloCopy,
    onClearSolo: soloCopy
      ? () => runPointerCommand("track.clearSolo")
      : undefined,
    guest,
    liveSync,
    peaks: guest ? reviewPeaks : undefined,
    following: followingClientId
      ? {
          name: followed.name,
          srName: followed.srName,
          colorIndex: leader?.meta?.color_index ?? 0,
          detail: followDetail(
            followDegraded,
            (tab) => TAB_LABELS[tab],
            guestMode != null,
          ),
        }
      : undefined,
    title: project?.meta.name,
    chapters,
    chapter,
    ticks,
    playhead: duration > 0 ? playheadSec / duration : 0,
    duration,
    onSeek,
    onScrub,
    hearMenu: guest
      ? undefined
      : {
          mode: hearModeOf(auditionMode),
          editMode: hearModeOf(editedAudition),
          onMode: (mode) => pickHearMode(auditionOf(mode)),
        },
    onPlayPause: () => runPointerCommand("transport.togglePlay"),
    onSkip: (seconds) => skipListen(seconds, duration),
    onHearOriginal: guest ? undefined : onHearOriginal,
    // Only a link that may comment gets the button; the command opens the
    // draft itself (the Review composer for a host).
    onComment: mayComment
      ? () =>
          runPointerCommand("comment.draftAt", {
            atTime: useDawStore.getState().playheadSec,
            keepPin: true,
          })
      : undefined,
    commentUnavailable: project == null,
    onChapters:
      form === "dock" && chapters.length > 0 && !chaptersFillMiddle
        ? () => dispatchComposer({ type: "show", surface: "chapters" })
        : undefined,
    onStatusInfo:
      form === "dock" && (unavailable ?? mixStatus)
        ? () =>
            useDawStore
              .getState()
              .announceStatus((unavailable ?? mixStatus) as string)
        : undefined,
    onExpand: form !== "dock" ? () => onFormChange("expanded") : undefined,
    expandChevron: shellBreakpoint !== "phone" || undefined,
    onSeekTo:
      form === "dock"
        ? undefined
        : (sec) => void seekTransport(clampToSession(sec, duration), null),
    onCollapse: () => onFormChange("bar"),
    onRetry: retryEpisodeAudio,
    onChapter: seekTo,
    onUnfollow: () => runPointerCommand("presence.unfollow"),
  };
}
