import { memo, useContext, useEffect, useMemo, useRef, useState } from "react";
import {
  executePointerCommand,
  runPointerCommand,
} from "../../commands/pointer";
import { useElapsedSince } from "../../hooks/useElapsedSince";
import { useLandscape } from "../../hooks/useLandscape";
import { useViewportClass } from "../../hooks/useViewportClass";
import {
  COMMENTS_CLOSED_REASON,
  cantHearGroups,
  clippingGate,
  END_ROOM_UNCHECKED_REASON,
  HOST_MIC_STILL_WAITING_COPY,
  HOST_PARTICIPANT_ID,
  type HostRoom,
  hostMicStatus,
  hostRecordsMic,
  hostRoomPhase,
  liveTakeOpen,
  MIC_PROMPT_SLOW_MS,
  noteItems,
  peerClipCounts,
  roomAlerts,
  roomPeople,
  type SessionTarget,
  staleLinkNames,
  startPromptFor,
  takeInputs,
  useEndRoom,
  useGoneGuestNotices,
  useHostRoomContext,
  useHostRosterAnnouncer,
  useHostVideoAlert,
  useInputPeakDb,
  useLookingInAnnouncer,
  useMutedSpeech,
  useOpenSessionName,
  useRecordHostStore,
  useRoomToneAnnouncement,
  useSheetMic,
  useTakeAnnouncement,
} from "../../record";
import { useDawStore } from "../../state/dawStore";
import { setRoomKeys } from "../../state/roomKeys";
import type { StartPromptView } from "../../system/RecordButton";
import {
  END_ROOM_SAVING_LABEL,
  type RoomViewProps,
} from "../../system/RoomView";
import { withCaptureGaps } from "../../system/roomPhase";
import { lookingInCount, roomViewerWidth } from "../../system/roomViewModel";
import { TakesTray } from "../../system/TakesTray";
import { dbToFraction } from "../../ui/metering";
import { takeAutoRoom } from "../../utils/openIntent";
import { toastCopy } from "../../utils/toastCatalog";
import { endRoomBlockedReason } from "./endRoomBlockedReason";
import { HostVideoSlot } from "./HostVideoSlot";
import { hostStateOf, type LoadFailure } from "./hostModels";
import { liveRoomVideoOf } from "./liveRoomVideoOf";
import { RecordStageSheets } from "./RecordStageSheets";
import { RecordStageView } from "./RecordStageView";
import { RecordStorageNotes } from "./RecordStorageNotes";
import { RecordTargetChip } from "./RecordTargetChip";
import { confirmRemovePerson, confirmStopTake } from "./recordStageConfirms";
import {
  buildRecordStageNotes,
  firstClipped,
  startDisabledReason,
  takeIndexOf,
  trayTakes,
} from "./recordStageModel";
import { Flow } from "./shareFlowContext";
import { useCloseHiddenStartPrompt } from "./useCloseHiddenStartPrompt";
import { usePendingRecordTarget } from "./usePendingRecordTarget";
import { useRecordEndedSessions } from "./useRecordEndedSessions";
import { useRoomUnreadStore } from "./useRoomUnreadStore";
import { useSoloRoomStart } from "./useSoloRoomStart";

export type RecordStageProps = {
  loadFailure?: LoadFailure | null;
};

const SPEAKING_FRACTION = 0.2;
const TAKE_START = { segmentIndex: 0, segmentStartMs: 0, startMs: 0, endMs: 0 };

