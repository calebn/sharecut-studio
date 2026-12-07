import { memo, useContext, useEffect, useMemo, useRef, useState } from "react";
import {
  addTrackCommand,
  landHostRecordSession,
  mintRecordRecoveryLink,
  revokeRecordRecoveryLink,
  setRecordSessionNameCommand,
} from "../../api";
import {
  executePointerCommand,
  runPointerCommand,
} from "../../commands/pointer";
import { refreshDocumentProject } from "../../document/applyDocumentUpdate";
import { useHasFeature } from "../../extensions/FeaturesContext";
import { FEATURE_TUNNEL_STATUS } from "../../extensions/features";
import { askConfirm } from "../../feedback/ask";
import { useElapsedSince } from "../../hooks/useElapsedSince";
import { useLandscape } from "../../hooks/useLandscape";
import { useViewportClass } from "../../hooks/useViewportClass";
import { slugText, uniqueTrackId } from "../../ingest/ingestFiles";
import {
  COMMENTS_CLOSED_REASON,
  canOfferLink,
  clippingFromRows,
  clippingGate,
  copyForMicStatus,
  deviceMic,
  deviceTone,
  END_ROOM_UNCHECKED_REASON,
  endedSessionsToDisplay,
  HEARING_COPY,
  HOST_MIC_STILL_WAITING_COPY,
  HOST_PARTICIPANT_ID,
  type HostRoom,
  hostMicStatus,
  hostRoomPhase,
  type LandConflictMode,
  LOCAL_KEEPER_COPY,
  liveTakeOpen,
  MIC_PROMPT_SLOW_MS,
  MIC_RETRY_LABEL,
  MIC_SAVED_DEVICE_MISSING_COPY,
  moreRoomToneReason,
  noteItems,
  preRollLeftMs,
  RECORD_ROOM_RECONNECTING_COPY,
  type RecordSessionSummary,
  recoveryInstructions,
  recoveryName,
  roomAlerts,
  roomPeople,
  roomToneRoundLeftMs,
  type SessionTarget,
  StorageHeadroomWarning,
  sendRecordHostCommand,
  takeInputs,
  useEndRoom,
  useHostRoomContext,
  useHostRosterAnnouncer,
  useInputPeakDb,
  useLastEndedSession,
  useLookingInAnnouncer,
  useMutedSpeech,
  useOpenSessionName,
  useRecordHostStore,
  useRoomToneAnnouncement,
  useSheetMic,
} from "../../record";
import { sessionItemId } from "../../review/reviewItems";
import { useDawStore } from "../../state/dawStore";
import { setRoomKeys } from "../../state/roomKeys";
import { shareUndoOpen, UNDO_STILL_OPEN } from "../../state/shareUndoOpen";
import { DeviceSheet } from "../../system/DeviceSheet";
import { STOP_DETAIL, STOP_TITLE } from "../../system/RecordButton";
import {
  END_ROOM_SAVING_LABEL,
  type RoomViewProps,
} from "../../system/RoomView";
import { lookingInCount, roomViewerWidth } from "../../system/roomViewModel";
import { TakesTray } from "../../system/TakesTray";
import { UnreadStore } from "../../system/useUnreadNotes";
import { BUSY_REASON } from "../../ui/disabledReason";
import { dbToFraction } from "../../ui/metering";
import { takeAutoRoom } from "../../utils/openIntent";
import { toastCopy } from "../../utils/toastCatalog";
import { copyWhenReady } from "./copyWhenReady";
import type { EndedSessionCardProps } from "./EndedSessionCard";
import { hostStateOf, type LoadFailure } from "./hostModels";
import { RecordMoreSheet } from "./RecordMoreSheet";
import {
  type RecordLookup,
  type RecordNotice,
  RecordStageView,
  type SrNote,
} from "./RecordStageView";
import { RecordTargetChip } from "./RecordTargetChip";
import {
  movableParticipants,
  remapMoves,
  sessionClipSignature,
  sessionHandoff,
} from "./recordRemapModel";
import {
  firstClipped,
  hostKept,
  startDisabledReason,
  takeIndexOf,
  trayTakes,
} from "./recordStageModel";
import { ANOTHER_CHANGE, Flow, type ShareFlow } from "./shareFlowContext";
import { usePendingRecordTarget } from "./usePendingRecordTarget";
import { useTunnelStatus } from "./useTunnelStatus";

