import {
  useCallback,
  useEffect,
  useInsertionEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { flushSync } from "react-dom";
import { useAfter } from "../hooks/useAfter";
import { useDocumentTitle } from "../hooks/useDocumentTitle";
import { useElapsedSince } from "../hooks/useElapsedSince";
import { useLandscape } from "../hooks/useLandscape";
import { useSnapshotReceivedAt } from "../hooks/useSnapshotReceivedAt";
import { useViewportClass } from "../hooks/useViewportClass";
import { RecordRoomLiveVideo } from "../panels/RecordRoomLiveVideo";
import { VideoCopies } from "../panels/VideoCopies";
import { DeviceSheet } from "../system/DeviceSheet";
import { JoinSheet } from "../system/JoinSheet";
import type { JoinMicAction } from "../system/joinSheetModel";
import { RoomView } from "../system/RoomView";
import { lookingInCount, roomViewerWidth } from "../system/roomViewModel";
import { SKELETON_RETRY_MS } from "../system/Skeleton";
import { TakesTray } from "../system/TakesTray";
import { dbToFraction } from "../ui/metering";
import { clippingGate } from "./alertGates";
import { deviceMic, deviceTone, useSheetMic } from "./deviceSheet";
import { GuestBootFailureCover } from "./GuestBootFailureCover";
import { type GuestCoverRecoveryNotice, GuestCovers } from "./GuestCovers";
import { GuestLoadingView } from "./GuestLoadingView";
import {
  guestCoverProps,
  guestHostName,
  guestRoomAlerts,
  guestRoomPhase,
  holdsJoinSheet,
  hostGoneMidTake,
  joinMic,
  lostTakeDockLine,
  storageSeenBy,
} from "./guestRoomModel";
import { guestTabTitle } from "./guestTabTitle";
import { coversLocalTakes, deviceWork } from "./guestTakeOutcome";
import { tookPart } from "./guestTakeRoster";
import { headphonesRule, readHeadphonesEnv } from "./headphonesRule";
import { joinSheetRoom } from "./joinRoom";
import { clearLeftAudioReserves } from "./keeper/audioReserve";
import { LeaveUnsentDialog } from "./LeaveUnsentDialog";
import {
  COMMENTS_CLOSED_REASON,
  COMMENTS_NOT_IN_ROOM_REASON,
  liveTakeOpen,
} from "./liveCommentQueue";
import {
  copyForMicStatus,
  MIC_SAVED_DEVICE_MISSING_COPY,
} from "./micPermission";
import { noteItems } from "./noteItems";
import { RecordRecoveryView } from "./RecordRecoveryView";
import type { RecordLiveBootstrap } from "./recordBootstrap";
import { roomPeople } from "./roomPeople";
import { roomToneCapturingAlert } from "./roomTone";
import { SaveAnnouncer } from "./SaveAnnouncer";
import { ownSaveLines } from "./saveStatus";
import { useStorageHeadroom } from "./storageQuota";
import {
  guestStorageBlocker,
  HEARING_COPY,
  LOCAL_KEEPER_COPY,
  resolveCaptureHealth,
} from "./types";
import { isAudioUploadPriorityActive } from "./upload/useRecordUpload";
import { useCoverVideoCopies } from "./useCoverVideoCopies";
import {
  type KeeperIdentity,
  useGuestRoom,
  useRecordBootstrap,
} from "./useGuestRoom";
import { useGuestTakeViews } from "./useGuestTakeViews";
import {
  ownTileSaving,
  useGuestVideoSend,
  videoLeaveWords,
} from "./useGuestVideoSend";
import { useHostGoneWait } from "./useHostGoneWait";
import { useInputPeakDb } from "./useInputPeakDb";
import { useLateRoomTone } from "./useLateRoomTone";
import { useMutedSpeech } from "./useMutedSpeech";
import { useProducerGuestsSeeNotes } from "./useProducerGuestsSeeNotes";
import { recordSyncErrorCopy } from "./useRecordSync";
import { useRoomLiveVideoCapable } from "./useRoomLiveVideoCapable";
import {
  usePreRollAnnouncement,
  useRoomToneAnnouncement,
} from "./useRoomToneAnnouncement";
import { useRoomToneRound } from "./useRoomToneRound";
import { useRosterAnnouncer } from "./useRosterAnnouncer";
import {
  videoAllowsClose,
  videoCover,
  videoDockLine,
  videoRoomPhase,
  videoUnplacedLine,
} from "./videoSendStatus";

const SPEAKING_FRACTION = 0.2;

/**
 * The guest and producer room: loads bootstrap first so `record_recovery`
 * links mount the dedicated upload-only view without ever opening a live room
 * socket, requesting mic access, or rendering JoinSheet.
 */
export function GuestRoomApp({
  token,
  videoEnabled,
}: {
  token: string;
  videoEnabled?: boolean;
}) {
  const [attempt, setAttempt] = useState(0);
  const cameOnline = useRef(false);
  useEffect(() => void clearLeftAudioReserves(), []);
  useEffect(() => {
    const mark = () => {
      cameOnline.current = true;
    };
    window.addEventListener("online", mark);
    return () => window.removeEventListener("online", mark);
  }, []);
  const identity = useRef<KeeperIdentity | null>(null);
  const [carried, setCarried] = useState<KeeperIdentity | null>(null);
  const rememberIdentity = useCallback((next: KeeperIdentity) => {
    identity.current = next;
  }, []);
  const onRetry = useCallback(() => {
    cameOnline.current = false;
    setCarried(identity.current);
    setAttempt((n) => n + 1);
  }, []);
  const onlineMissed = useCallback(() => cameOnline.current, []);
  const boot = useRecordBootstrap(token, attempt);

  if (boot.failure !== null) {
    return (
      <GuestBootFailureCover
        token={token}
        failure={boot.failure}
        onRetry={onRetry}
        onlineMissed={onlineMissed}
      />
    );
  }
  if (!boot.bootstrap) {
    return (
      <GuestLoadingView key={attempt} retried={attempt > 0} onRetry={onRetry} />
    );
  }
  if (boot.bootstrap.mode === "record_recovery") {
    return <RecordRecoveryView bootstrap={boot.bootstrap} token={token} />;
  }
  return (
    <GuestRoomSession
      key={attempt}
      token={token}
      bootstrap={boot.bootstrap}
      videoEnabled={videoEnabled}
      retried={attempt > 0}
      carried={carried}
      onIdentity={rememberIdentity}
      onRetry={onRetry}
      onlineMissed={onlineMissed}
    />
  );
}

function GuestRoomSession({
  token,
  bootstrap: initialBootstrap,
  videoEnabled: videoEnabledProp,
  retried,
  carried,
  onIdentity,
  onRetry,
  onlineMissed,
}: {
  token: string;
  bootstrap: RecordLiveBootstrap;
  videoEnabled?: boolean;
  retried: boolean;
  carried: KeeperIdentity | null;
  onIdentity: (identity: KeeperIdentity) => void;
  onRetry: () => void;
  onlineMissed: () => boolean;
}) {
  const [rejoinOpen, setRejoinOpen] = useState(false);
  const [joining, setJoining] = useState(false);
  const [deviceOpen, setDeviceOpen] = useState(false);
  const [leavePromptOpen, setLeavePromptOpen] = useState(false);
  const [headphonesGate] = useState(() => headphonesRule(readHeadphonesEnv()));
  const room = useGuestRoom(token, {
    bootstrap: initialBootstrap,
    rejoining: rejoinOpen,
    carried,
  });
  const liveGuestsSeeNotes = useProducerGuestsSeeNotes(room);
  const { keeperIdentity } = room;
  useEffect(() => {
    if (keeperIdentity) {
      onIdentity(keeperIdentity);
    }
  }, [keeperIdentity, onIdentity]);
  const {
    bootstrap,
    producer,
    episodeName,
    snapshot,
    me,
    send,
    connected,
    consented,
    declineHere,
    clearDecline,
    error,
    failure,
    clearError,
    mic,
    staleMic,
    sink,
    sinkError,
    storageRequired,
    retryStorage,
    keeper,
    monitor,
    output,
    upload,
    uploadTransport,
    takeClipping,
    takeClippings,
    keeperActions,
    roomTone,
    liveComments,
    name,
    setName,
    shareName,
    headphones,
    setHeadphones,
    deviceId,
    setDeviceId,
    producerJoined,
    setProducerJoined,
    producerDismissed,
    setProducerDismissed,
    socketMode,
    counted,
    resumeUpload,
  } = room;

  const shell = useViewportClass();
  const viewerWidth = roomViewerWidth(shell, useLandscape());
  const slow = useAfter(bootstrap ? null : SKELETON_RETRY_MS);
  const state = snapshot?.state;
  const onAir = state === "recording" || state === "paused";
  const producerOutside = producer && !me;
  const recorded = !producer && consented === true;
  const host = guestHostName(snapshot);

  const { latestAtMs: receivedAt, ownAtMs } = useSnapshotReceivedAt(snapshot);
  const elapsed = useElapsedSince(
    receivedAt,
    state === "recording" || state === "lobby",
  );
  const meter = useInputPeakDb(producer ? null : mic.stream);
  const lostDetail =
    mic.status === "lost" ||
    mic.status === "unavailable" ||
    mic.status === "error"
      ? (mic.error ?? copyForMicStatus(mic.status) ?? undefined)
      : undefined;
  const sheetMic = useSheetMic(
    { status: mic.status, stream: mic.stream, devices: mic.devices },
    {
      deviceId,
      stale: staleMic,
      levelDb: meter.levelDb,
      clipped: meter.clipped,
      // The keeper's Stop flush may still settle after the room is stopped; a
      // failed one stays "finalizing" until reload, so it must not hold the lock.
      inputLocked: onAir || (keeper.finalizing && keeper.error === null),
      detail: lostDetail,
      slow: mic.promptSlow,
    },
  );
  const level = dbToFraction(meter.levelDb, -60);
  const headroom = useStorageHeadroom();

  useRoomToneRound({
    snapshot,
    participantId: me?.participant_id ?? null,
    consented,
    roomTone,
  });
  const lateRoomTone = useLateRoomTone({
    snapshot,
    me,
    producer,
    declined: consented === false,
    transport: uploadTransport,
    roomTone,
  });
  const announcement = useRosterAnnouncer(snapshot, me?.participant_id ?? null);
  const toneAnnouncement = useRoomToneAnnouncement(roomTone.status);
  const preRollAnnouncement = usePreRollAnnouncement(
    snapshot?.pre_roll?.round ?? null,
    snapshot !== null && snapshot !== undefined,
  );
  const saveLines = useMemo(
    () => ownSaveLines(upload.segments),
    [upload.segments],
  );

  const { outcome, clippedTakes } = useGuestTakeViews({
    producer,
    snapshot,
    me,
    upload,
    local: room.local,
    captureSettled: room.captureSettled,
    accessEnded: room.accessEnded,
    clippings: takeClippings,
  });

  const micRef = useRef(mic);
  const meterRef = useRef(meter);
  useInsertionEffect(() => {
    micRef.current = mic;
    meterRef.current = meter;
  }, [mic, meter]);

  const [joinObservation, setJoinObservation] = useState({
    consented,
    failure,
    connected,
  });
  if (
    joinObservation.consented !== consented ||
    joinObservation.failure !== failure ||
    joinObservation.connected !== connected
  ) {
    setJoinObservation({ consented, failure, connected });
    if (consented !== null || failure !== null || !connected) {
      setJoining(false);
    }
    if (error && producerOutside) {
      setProducerJoined(false);
    }
    if (consented === true) {
      setRejoinOpen(false);
    }
  }

  const recovering =
    state === "stopped" &&
    (upload.pending ||
      upload.total > 0 ||
      upload.retrying ||
      !!upload.error ||
      upload.recoverable);
  const sheetHeld = holdsJoinSheet({
    state,
    consented,
    snapshot,
    me,
    upload,
    local: room.local,
  });
  const awaitingRejoin = carried !== null && snapshot === null;
  const guestSheet =
    !producer &&
    ((consented === null && !recovering && !sheetHeld && !awaitingRejoin) ||
      (rejoinOpen && consented !== true));
  const producerSheet = producerOutside && !producerDismissed;
  const sheetOpen = guestSheet || producerSheet;
  if (sheetOpen && deviceOpen) {
    setDeviceOpen(false);
  }

  const join = () => {
    meterRef.current.resume();
    if (producer) {
      clearError();
      setProducerJoined(true);
      return;
    }
    clearDecline();
    shareName();
    setJoining(true);
    if (send("Consent", { accepted: true }) === false) {
      setJoining(false);
    }
  };
  const decline = () => {
    if (producer) {
      setProducerJoined(false);
      setProducerDismissed(true);
      clearError();
      return;
    }
    setRejoinOpen(false);
    declineHere();
  };
  // The mic was released on Not now, and a stream opens only inside a click:
  // commit the reopened state first so this same click can ask for it.
  const rejoin = () => {
    flushSync(() => {
      setRejoinOpen(true);
      clearDecline();
    });
    micRef.current.request();
    meterRef.current.resume();
  };

  const mutedSpeech = useMutedSpeech(producer ? null : mic.stream, {
    muted: recorded && (me?.muted ?? false),
    counting: state === "recording",
    onAir,
  });
  const micNeedsAttention =
    recorded && onAir && (mic.lost || mic.stream === null);
  const captureHealth = resolveCaptureHealth(
    !!keeper.error,
    micNeedsAttention ? (mic.pending ? "pending" : "failed") : null,
    keeper.noAudio,
  );
  const clipped = takeClipping?.regions.length ?? 0;
  // A partial take's upload error only explains Finish saving; one action is enough.
  const recoverable = !producer && upload.recoverable && state === "stopped";
  const inTake = !producer && tookPart(snapshot, me);
  const saved = outcome?.kind === "saved" || outcome?.kind === "partly-saved";
  const savedUnreadable = saved && room.local.kind === "unreadable";
  const phase = guestRoomPhase(snapshot, {
    elapsedSinceSnapshotMs: elapsed,
    producer,
    upload: producer ? null : upload,
    outcome,
    tookPart: producer ? undefined : inTake,
    connected: connected && !upload.retrying,
  });
  const videoCapable = useRoomLiveVideoCapable({
    videoEnabled: videoEnabledProp,
    bootstrapVideoEnabled: initialBootstrap.video_enabled,
    bootstrapCapabilities: initialBootstrap.capabilities,
    snapshot,
  });
  const video = useGuestVideoSend({
    sends: Boolean(room.videoUploader) && videoCapable,
    onAir,
  });
  const removedPhase = room.removedSend.phase;
  const removedVideoLeft =
    removedPhase.kind === "closed" ||
    removedPhase.kind === "unsent" ||
    (removedPhase.kind === "saved" && removedPhase.videoCutShort);
  const loadCoverCopies = useCoverVideoCopies(
    keeperIdentity,
    video.summary,
    removedPhase.kind === "saved" || removedPhase.kind === "unsent"
      ? removedPhase.videoHeld
      : null,
  );
  const roomPhase = videoRoomPhase(phase, video.summary);
  const videoLine =
    roomPhase === phase ? undefined : videoDockLine(video.summary, host);
  const spokenVideoLine =
    video.summary.phase === "held" || video.summary.phase === "stopped"
      ? videoLine
      : undefined;
  const spokenUnplacedLine =
    roomPhase === phase ? undefined : videoUnplacedLine(video.summary);
  const dockSpoken =
    videoLine !== undefined &&
    (videoLine === spokenVideoLine || videoLine === spokenUnplacedLine);
  const lostTake = producer ? null : lostTakeDockLine(phase, host);
  const alerts = guestRoomAlerts(
    {
      state,
      captureHealth,
      keeperError: keeper.error,
      micLost: micNeedsAttention,
      sinkError: sheetOpen || !recorded || savedUnreadable ? null : sinkError,
      uploadError: producer || recoverable || saved ? null : upload.error,
      recoverable,
      monitorError: monitor.error,
      transportError: producerOutside ? null : recordSyncErrorCopy(error),
      clipping: !producer && clippingGate(takeClipping?.regions ?? []),
      mutedSpeech,
      phase,
      inTake,
      uploadRetrying: upload.retrying,
      micCheckFailed: keeper.micCheckFailed,
      notice: keeperActions.notice,
    },
    {
      retryMic: mic.retry,
      checkMic: keeper.checkMic,
      retryStorage,
      retryKeeper: state === "recording" ? keeper.retry : undefined,
      retryMonitor: monitor.retry,
      resumeUpload,
      recover: keeperActions.recover,
      dismiss: clearError,
    },
  ).map((alert) =>
    alert.kind === "saving-failed" && keeperActions.download
      ? { ...alert, onSecondaryAction: keeperActions.download }
      : alert,
  );
  if (lateRoomTone) {
    alerts.push(lateRoomTone);
  }
  const capturingTone = roomToneCapturingAlert({
    status: roomTone.status,
    clock: roomTone.clock,
    endEarly: roomTone.endEarly,
    cancel: roomTone.cancel,
  });
  if (capturingTone) alerts.push(capturingTone);
  if (keeperActions.error)
    alerts.push({ kind: "generic", message: keeperActions.error });

  const meId = me?.participant_id;
  const watchers = lookingInCount(snapshot?.watchers);
  const ownLook = producerOutside && watchers > 0 ? 1 : 0;
  const lookingIn = watchers - ownLook;
  const seenByRoom =
    producer && socketMode === "watch" && connected && counted && ownLook > 0;
  const people = roomPeople(snapshot, {
    youId: meId ?? null,
    youLevel: level,
    youSpeaking: level > SPEAKING_FRACTION && !me?.muted,
    dropped: !connected,
    clipped,
    peerLevels: monitor.levels,
    seesHeadphones: producer,
    saving:
      meId && state === "stopped" && !producer
        ? {
            [meId]: ownTileSaving(
              outcome,
              phase,
              roomPhase,
              video.summary.percent,
            ),
          }
        : undefined,
  });

  const hostGoneLong = useHostGoneWait(
    !producer && hostGoneMidTake(people, phase, connected),
  );

  const unsentLocalOnLeave =
    !producer &&
    !onAir &&
    consented !== false &&
    !saved &&
    (room.localRecording ||
      upload.recoverable ||
      (room.local.kind === "read" && !coversLocalTakes(upload, room.local)));
  const leaveAsk = unsentLocalOnLeave ? "audio" : video.asks ? "video" : null;
  if (leavePromptOpen && leaveAsk === null) {
    setLeavePromptOpen(false);
  }
  const handleLeave = () => {
    if (leaveAsk !== null) {
      setLeavePromptOpen(true);
      return;
    }
    room.leave();
  };
  const handleFinishSending = () => {
    setLeavePromptOpen(false);
    if (leaveAsk === "audio") {
      if (upload.recoverable && keeperActions.recover) {
        keeperActions.recover();
      } else {
        resumeUpload();
      }
    }
    room.resumeVideo();
  };
  const handleDone = () => {
    if (video.asks) {
      setLeavePromptOpen(true);
      return;
    }
    room.leave();
    if (videoAllowsClose(video.summary)) {
      window.close();
    }
  };
  const handleLeaveLater = () => {
    setLeavePromptOpen(false);
    room.leave();
  };

  const endedRecoveryNotice: GuestCoverRecoveryNotice | null =
    room.accessEnded &&
    !room.removed &&
    !producer &&
    !saved &&
    !keeperActions.downloaded &&
    (room.localRecording || upload.recoverable || room.localUnreadable)
      ? {
          heading: "Recordings to send",
          detail: room.localUnreadable
            ? "Browser storage couldn't be read on this device. Ask the host for a fresh recovery link and open it in the browser and device you recorded on."
            : "Ask the host for a fresh recovery link and open it in this same browser and device to finish sending, or save a local copy now.",
        }
      : null;

  const recordingSaved =
    outcome?.kind === "saved" &&
    !snapshot?.takes?.some((take) => take.discarded) &&
    room.captureSettled &&
    room.local.kind === "read" &&
    coversLocalTakes(upload, room.local) &&
    videoAllowsClose(video.summary);
  const baseCover = guestCoverProps(
    { ...room, upload },
    { onRetry, phase, outcome, recordingSaved },
  );
  const audioSaved =
    outcome?.kind === "saved" && room.captureSettled && !room.inviteClosed;
  const cover =
    baseCover && (room.left || room.accessEnded) && removedPhase.kind === "none"
      ? videoCover(baseCover, video.summary, host, audioSaved)
      : baseCover;
  useDocumentTitle(
    guestTabTitle({
      cover,
      bootstrapped: bootstrap !== null,
      seat: producer ? "producer" : "guest",
      stance: sheetOpen
        ? "joining"
        : consented === false || (producer && producerDismissed)
          ? "declined"
          : "in",
      phase: roomPhase,
      episode: episodeName,
    }),
  );
  if (cover) {
    return (
      <GuestCovers
        cover={cover}
        recoveryNotice={endedRecoveryNotice}
        status={keeperActions.error ?? keeperActions.notice}
        onOnline={room.bootError === "network" ? onRetry : undefined}
        onlineMissed={onlineMissed}
        videoCopies={
          (room.left || room.accessEnded) &&
          loadCoverCopies &&
          (removedPhase.kind === "none"
            ? !videoAllowsClose(video.summary)
            : removedVideoLeft) ? (
            <VideoCopies load={loadCoverCopies} version="" place="cover" />
          ) : undefined
        }
      />
    );
  }
  if (!bootstrap) {
    return (
      <RoomView
        lookingIn={0}
        loading
        focusTitle={retried}
        page
        seat="guest"
        title="Recording"
        people={[]}
        phase={{ kind: "waiting" }}
        viewerWidth={viewerWidth}
        alerts={slow ? [{ kind: "connecting", onAction: onRetry }] : []}
        notes={[]}
        selfId=""
        onSendNote={() => false}
      />
    );
  }

  const seenBy = storageSeenBy(snapshot, me);
  const storageBlocker = !storageRequired
    ? undefined
    : guestStorageBlocker(sinkError, sink !== null, seenBy);
  const declined = producer
    ? producerDismissed
      ? { onJoin: () => setProducerDismissed(false) }
      : undefined
    : consented === false && !rejoinOpen
      ? { onJoin: rejoin, blocker: storageBlocker }
      : undefined;
  const micNotes = [
    staleMic ? MIC_SAVED_DEVICE_MISSING_COPY : null,
    mic.settingsWarning,
    mic.status === "denied" ? copyForMicStatus("denied") : null,
  ].filter((note): note is string => !!note);
  const micAction = (action: JoinMicAction) => {
    if (action === "allow") {
      meterRef.current.resume();
      mic.request();
    } else {
      // A blocked mic shows "How to allow" and tells the guest to
      // retry once the site is unblocked, so both ask again.
      meterRef.current.resume();
      mic.retry();
    }
  };

  return (
    <>
      <RoomView
        page
        seat={producer ? "producer" : "guest"}
        title={episodeName || "Recording"}
        people={people}
        lookingIn={lookingIn}
        phase={roomPhase}
        viewerWidth={viewerWidth}
        alerts={alerts}
        notes={noteItems(snapshot, me?.participant_id)}
        selfId={me?.participant_id ?? ""}
        focusTitle={retried || (producer && !!me)}
        {...liveGuestsSeeNotes}
        onSendNote={(note) =>
          liveComments.postNote(
            note.text,
            producer ? (note.everyone ? "everyone" : "hosts") : undefined,
          )
        }
        notesDisabledReason={
          !me
            ? COMMENTS_NOT_IN_ROOM_REASON
            : liveTakeOpen(state)
              ? undefined
              : COMMENTS_CLOSED_REASON
        }
        muted={me?.muted ?? false}
        onMute={
          producer || !me
            ? undefined
            : () => send("SetMuted", { muted: !me.muted })
        }
        onComment={liveComments.postMarker}
        device={{
          hostGoneLong,
          ...deviceWork(outcome, producer ? null : upload, room.local),
          finishing: !room.captureSettled,
          capturingTone: roomTone.status === "capturing",
          videoLine,
          videoLineSpoken: dockSpoken,
        }}
        onLeave={handleLeave}
        onDone={handleDone}
        onSelfPress={producer || !me ? undefined : () => setDeviceOpen(true)}
        declined={declined}
        statusKnown={snapshot !== null}
        takes={
          clippedTakes.length > 0 ? (
            <TakesTray takes={clippedTakes} />
          ) : undefined
        }
        liveVideo={
          <RecordRoomLiveVideo
            snapshot={snapshot}
            snapshotReceivedAtMs={ownAtMs}
            keepSegmentRecords={initialBootstrap.build.upload}
            localParticipantId={me?.participant_id ?? null}
            online={room.linked}
            viewerWidth={viewerWidth}
            audioUploadActive={!producer && isAudioUploadPriorityActive(upload)}
            people={people}
            headingLevel={2}
            liveMedia={room.liveMedia}
            videoEnabled={videoEnabledProp}
            bootstrapCapabilities={initialBootstrap.capabilities}
            bootstrapVideoEnabled={initialBootstrap.video_enabled}
            uploader={room.videoUploader}
            onSendSummary={video.onSendSummary}
            quietSend={dockSpoken}
          />
        }
      />
      {sheetOpen ? (
        <JoinSheet
          seat={producer ? "producer" : "guest"}
          {...joinSheetRoom(snapshot, me, name)}
          host={host}
          lookingIn={lookingIn}
          seenByRoom={seenByRoom}
          name={name}
          onNameChange={setName}
          mic={joinMic(sheetMic.input, sheetMic.options)}
          micNotes={micNotes}
          headphones={headphones}
          headphonesRule={headphonesGate}
          onHeadphonesChange={setHeadphones}
          lowStorage={headroom.status === "low"}
          blocker={storageBlocker}
          onBlockerAction={retryStorage}
          onMicAction={micAction}
          onInputChange={setDeviceId}
          joining={producer ? producerJoined : joining && consented !== true}
          videoCapable={videoCapable}
          mediaServer={room.liveMedia === "sfu"}
          liveLock={room.liveLock}
          take={state === "recording" || state === "paused" ? state : undefined}
          notice={
            producer && !producerJoined
              ? (recordSyncErrorCopy(error) ?? undefined)
              : undefined
          }
          onJoin={join}
          onDecline={decline}
        />
      ) : null}
      {deviceOpen && !sheetOpen && !producer ? (
        <DeviceSheet
          viewerWidth={viewerWidth === "desktop" ? "desktop" : "phone"}
          mic={deviceMic(sheetMic.input, sheetMic.options)}
          micNotes={micNotes}
          onMicAction={micAction}
          onInputChange={setDeviceId}
          headphones={headphones}
          headphonesRule={headphonesGate}
          onHeadphonesChange={setHeadphones}
          output={output}
          onOutputChange={output.onChange}
          onOutputRefresh={output.refresh}
          tone={deviceTone({
            ...roomTone,
            micReady: !!mic.stream,
            captureReady: roomTone.captureReady,
            takeRunning: onAir,
          })}
          onRecordRoomTone={roomTone.record}
          onResendRoomTone={roomTone.resend}
          onEndRoomToneEarly={roomTone.endEarly}
          onCancelRoomTone={roomTone.cancel}
          onClose={() => setDeviceOpen(false)}
        />
      ) : null}
      <div aria-live="polite" className="sr-only">
        {keeper.recordingLocally && !keeper.error && !keeper.noAudio ? (
          <p>{LOCAL_KEEPER_COPY}</p>
        ) : null}
        {monitor.hearing && connected ? <p>{HEARING_COPY}</p> : null}
        {keeperActions.notice ? <p>{keeperActions.notice}</p> : null}
        {lostTake ? <p>{lostTake}</p> : null}
        {spokenVideoLine && spokenVideoLine !== spokenUnplacedLine ? (
          <p>{spokenVideoLine}</p>
        ) : null}
        {spokenUnplacedLine ? <p>{spokenUnplacedLine}</p> : null}
        {announcement.text ? (
          <p key={`roster-${announcement.seq}`}>{announcement.text}</p>
        ) : null}
        {toneAnnouncement ? (
          <p key={`tone-${toneAnnouncement.seq}`}>{toneAnnouncement.text}</p>
        ) : null}
        {preRollAnnouncement ? (
          <p key={`pre-roll-${preRollAnnouncement.seq}`}>
            {preRollAnnouncement.text}
          </p>
        ) : null}
      </div>
      <LeaveUnsentDialog
        open={leavePromptOpen}
        {...videoLeaveWords(leaveAsk, video.asks && video.summary.pageOnly)}
        onFinishSending={handleFinishSending}
        onLeaveLater={handleLeaveLater}
        onSaveLocalCopy={
          leaveAsk === "audio" ? keeperActions.download : undefined
        }
        downloadBusy={
          keeperActions.busy && keeperActions.running === "download"
        }
      />
      <SaveAnnouncer lines={saveLines} />
    </>
  );
}