function RecordStageBody({
  room,
  loadFailure,
}: RecordStageProps & { room: HostRoom }) {
  const project = useDawStore((s) => s.project);
  const projectPath = useDawStore((s) => s.projectPath);
  const announceStatus = useDawStore((s) => s.announceStatus);
  const receivedAtMs = useRecordHostStore((s) => s.receivedAtMs);
  const captureHealth = useRecordHostStore((s) => s.captureHealth);
  const arrivals = useRecordHostStore((s) => s.videoArrivals);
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
  const takeAnnouncement = useTakeAnnouncement(
    snapshot,
    "host",
    cap.recordingLocally && !cap.keeperError && !room.noAudioNeedsAttention,
    hostRecordsMic(snapshot),
  );
  const lookup = room.snapshot ? "found" : room.roomLookup;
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

  const sessionName = useOpenSessionName(
    projectPath,
    snapshot?.session_id ?? null,
    snapshot?.state,
  );
  const { lastSession, now, endedCards, inboxProps } = useRecordEndedSessions({
    project,
    projectPath,
    lookup,
    announceStatus,
  });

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
  const peerStaleLinks = useRecordHostStore((s) => s.peerStaleLinks);
  const peerCantHear = useRecordHostStore((s) => s.peerCantHear);
  const peerClipped = useMemo(
    () => peerClipCounts(room.hostSegments, snapshot, host?.participant_id),
    [room.hostSegments, snapshot, host?.participant_id],
  );
  const people = roomPeople(snapshot, {
    youId: HOST_PARTICIPANT_ID,
    youLevel: level,
    youSpeaking: level > SPEAKING_FRACTION && !host?.muted,
    dropped: room.offline,
    clipped: room.takeClipping?.regions.length ?? 0,
    peerLevels,
    peerClipped,
    peerStaleLinks,
    peerCantHear,
    seesHeadphones: true,
  });
  const mutedSpeech = useMutedSpeech(cap.stream ?? null, {
    muted: host?.muted ?? false,
    counting: state === "recording",
    onAir: state === "recording" || state === "paused",
  });
  const videoStopped = useHostVideoAlert();
  const alerts = roomAlerts(
    {
      state,
      captureHealth,
      keeperError: cap.keeperError,
      incompleteTakes: cap.incompleteTakes,
      micLost: cap.micLost,
      startNeedsMic: room.blockers.some(
        ({ key }) => key === "nobody_recording",
      ),
      sinkError: room.sinkError,
      uploadError: room.upload.error,
      recoverable: room.upload.recoverable && state === "stopped",
      monitorError: cap.monitorError,
      transportError: endRoom.error ?? room.transportError,
      hydrateError: room.hydrateError,
      clipping: clippingGate(room.takeClipping?.regions ?? []),
      mutedSpeech,
      micCheckFailed: cap.micCheckFailed,
      videoStopped,
      staleLinks: staleLinkNames(people, peerStaleLinks),
      cantHear: cantHearGroups(people, peerCantHear),
      incompleteProblems: phase.kind === "incomplete" ? phase.problems : null,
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
  const startPromptOpen = useRecordHostStore((s) => s.startPromptOpen);
  const startPrompt = snapshot ? startPromptFor(snapshot) : null;
  const startPromptView: StartPromptView | undefined =
    startPrompt &&
    !live &&
    !paused &&
    !startDisabledReason(room.startBlocked, room.blockers)
      ? {
          open: startPromptOpen,
          text: startPrompt.text,
          actionLabel: startPrompt.actionLabel,
          onWait: () => useRecordHostStore.getState().setStartPromptOpen(false),
          onStartWithout: () => {
            useRecordHostStore.getState().setStartPromptOpen(false);
            room.runCommand("record.start", { without: startPrompt.ids });
          },
        }
      : undefined;
  useCloseHiddenStartPrompt(startPromptView?.open === true, phase.kind);
  const { onCreateRoom, onCreateSoloRoom, ourRoom } = useSoloRoomStart({
    room,
    project,
    state,
    hasSnapshot: snapshot !== null,
    startPromptOpen: startPromptView?.open === true,
  });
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

  const unreadStore = useRoomUnreadStore(snapshot?.session_id);
  const viewerWidth = roomViewerWidth(shell, landscape);

  const roomProps: RoomViewProps | null = snapshot
    ? {
        seat: "host",
        title: project?.meta.name ?? "",
        sessionName: sessionName ?? undefined,
        people,
        lookingIn: lookingInCount(snapshot.watchers),
        phase: withCaptureGaps(phase, cap.incompleteTakes),
        viewerWidth,
        alerts,
        defaultNotesOpen: !(shell === "phone" && ourRoom),
        collapseNotesInTake: true,
        unreadStore,
        notes: noteItems(snapshot, host?.participant_id),
        notesDisabledReason: liveTakeOpen(state)
          ? undefined
          : COMMENTS_CLOSED_REASON,
        selfId: host?.participant_id ?? "p_host",
        onSendNote: (note) => room.liveComments.postNote(note.text),
        onInvite: () => runPointerCommand("share.manage", { at: "record" }),
        recordedCap: snapshot.caps?.recorded,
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
        startPrompt: startPromptView,
        onMute: host ? () => room.setMuted(!host.muted) : undefined,
        onComment: room.liveComments.postMarker,
        onPause: () =>
          room.runCommand(paused ? "record.resume" : "record.pause"),
        onStopPaused: canRecord
          ? () => confirmStopTake(() => room.runCommand("record.stop"))
          : undefined,
        onMore: () => setMoreOpen(true),
        onSelfPress: () => setDeviceOpen(true),
        onRemovePerson: canRecord ? confirmRemovePerson : undefined,
        takes,
        target: targetChip,
        liveVideo: <HostVideoSlot snapshot={snapshot} people={people} />,
      }
    : null;

  const goneGuests = useGoneGuestNotices(people, phase);
  const { notices, srNotes } = buildRecordStageNotes({
    snapshot,
    takeAnnouncement,
    hearing: cap.hearing,
    lookingInAnnouncement,
    rosterAnnouncement,
    offline: room.offline,
    reconnectCopy: room.reconnectCopy,
    micCopy: room.micCopy,
    micFailed: room.micFailed,
    micLost: cap.micLost,
    micError: cap.micError,
    micStatus: cap.micStatus,
    doneNotice: room.doneNotice,
    onRetryMic: cap.onRetryMic,
    goneGuests,
    arrivals,
  });
  const toneAvailable = state === "lobby" || state === "stopped";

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
      video={liveRoomVideoOf(snapshot)}
      lastSession={lastSession}
      now={now}
      endedCards={endedCards}
      inbox={inboxProps}
      storage={
        <RecordStorageNotes
          projectPath={projectPath}
          betweenTakes={toneAvailable}
          stopped={state === "stopped"}
        />
      }
      notices={notices}
      srNotes={srNotes}
      more={
        <RecordStageSheets
          snapshot={snapshot}
          room={room}
          shell={shell}
          elapsed={elapsed}
          inputs={inputs}
          micStatus={micStatus}
          micStillWaiting={micStillWaiting}
          sheetMic={sheetMic}
          moreOpen={moreOpen}
          setMoreOpen={setMoreOpen}
          deviceOpen={deviceOpen}
          setDeviceOpen={setDeviceOpen}
        />
      }
      onCreateRoom={onCreateRoom}
      onCreateSoloRoom={onCreateSoloRoom}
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
