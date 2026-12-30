import { useMemo, useState } from "react";
import {
  addTrackCommand,
  landHostRecordSession,
  mintRecordRecoveryLink,
  setRecordSessionNameCommand,
} from "../../api";
import { executePointerCommand } from "../../commands/pointer";
import { refreshDocumentProject } from "../../document/applyDocumentUpdate";
import { timesHead } from "../../document/timesHead";
import { useHasFeature } from "../../extensions/FeaturesContext";
import { FEATURE_TUNNEL_STATUS } from "../../extensions/features";
import { slugText, uniqueTrackId } from "../../ingest/ingestFiles";
import {
  announceRoomToneAsks,
  canAddBack,
  canOfferLink,
  type LandConflictMode,
  type RecordSessionSummary,
  recoveryInstructions,
  recoveryName,
  useDisplayedSessions,
  useLastEndedSession,
} from "../../record";
import { sessionItemId } from "../../review/reviewItems";
import { useDawStore } from "../../state/dawStore";
import type { AnnounceOptions } from "../../state/types";
import type { ProjectView } from "../../types/project";
import { toastCopy } from "../../utils/toastCatalog";
import { copyWhenReady } from "./copyWhenReady";
import { selectHandoffClips } from "./handoffSelection";
import type { RecordLookup } from "./RecordStageView";
import { remapMoves, sessionHandoff } from "./recordRemapModel";
import { buildEndedSessionCards } from "./recordStageEndedCards";
import { useRecoveryRowActions } from "./useRecoveryRowActions";
import { useRereadMovedSessions } from "./useRereadMovedSessions";
import { useTunnelStatus } from "./useTunnelStatus";

type UseRecordEndedSessionsInput = {
  readonly project: ProjectView | null;
  readonly projectPath: string;
  readonly lookup: RecordLookup;
  readonly announceStatus: (message: string, options?: AnnounceOptions) => void;
};