export type RecordStageProps = {
  loadFailure?: LoadFailure | null;
};

/** An end the revoke would refuse: an earlier Stop sharing or End room still has its Undo open, or a link change holds the flow. */
function endRoomBlockedReason(flow: ShareFlow | null): string | null {
  if (shareUndoOpen()) return UNDO_STILL_OPEN;
  return flow?.busy ? ANOTHER_CHANGE : null;
}

const SPEAKING_FRACTION = 0.2;
const TAKE_START = { segmentIndex: 0, segmentStartMs: 0, startMs: 0, endMs: 0 };

function lookupOf(room: HostRoom): RecordLookup {
  if (room.snapshot) {
    return "found";
  }
  return room.roomLookup;
}

function RecordStageBody({
  room,
  loadFailure,
}: RecordStageProps & { room: HostRoom }) {
  const project = useDawStore((s) => s.project);
  const projectPath = useDawStore((s) => s.projectPath);
  const announceStatus = useDawStore((s) => s.announceStatus);
  const receivedAtMs = useRecordHostStore((s) => s.receivedAtMs);
  const captureHealth = useRecordHostStore((s) => s.captureHealth);
  const toneAnnouncement = useRoomToneAnnouncement(room.roomTone.status);
  // The share flow sits above every stage; a bare RecordStage (stories, tests) has none and shows no End room.
  const shareFlow = useContext(Flow);
  const endRoom = useEndRoom({
    live: {
      segments: room.hostSegments,
      segmentsSeq: room.hostSegmentsSeq,
      keeper: {
        settled: room.captureSettled,
        error: room.capture.keeperError ?? null,
        ran: room.keeperRanTake,
      },
    },
    stop: () => room.runCommandAsync("record.stop"),
    refreshSegments: room.refreshHostSegments,
    fetchUnsaved: room.fetchUnsaved,
    endRoom: shareFlow?.endRoomAsync ?? null,
    blocked: () => endRoomBlockedReason(shareFlow),
  });
  // Reactive for the button's reason; `blocked` reads the same thing fresh as End is tapped.
  const endBlocked = useDawStore(() => endRoomBlockedReason(shareFlow));
  const endingRoom =
    endRoom.phase === "stopping" ||
    endRoom.phase === "saving" ||
    endRoom.phase === "revoking";
  useEffect(() => {
    if (endRoom.phase === "saving" || endRoom.phase === "stopping") {
      announceStatus(END_ROOM_SAVING_LABEL, { toast: false });
    }
  }, [endRoom.phase, announceStatus]);
  useEffect(() => {
    if (toneAnnouncement) {
      announceStatus(toneAnnouncement.text);
    }
  }, [toneAnnouncement, announceStatus]);
  const shell = useViewportClass();
  const landscape = useLandscape();
  const [moreOpen, setMoreOpen] = useState(false);
  const [deviceOpen, setDeviceOpen] = useState(false);
  const { snapshot, state, host, capture: cap } = room;
  const lookingInAnnouncement = useLookingInAnnouncer(snapshot);
  const rosterAnnouncement = useHostRosterAnnouncer(snapshot);
  const lookup = lookupOf(room);
  const autoRoomChecked = useRef(false);
  useEffect(() => {
    if (autoRoomChecked.current || !projectPath || lookup === "checking") {
      return;
    }
    autoRoomChecked.current = true;
    // Home's Record sends the host here to make the first room: create it and
    // open Invite so the link is one tap away (INT-REC-OPEN).
    if (!takeAutoRoom(projectPath) || lookup !== "none") {
      return;
    }
    void executePointerCommand("record.createRoom").then((result) => {
      if (result.status === "ok") {
        runPointerCommand("share.manage", { at: "record" });
      }
    });
  }, [lookup, projectPath]);
  const {
    session: lastSession,
    sessions: allSessions,
    refresh: refreshLastSession,
  } = useLastEndedSession(projectPath, lookup === "none" || lookup === "found");
  const sessionName = useOpenSessionName(
    projectPath,
    snapshot?.session_id ?? null,
    snapshot?.state,
  );
  const displayedSessions = useMemo(
    () =>
      lookup === "none" || lookup === "found"
        ? endedSessionsToDisplay(allSessions, lookup === "found")
        : [],
    [allSessions, lookup],
  );
  const tunnelOffered = useHasFeature(FEATURE_TUNNEL_STATUS);
  const needsTunnel =
    tunnelOffered &&
    displayedSessions.some((s) => s.participants.some(canOfferLink));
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
  // Any move of a shown session's clips (the card's own, Undo, Redo, another editor)
  // re-reads the cards; the first signature seen for a session set is only recorded.
  const shownIds = displayedSessions.map((s) => s.session_id).join(",");
  // The history head moves with every undo, redo and edit, so a rename that is
  // undone or redone (the name is not in the client project) re-reads the cards too.
  const historyHead = project?.history?.head_id ?? null;
  const signature = shownIds
    ? `${displayedSessions.map((s) => `${s.session_id}:${sessionClipSignature(clipTracks, s.session_id)}`).join(",")}|${historyHead}`
    : null;
  const seen = useRef<{ ids: string; signature: string | null }>({
    ids: "",
    signature: null,
  });
  useEffect(() => {
    const prev = seen.current;
    seen.current = { ids: shownIds, signature };
    if (shownIds && prev.ids === shownIds && prev.signature !== signature) {
      refreshLastSession();
    }
  }, [shownIds, signature, refreshLastSession]);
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
    const result = await executePointerCommand("edit.moveClips", { clips });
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
    useDawStore.getState().setSelection({
      kind: "clip",
      id: handoff.primary.id,
      trackId: handoff.primary.trackId,
      ids: handoff.clipIds,
    });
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
      recoveryInstructions(name, link.url),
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
  const revokeRecoveryLink = async (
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
    try {
      await revokeRecordRecoveryLink(
        projectPath,
        targetSession.session_id,
        participantId,
      );
      setManualCopies((current) => {
        if (!(key in current)) return current;
        const next = { ...current };
        delete next[key];
        return next;
      });
      refreshLastSession();
      announceStatus(toastCopy("record.recoveryLinkRevoked", name));
    } catch (e) {
      announceError(
        toastCopy("record.recoveryLinkRevokeFailed", name, errText(e)),
      );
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
      if (result.conflicts.length > 0) {
        announceError(
          toastCopy(
            "record.placeRecordingFailed",
            name,
            "a conflict still remains.",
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
  const trackNames = useMemo(
    () => new Map((project?.tracks ?? []).map((t) => [t.id, t.label])),
    [project?.tracks],
  );
  const roundOpen =
    !!snapshot?.room_tone &&
    state === "stopped" &&
    (snapshot.countdown_left_ms ?? 0) > 0;
  const ticking = state === "recording" || state === "lobby" || roundOpen;
  const elapsed = useElapsedSince(receivedAtMs, ticking);
  const meter = useInputPeakDb(cap.stream);
  const micStatus = hostMicStatus(cap.micStatus, cap.micLost);
  const pendingMicSession =
    micStatus === "prompting" && cap.micPending
      ? snapshot?.session_id
      : undefined;
  const [slowMicSession, setSlowMicSession] = useState<string>();
  if (!pendingMicSession && slowMicSession) {
    setSlowMicSession(undefined);
  }
  useEffect(() => {
    if (!pendingMicSession) return;
    const timer = setTimeout(
      () => setSlowMicSession(pendingMicSession),
      MIC_PROMPT_SLOW_MS,
    );
    return () => clearTimeout(timer);
  }, [pendingMicSession]);
  const micStillWaiting =
    Boolean(pendingMicSession) && pendingMicSession === slowMicSession;
  useEffect(() => {
    if (deviceOpen && micStillWaiting) {
      announceStatus(HOST_MIC_STILL_WAITING_COPY, { toast: false });
    }
  }, [announceStatus, deviceOpen, micStillWaiting]);
  const paused = state === "paused";
  const live = state === "recording";
  const sheetMic = useSheetMic(
    { status: micStatus, stream: cap.stream, devices: cap.devices },
    {
      deviceId: cap.deviceId,
      stale: cap.staleMic,
      levelDb: meter.levelDb,
      clipped: meter.clipped,
      // The keeper's Stop flush may still settle after the room is stopped; a
      // failed one stays "finalizing" until reload, so it must not hold the lock.
      inputLocked: live || paused || (cap.keeperFinalizing && !cap.keeperError),
      detail: cap.micError ?? undefined,
    },
  );
  if (!snapshot && deviceOpen) {
    setDeviceOpen(false);
  }
  const level = dbToFraction(meter.levelDb, -60);

  const phase = hostRoomPhase(snapshot, {
    elapsedSinceSnapshotMs: elapsed,
    dropped: room.offline,
    segments: room.hostSegments,
  });
  const peerLevels = useRecordHostStore((s) => s.peerLevels);
  const peerClipped = useMemo(() => {
    const counts: Record<string, number> = {};
    const rows = room.hostSegments ?? [];
    if (!snapshot || rows.length === 0) return counts;
    for (const person of snapshot.participants) {
      if (person.participant_id === host?.participant_id) continue;
      const found = clippingFromRows(
        rows,
        snapshot.take_index,
        person.participant_id,
      );
      if (found) counts[person.participant_id] = found.regions.length;
    }
    return counts;
  }, [room.hostSegments, snapshot, host?.participant_id]);
  const people = roomPeople(snapshot, {
    youId: HOST_PARTICIPANT_ID,
    youLevel: level,
    youSpeaking: level > SPEAKING_FRACTION && !host?.muted,
    dropped: room.offline,
    clipped: room.takeClipping?.regions.length ?? 0,
    peerLevels,
    peerClipped,
    seesHeadphones: true,
  });
  const mutedSpeech = useMutedSpeech(cap.stream ?? null, {
    muted: host?.muted ?? false,
    counting: state === "recording",
    onAir: state === "recording" || state === "paused",
  });
  const alerts = roomAlerts(
    {
      state,
      captureHealth,
      keeperError: cap.keeperError,
      micLost: cap.micLost,
      sinkError: room.sinkError,
      uploadError: room.upload.error,
      recoverable: room.upload.recoverable && state === "stopped",
      monitorError: cap.monitorError,
      transportError: endRoom.error ?? room.transportError,
      hydrateError: room.hydrateError,
      clipping: clippingGate(room.takeClipping?.regions ?? []),
      mutedSpeech,
      micCheckFailed: cap.micCheckFailed,
    },
    {
      retryMic: cap.onRetryMic,
      checkMic: cap.onCheckMic,
      retryStorage: room.retryStorage,
      retryKeeper: cap.onRetryKeeper,
      resumeUpload: room.resumeUpload,
      recover: room.keeperActions.recover,
      dismiss: () => {
        endRoom.dismiss();
        room.setTransportError(null);
        if (room.hydrateError) {
          room.recheck();
        }
      },
    },
  );

  const inputs = takeInputs(snapshot, room.hostSegments, room.takeClipping);
  const hearTake = (id: string) => {
    const takeIndex = takeIndexOf(id);
    const first = firstClipped(inputs, takeIndex);
    const jump = room.jumpFor(
      first?.region ?? TAKE_START,
      takeIndex,
      first?.participantId,
    );
    if (jump) {
      runPointerCommand("stage.edit");
      jump();
    } else {
      announceStatus(toastCopy("record.takeNotOnTimeline"));
    }
  };
  const takes = (
    <TakesTray
      takes={trayTakes(inputs, snapshot, room.hostSegments)}
      onHear={hearTake}
      onRetry={() => room.runCommand("record.land")}
    />
  );

  const setTarget = (target: SessionTarget) =>
    room.runCommand("record.setTarget", { target });
  usePendingRecordTarget(
    {
      snapshot,
      state,
      lookup: room.roomLookup,
      controlled: room.control !== null,
      busy: room.transportBusy,
    },
    setTarget,
  );
  const targetChip = snapshot ? (
    <RecordTargetChip
      snapshot={snapshot}
      busy={room.transportBusy}
      onSetTarget={setTarget}
    />
  ) : undefined;

  const canRecord = snapshot !== null && room.control !== null;
  const keyProps = snapshot
    ? {
        take: live || paused ? ("live" as const) : ("idle" as const),
        start:
          canRecord && !startDisabledReason(room.startBlocked, room.blockers)
            ? () => room.runCommand("record.start")
            : undefined,
        stop: canRecord ? () => room.runCommand("record.stop") : undefined,
        pause: () => room.runCommand(paused ? "record.resume" : "record.pause"),
        mute: host ? () => room.setMuted(!host.muted) : undefined,
      }
    : null;
  const keyStart = keyProps?.start;
  const keyStop = keyProps?.stop;
  const keyMute = keyProps?.mute;
  const keyTake = keyProps?.take;
  const keyPause = keyProps?.pause;
  useEffect(() => {
    if (!keyTake) return;
    setRoomKeys({
      take: keyTake,
      start: keyStart,
      stop: keyStop,
      pause: keyPause,
      mute: keyMute,
    });
    return () => setRoomKeys(null);
  }, [keyTake, keyStart, keyStop, keyPause, keyMute]);

  // What the host has seen lives here, not in RoomView, which remounts when
  // the snapshot drops and returns. A different room starts it afresh. The
  // swap happens during render so no committed frame counts the new room's
  // comments as unread; an absent id never swaps, so a null snapshot between
  // two renders of the same room keeps the store.
  const sessionId = snapshot?.session_id;
  const [held, setHeld] = useState(() => ({
    room: sessionId,
    store: new UnreadStore(),
  }));
  if (sessionId !== undefined && sessionId !== held.room) {
    setHeld({
      room: sessionId,
      store: held.room === undefined ? held.store : new UnreadStore(),
    });
  }
  const unreadStore = held.store;

  const roomProps: RoomViewProps | null = snapshot
    ? {
        seat: "host",
        title: project?.meta.name ?? "",
        sessionName: sessionName ?? undefined,
        people,
        lookingIn: lookingInCount(snapshot.watchers),
        phase,
        viewerWidth: roomViewerWidth(shell, landscape),
        alerts,
        defaultNotesOpen: true,
        collapseNotesInTake: true,
        unreadStore,
        notes: noteItems(snapshot, host?.participant_id),
        noteVisibility: false,
        notesDisabledReason: liveTakeOpen(state)
          ? undefined
          : COMMENTS_CLOSED_REASON,
        selfName: host?.display_name ?? "Host",
        onSendNote: (note) => room.liveComments.postNote(note.text),
        onInvite: () => runPointerCommand("share.manage", { at: "record" }),
        muted: host?.muted ?? false,
        onStartTake: canRecord
          ? () => room.runCommand(paused ? "record.resume" : "record.start")
          : undefined,
        onStopTake: canRecord
          ? () => room.runCommand("record.stop")
          : undefined,
        recordBusy: room.transportBusy || endingRoom,
        endRoom: shareFlow
          ? {
              busy: endingRoom,
              onEnd: () => void endRoom.end(),
              onCancel: endRoom.phase === "saving" ? endRoom.cancel : undefined,
              disabledReason:
                endRoom.phase === "ended"
                  ? "The room has ended."
                  : !snapshot
                    ? END_ROOM_UNCHECKED_REASON
                    : endRoom.phase === "confirming"
                      ? "Ending the room is already under way."
                      : endingRoom
                        ? undefined
                        : (endBlocked ?? undefined),
            }
          : undefined,
        recordDisabledReason:
          live || paused
            ? undefined
            : startDisabledReason(room.startBlocked, room.blockers),
        onMute: host ? () => room.setMuted(!host.muted) : undefined,
        onComment: room.liveComments.postMarker,
        onPause: () =>
          room.runCommand(paused ? "record.resume" : "record.pause"),
        onStopPaused: canRecord
          ? () => {
              void askConfirm({
                title: STOP_TITLE,
                message: STOP_DETAIL,
                keepLabel: "Keep recording",
                actionLabel: "Stop take",
                danger: true,
              }).then((stop) => {
                if (stop) room.runCommand("record.stop");
              });
            }
          : undefined,
        onMore: () => setMoreOpen(true),
        onSelfPress: () => setDeviceOpen(true),
        onRemovePerson: canRecord
          ? (id: string, name: string) => {
              void askConfirm({
                title: `Remove ${name} from the room?`,
                message:
                  "They leave the room and their link stops working. Anything they have not finished uploading will not reach the project.",
                keepLabel: "Keep in room",
                actionLabel: "Remove",
                danger: true,
              }).then((remove) => {
                if (remove)
                  void sendRecordHostCommand("RemoveParticipant", {
                    participant_id: id,
                  });
              });
            }
          : undefined,
        takes,
        target: targetChip,
      }
    : null;

  // Failures live in the Alert slot (roomAlerts); the two always-on lines
  // are for screen readers only, as on the guest page.
  const srNotes: SrNote[] = [];
  if (cap.recordingLocally && !cap.keeperError && !room.noAudioNeedsAttention) {
    srNotes.push({ key: LOCAL_KEEPER_COPY, text: LOCAL_KEEPER_COPY });
  }
  if (cap.hearing) {
    srNotes.push({ key: HEARING_COPY, text: HEARING_COPY });
  }
  for (const [kind, heard] of [
    ["looking-in", lookingInAnnouncement],
    ["roster", rosterAnnouncement],
  ] as const) {
    if (heard.text)
      srNotes.push({ key: `${kind}-${heard.seq}`, text: heard.text });
  }
  const notices: RecordNotice[] = [];
  const note = (text: string) => notices.push({ text });
  if (room.offline) {
    note(RECORD_ROOM_RECONNECTING_COPY);
  }
  if (room.reconnectCopy) {
    note(room.reconnectCopy);
  }
  if (room.micCopy) {
    notices.push({
      text: room.micCopy,
      action:
        room.micFailed && cap.onRetryMic && !cap.micLost
          ? { label: MIC_RETRY_LABEL, onClick: cap.onRetryMic }
          : undefined,
    });
  }
  if (cap.micError && cap.micStatus === "error") {
    note(cap.micError);
  }
  if (room.doneNotice) {
    note(room.doneNotice);
  }

  const toneAvailable = state === "lobby" || state === "stopped";
  const roomToneReason = snapshot
    ? (moreRoomToneReason({
        state: snapshot.state,
        noRecorder: (snapshot.start_blockers ?? []).some(
          (blocker) => blocker.code === "no_recorder",
        ),
        noAcceptedGuest: !snapshot.participants.some(
          (p) => p.role === "guest" && p.consented === true && !p.removed,
        ),
        roundLeftMs: roomToneRoundLeftMs(snapshot, elapsed),
        hostCapturing: room.roomTone.status === "capturing",
        preRollLeftMs: Math.max(0, preRollLeftMs(snapshot, elapsed) ?? 0),
      }) ?? (room.transportBusy ? BUSY_REASON : undefined))
    : undefined;
  const more = snapshot ? (
    <RecordMoreSheet
      open={moreOpen}
      onClose={() => setMoreOpen(false)}
      busy={room.transportBusy}
      upload={room.upload}
      keeperActions={room.keeperActions}
      kept={hostKept(inputs)}
      stopped={state === "stopped"}
      onResumeUpload={room.resumeUpload}
      removedInvite={room.hasRemovedParticipant}
      onInvite={() => {
        setMoreOpen(false);
        runPointerCommand("share.manage", { at: "record" });
      }}
      guestsSeeNotes={snapshot.guests_see_notes === true}
      onGuestsSeeNotesChange={room.setGuestsSeeNotes}
      guestsSeeNotesError={room.guestsSeeNotesError}
      preRollEnabled={snapshot.pre_roll_enabled !== false}
      onPreRollChange={(enabled) =>
        room.runCommand("record.setPreRoll", { enabled })
      }
      preRollReason={
        (snapshot.takes?.length ?? 0) > 0
          ? "Only the first take counts down."
          : undefined
      }
      micOn={room.micOn}
      onMicChange={room.setMicOn}
      micReason={
        state === "recording" || state === "paused"
          ? "Stop the take to change this."
          : undefined
      }
      onDevices={() => {
        setMoreOpen(false);
        setDeviceOpen(true);
      }}
      onRoomTone={() => room.runCommand("record.roomTone")}
      roomToneReason={roomToneReason}
    />
  ) : undefined;
  const micNotes = [
    cap.staleMic ? MIC_SAVED_DEVICE_MISSING_COPY : null,
    micStillWaiting ? HOST_MIC_STILL_WAITING_COPY : null,
    micStatus === "denied" ? copyForMicStatus("denied") : null,
  ].filter((note): note is string => !!note);
  const devices =
    snapshot && deviceOpen ? (
      <DeviceSheet
        viewerWidth={shell === "phone" ? "phone" : "desktop"}
        mic={deviceMic(sheetMic.input, sheetMic.options)}
        micNotes={micNotes}
        onMicAction={() => cap.onRetryMic?.()}
        onInputChange={cap.onDeviceChange}
        output={cap.output}
        onOutputChange={cap.output.onChange}
        onOutputRefresh={cap.output.refresh}
        tone={deviceTone({
          status: room.roomTone.status,
          delivery: room.roomTone.delivery,
          error: room.roomTone.error,
          clock: room.roomTone.clock,
          micReady: !!cap.stream,
          captureReady: room.sink !== null && room.roomTone.captureReady,
          takeRunning: !toneAvailable,
        })}
        onRecordRoomTone={room.roomTone.record}
        onEndRoomToneEarly={room.roomTone.endEarly}
        onCancelRoomTone={room.roomTone.cancel}
        onClose={() => setDeviceOpen(false)}
      />
    ) : null;

  const endedCards: EndedSessionCardProps[] = displayedSessions.map(
    (cardSession) => {
      const cardMovable = cardSession.landed
        ? movableParticipants(
            clipTracks,
            cardSession.session_id,
            cardSession.participants.map((p) => p.participant_id),
          )
        : undefined;
      const cardHandoff = cardSession.landed
        ? sessionHandoff(clipTracks, cardSession.session_id)
        : null;
      const cardPickup =
        (project?.session_suggestions ?? []).find(
          (s) => s.session_id === cardSession.session_id,
        ) ?? null;
      const prefix = `${cardSession.session_id}:`;
      const cardManualCopies: Record<string, string> = {};
      for (const [key, value] of Object.entries(manualCopies)) {
        if (key.startsWith(prefix)) {
          cardManualCopies[key.slice(prefix.length)] = value;
        }
      }
      const cardBusyId = recoveryBusyKey?.startsWith(prefix)
        ? recoveryBusyKey.slice(prefix.length)
        : null;
      return {
        session: cardSession,
        trackNames,
        tracks: projectTracks,
        movable: cardMovable,
        busy: remapBusy,
        onRemap: (participantId, trackId) =>
          void remap(cardSession, participantId, trackId),
        onNewTrack: (participantId) =>
          void newTrack(cardSession, participantId),
        onEdit: cardHandoff ? () => void editSession(cardHandoff) : undefined,
        onReviewPickup: cardPickup
          ? () => void reviewPickup(cardPickup.id)
          : undefined,
        onRename: (name) => void rename(cardSession, name),
        hasClips: cardHandoff !== null,
        tunnel,
        tunnelPending,
        recoveryBusyId: cardBusyId,
        manualCopyByParticipant:
          Object.keys(cardManualCopies).length > 0
            ? cardManualCopies
            : undefined,
        onCopyRecoveryLink: (participantId) =>
          void copyRecoveryLink(cardSession, participantId),
        onRevokeRecoveryLink: (participantId) =>
          void revokeRecoveryLink(cardSession, participantId),
        onResolveConflict: (participantId, mode) =>
          void resolveConflict(cardSession, participantId, mode),
      };
    },
  );

  return (
    <RecordStageView
      shell={shell}
      state={hostStateOf(project, loadFailure)}
      failure={loadFailure}
      lookup={lookup}
      busy={room.transportBusy}
      hydrateError={room.hydrateError}
      transportError={room.transportError}
      room={roomProps}
      lastSession={lastSession}
      endedCards={endedCards}
      storage={
        <StorageHeadroomWarning
          visible={state === "lobby" || state === "stopped"}
          recheck={state === "stopped"}
        />
      }
      notices={notices}
      srNotes={srNotes}
      more={
        <>
          {more}
          {devices}
        </>
      }
      onCreateRoom={() => room.runCommand("record.createRoom")}
      onCheckAgain={room.recheck}
    />
  );
}

function RecordStageAdapter(props: RecordStageProps) {
  const room = useHostRoomContext();
  if (!room) {
    throw new Error("RecordStage needs a HostRoomProvider above it");
  }
  return <RecordStageBody room={room} {...props} />;
}

export const RecordStage = memo(RecordStageAdapter);
