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
import type { JoinMicAction } from "../system/joinSheetModel";
import { RoomView } from "../system/RoomView";
import { roomViewerWidth } from "../system/roomViewModel";
import { SKELETON_RETRY_MS } from "../system/Skeleton";
import { TakesTray } from "../system/TakesTray";
import { useSheetMic } from "./deviceSheet";
import { GuestBootFailureCover } from "./GuestBootFailureCover";
import { GuestCovers } from "./GuestCovers";
import { GuestLoadingView } from "./GuestLoadingView";
import { GuestRoomOverlays } from "./GuestRoomOverlays";
import { hostGoneMidTake } from "./guestRoomModel";
import {
  buildGuestRoomSessionView,
  buildMicLostDetail,
  buildNotesDisabledReason,
  buildSheetOpenState,
} from "./guestRoomSessionModel";
import { deviceWork } from "./guestTakeOutcome";
import { headphonesRule, readHeadphonesEnv } from "./headphonesRule";
import { clearLeftAudioReserves } from "./keeper/audioReserve";
import { noteItems } from "./noteItems";
import { RecordRecoveryView } from "./RecordRecoveryView";
import type { RecordLiveBootstrap } from "./recordBootstrap";
import { ownSaveLines } from "./saveStatus";
import { useStorageHeadroom } from "./storageQuota";
import { isAudioUploadPriorityActive } from "./upload/useRecordUpload";
import { useCoverVideoCopies } from "./useCoverVideoCopies";
import {
  type KeeperIdentity,
  useGuestRoom,
  useRecordBootstrap,
} from "./useGuestRoom";
import { useGuestTakeViews } from "./useGuestTakeViews";
import { useGuestVideoSend } from "./useGuestVideoSend";
import { useHostGoneWait } from "./useHostGoneWait";
import { useInputPeakDb } from "./useInputPeakDb";
import { useLateRoomTone } from "./useLateRoomTone";
import { useMutedSpeech } from "./useMutedSpeech";
import { useRoomLiveVideoCapable } from "./useRoomLiveVideoCapable";
import {
  usePreRollAnnouncement,
  useRoomToneAnnouncement,
} from "./useRoomToneAnnouncement";
import { useRoomToneRound } from "./useRoomToneRound";
import { useRosterAnnouncer } from "./useRosterAnnouncer";
import { useTakeAnnouncement } from "./useTakeAnnouncement";
import { videoAllowsClose } from "./videoSendStatus";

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
    keeper,
    upload,
    uploadTransport,
    takeClippings,
    keeperActions,
    roomTone,
    liveComments,
    deviceId,
    setProducerJoined,
    producerDismissed,
    setProducerDismissed,
    resumeUpload,
  } = room;

  const shell = useViewportClass();
  const viewerWidth = roomViewerWidth(shell, useLandscape());
  const slow = useAfter(bootstrap ? null : SKELETON_RETRY_MS);
  const state = snapshot?.state;
  const onAir = state === "recording" || state === "paused";
  const producerOutside = producer && !me;
  const recorded = !producer && consented === true;

  const { latestAtMs: receivedAt, ownAtMs } = useSnapshotReceivedAt(snapshot);
  const elapsed = useElapsedSince(
    receivedAt,
    state === "recording" || state === "lobby",
  );
  const meter = useInputPeakDb(producer ? null : mic.stream);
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
      detail: buildMicLostDetail(mic),
      slow: mic.promptSlow,
    },
  );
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
  const takeAnnouncement = useTakeAnnouncement(
    snapshot,
    producer ? (me ? "producer" : null) : consented === true ? "guest" : null,
    keeper.recordingLocally && !keeper.error && !keeper.noAudio,
    !producer,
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

  const sheetOpen = buildSheetOpenState(room, { rejoinOpen, carried });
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
    room.shareName();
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
  const view = buildGuestRoomSessionView(room, {
    sheetOpen,
    onAir,
    recorded,
    elapsed,
    levelDb: meter.levelDb,
    mutedSpeech,
    lateRoomTone,
    outcome,
    videoSummary: video.summary,
    videoAsks: video.asks,
    removedPhase,
    removedVideoLeft,
    onRetry,
  });

  const hostGoneLong = useHostGoneWait(
    !producer && hostGoneMidTake(view.people, view.phase, connected),
  );
  if (leavePromptOpen && view.leaveAsk === null) {
    setLeavePromptOpen(false);
  }
  const handleLeave = () => {
    if (view.leaveAsk !== null) {
      setLeavePromptOpen(true);
      return;
    }
    room.leave();
  };
  const handleFinishSending = () => {
    setLeavePromptOpen(false);
    if (view.leaveAsk === "audio") {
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

  useDocumentTitle(view.tabTitle);
  if (view.cover) {
    return (
      <GuestCovers
        cover={view.cover}
        recoveryNotice={view.endedRecoveryNotice}
        status={keeperActions.error ?? keeperActions.notice}
        onOnline={room.bootError === "network" ? onRetry : undefined}
        onlineMissed={onlineMissed}
        videoCopies={
          view.showCoverVideoCopies && loadCoverCopies ? (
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

  const declined = producer
    ? producerDismissed
      ? { onJoin: () => setProducerDismissed(false) }
      : undefined
    : consented === false && !rejoinOpen
      ? { onJoin: rejoin, blocker: view.storageBlocker }
      : undefined;
  const micAction = (action: JoinMicAction) => {
    meterRef.current.resume();
    if (action === "allow") {
      mic.request();
    } else {
      // A blocked mic shows "How to allow" and tells the guest to
      // retry once the site is unblocked, so both ask again.
      mic.retry();
    }
  };

  return (
    <>
      <RoomView
        page
        seat={producer ? "producer" : "guest"}
        title={episodeName || "Recording"}
        people={view.people}
        lookingIn={view.lookingIn}
        phase={view.roomPhase}
        viewerWidth={viewerWidth}
        alerts={view.alerts}
        notes={noteItems(snapshot, me?.participant_id)}
        selfId={me?.participant_id ?? ""}
        focusTitle={retried || (producer && !!me)}
        onSendNote={(note) => liveComments.postNote(note.text)}
        notesDisabledReason={buildNotesDisabledReason(me, state)}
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
          videoLine: view.videoLine,
          videoLineSpoken: view.dockSpoken,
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
            people={view.people}
            headingLevel={2}
            liveMedia={room.liveMedia}
            iceDiagnostics={room.monitor?.iceDiagnostics}
            videoEnabled={videoEnabledProp}
            bootstrapCapabilities={initialBootstrap.capabilities}
            bootstrapVideoEnabled={initialBootstrap.video_enabled}
            uploader={room.videoUploader}
            onSendSummary={video.onSendSummary}
            quietSend={view.dockSpoken}
          />
        }
      />
      <GuestRoomOverlays
        room={room}
        view={view}
        sheetOpen={sheetOpen}
        deviceOpen={deviceOpen}
        onCloseDevice={() => setDeviceOpen(false)}
        sheetMic={sheetMic}
        headphonesGate={headphonesGate}
        lowStorage={headroom.status === "low"}
        onMicAction={micAction}
        joining={joining}
        videoCapable={videoCapable}
        onJoin={join}
        onDecline={decline}
        viewerWidth={viewerWidth}
        onAir={onAir}
        announcement={announcement}
        toneAnnouncement={toneAnnouncement}
        preRollAnnouncement={preRollAnnouncement}
        takeAnnouncement={takeAnnouncement}
        leavePromptOpen={leavePromptOpen}
        leavePageOnly={video.asks && video.summary.pageOnly}
        onFinishSending={handleFinishSending}
        onLeaveLater={handleLeaveLater}
        saveLines={saveLines}
      />
    </>
  );
}