/** Owns ended-session cards, recovery links, track remapping, and inbox actions for RecordStage. */
export function useRecordEndedSessions({
  project,
  projectPath,
  lookup,
  announceStatus,
}: UseRecordEndedSessionsInput) {
  const {
    session: lastSession,
    sessions: allSessions,
    now,
    inbox,
    refresh: refreshLastSession,
  } = useLastEndedSession(projectPath, lookup === "none" || lookup === "found");
  const displayed = useDisplayedSessions(allSessions, lookup, now, projectPath);
  const displayedSessions = displayed.sessions;
  const tunnelOffered = useHasFeature(FEATURE_TUNNEL_STATUS);
  const needsTunnel =
    tunnelOffered &&
    displayedSessions.some((s) =>
      s.participants.some((p) => canOfferLink(p, now)),
    );
  const { status: tunnel } = useTunnelStatus(needsTunnel);
  const tunnelPending = needsTunnel && tunnel === null;

  const [remapBusy, setRemapBusy] = useState(false);
  const [recoveryBusyKey, setRecoveryBusyKey] = useState<string | null>(null);
  const [manualCopies, setManualCopies] = useState<Record<string, string>>({});
  const clipTracks = project?.clips.tracks;
  const projectTracks = useMemo(
    () => (project?.tracks ?? []).map((t) => ({ id: t.id, label: t.label })),
    [project?.tracks],
  );
  const trackNames = useMemo(
    () => new Map((project?.tracks ?? []).map((t) => [t.id, t.label])),
    [project?.tracks],
  );
  useRereadMovedSessions(
    displayedSessions,
    clipTracks,
    project?.history?.head_id ?? null,
    refreshLastSession,
  );
  const { videoActions, ...rowActions } = useRecoveryRowActions({
    projectPath,
    busyKey: recoveryBusyKey,
    setBusyKey: setRecoveryBusyKey,
    setManualCopies,
    refresh: refreshLastSession,
  });

  const announceError = (message: string) =>
    announceStatus(message, { tone: "error" });
  const errText = (e: unknown) =>
    e instanceof Error ? e.message : "try again";
  const failRemap = (why: string) =>
    announceError(toastCopy("record.changeTrackFailed", why));

  const moveTo = async (
    targetSession: RecordSessionSummary,
    participantId: string,
    trackId: string,
  ) => {
    const clips = remapMoves(
      clipTracks,
      targetSession.session_id,
      participantId,
      trackId,
    );
    if (clips.length === 0) {
      return;
    }
    const result = await executePointerCommand("edit.moveClips", {
      clips,
      timesHeadId: timesHead(),
    });
    if (result.status !== "ok") {
      failRemap(result.status === "disabled" ? result.reason : "try again");
    }
  };

  const remap = async (
    targetSession: RecordSessionSummary,
    participantId: string,
    trackId: string,
  ) => {
    if (remapBusy) {
      return;
    }
    setRemapBusy(true);
    try {
      await moveTo(targetSession, participantId, trackId);
    } finally {
      setRemapBusy(false);
    }
  };

  // The track is made first and stays, empty, if the move then fails.
  const newTrack = async (
    targetSession: RecordSessionSummary,
    participantId: string,
  ) => {
    const person = targetSession.participants.find(
      (p) => p.participant_id === participantId,
    );
    if (!person || remapBusy) {
      return;
    }
    if (
      remapMoves(clipTracks, targetSession.session_id, participantId, "")
        .length === 0
    ) {
      return;
    }
    setRemapBusy(true);
    try {
      const name = recoveryName(person);
      const trackId = uniqueTrackId(
        slugText(name),
        new Set((project?.tracks ?? []).map((t) => t.id)),
      );
      await addTrackCommand(projectPath, {
        track_id: trackId,
        label: name,
        speaker: name,
      });
      await moveTo(targetSession, participantId, trackId);
    } catch (e) {
      failRemap(e instanceof Error ? e.message : "try again");
    } finally {
      setRemapBusy(false);
    }
  };

  const rename = async (targetSession: RecordSessionSummary, name: string) => {
    if (remapBusy) {
      return;
    }
    setRemapBusy(true);
    try {
      await setRecordSessionNameCommand(
        projectPath,
        targetSession.session_id,
        name,
      );
      refreshLastSession();
    } catch (e) {
      announceError(toastCopy("record.renameSessionFailed", errText(e)));
    } finally {
      setRemapBusy(false);
    }
  };

  const editSession = async (
    handoff: NonNullable<ReturnType<typeof sessionHandoff>>,
  ) => {
    const opened = await executePointerCommand("stage.edit");
    if (opened.status !== "ok") {
      return;
    }
    await executePointerCommand("transport.seek", { sec: handoff.startSec });
    selectHandoffClips(handoff);
  };

  const copyRecoveryLink = async (
    targetSession: RecordSessionSummary,
    participantId: string,
  ) => {
    const person = targetSession.participants.find(
      (p) => p.participant_id === participantId,
    );
    const key = `${targetSession.session_id}:${participantId}`;
    if (!person || !projectPath || recoveryBusyKey === key) {
      return;
    }
    const name = recoveryName(person);
    setRecoveryBusyKey(key);
    setManualCopies((current) => {
      if (!(key in current)) return current;
      const next = { ...current };
      delete next[key];
      return next;
    });
    const existing = person.recovery_link;
    const linkPromise = existing
      ? Promise.resolve(existing)
      : mintRecordRecoveryLink(
          projectPath,
          targetSession.session_id,
          participantId,
        );
    const textPromise = linkPromise.then((link) =>
      recoveryInstructions(person, link.url, now),
    );
    // Start the clipboard write synchronously inside the click gesture.
    const copying = copyWhenReady(textPromise);
    let text: string;
    try {
      text = await textPromise;
    } catch (e) {
      copying.catch(() => undefined);
      announceError(
        toastCopy("record.recoveryLinkCreateFailed", name, errText(e)),
      );
      setRecoveryBusyKey(null);
      return;
    }
    if (!existing) {
      refreshLastSession();
    }
    try {
      await copying;
      announceStatus(toastCopy("record.recoveryLinkCopied", name));
    } catch {
      setManualCopies((current) => ({ ...current, [key]: text }));
      announceError(toastCopy("record.recoveryLinkCopyBlocked", name));
    } finally {
      setRecoveryBusyKey(null);
    }
  };

  const resolveConflict = async (
    targetSession: RecordSessionSummary,
    participantId: string,
    mode: LandConflictMode,
  ) => {
    const person = targetSession.participants.find(
      (p) => p.participant_id === participantId,
    );
    const key = `${targetSession.session_id}:${participantId}`;
    if (!person || !projectPath || recoveryBusyKey === key) {
      return;
    }
    const name = recoveryName(person);
    setRecoveryBusyKey(key);
    try {
      const result = await landHostRecordSession(
        projectPath,
        targetSession.session_id,
        { conflictMode: mode, participantId },
      );
      await refreshDocumentProject(projectPath).catch(() => undefined);
      refreshLastSession();
      announceRoomToneAsks(result.roomToneAsks);
      if (result.conflicts.length > 0) {
        announceError(
          toastCopy(
            "record.placeRecordingFailed",
            name,
            "a conflict still remains.",
          ),
        );
      } else if (
        mode === "skip" &&
        canAddBack(person) &&
        result.clips.length === 0
      ) {
        announceError(
          toastCopy(
            "record.placeRecordingFailed",
            name,
            "its file is no longer on this computer.",
          ),
        );
      } else if (mode === "replace") {
        announceStatus(toastCopy("record.placedRecordingReplaced", name));
      } else if (mode === "add") {
        announceStatus(toastCopy("record.placedRecordingAdded", name));
      } else {
        announceStatus(toastCopy("record.placedRecording", name));
      }
    } catch (e) {
      announceError(toastCopy("record.placeRecordingFailed", name, errText(e)));
    } finally {
      setRecoveryBusyKey(null);
    }
  };

  const reviewPickup = async (suggestionId: string) => {
    useDawStore.getState().setPendingReviewItem(sessionItemId(suggestionId));
    const opened = await executePointerCommand("stage.review", {
      section: "queue",
    });
    if (opened.status !== "ok") {
      useDawStore.getState().setPendingReviewItem(null);
    }
  };

  const endedCards = buildEndedSessionCards({
    displayedSessions,
    dismissals: displayed.dismissals,
    now,
    project,
    clipTracks,
    projectTracks,
    trackNames,
    manualCopies,
    recoveryBusyKey,
    remapBusy,
    tunnel,
    tunnelPending,
    onRemap: remap,
    onNewTrack: newTrack,
    onEditSession: editSession,
    onReviewPickup: reviewPickup,
    onRename: rename,
    onCopyRecoveryLink: copyRecoveryLink,
    onRevokeRecoveryLink: rowActions.revokeRecoveryLink,
    onResolveConflict: resolveConflict,
    onStopAddingAudio: rowActions.stopAddingAudio,
    ...videoActions,
  });

  return {
    lastSession,
    now,
    endedCards,
    inboxProps: {
      ...inbox,
      busyKey: recoveryBusyKey,
      onStopAddingAudio: rowActions.stopAddingAudio,
    },
  };
}
