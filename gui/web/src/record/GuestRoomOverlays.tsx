import { DeviceSheet } from "../system/DeviceSheet";
import { JoinSheet } from "../system/JoinSheet";
import type { HeadphonesRule, JoinMicAction } from "../system/joinSheetModel";
import type { ViewerWidth } from "../system/roomViewModel";
import { deviceMic, deviceTone, type useSheetMic } from "./deviceSheet";
import { joinMic } from "./guestRoomModel";
import type { GuestRoomSessionView } from "./guestRoomSessionModel";
import { joinSheetRoom } from "./joinRoom";
import { LeaveUnsentDialog } from "./LeaveUnsentDialog";
import { SaveAnnouncer } from "./SaveAnnouncer";
import type { SaveLine } from "./saveStatus";
import { HEARING_COPY, LOCAL_KEEPER_COPY } from "./types";
import type { GuestRoom } from "./useGuestRoom";
import { videoLeaveWords } from "./useGuestVideoSend";
import { recordSyncErrorCopy } from "./useRecordSync";
import type { useTakeAnnouncement } from "./useTakeAnnouncement";

export type GuestRoomOverlaysProps = {
  room: GuestRoom;
  view: Pick<
    GuestRoomSessionView,
    | "host"
    | "lookingIn"
    | "seenByRoom"
    | "micNotes"
    | "storageBlocker"
    | "lostTake"
    | "spokenVideoLine"
    | "spokenSettledLine"
    | "leaveAsk"
  >;
  sheetOpen: boolean;
  deviceOpen: boolean;
  onCloseDevice: () => void;
  sheetMic: ReturnType<typeof useSheetMic>;
  headphonesGate: HeadphonesRule;
  lowStorage: boolean;
  onMicAction: (action: JoinMicAction) => void;
  joining: boolean;
  videoCapable: boolean;
  onJoin: () => void;
  onDecline: () => void;
  viewerWidth: ViewerWidth;
  onAir: boolean;
  announcement: { text: string | null; seq: number };
  toneAnnouncement: { text: string; seq: number } | null;
  preRollAnnouncement: { text: string; seq: number } | null;
  takeAnnouncement: ReturnType<typeof useTakeAnnouncement>;
  leavePromptOpen: boolean;
  leavePageOnly: boolean;
  onFinishSending: () => void;
  onLeaveLater: () => void;
  saveLines: readonly SaveLine[];
};

/**
 * Presentation overlays and polite live-region announcements for the live
 * guest and producer room.
 */
export function GuestRoomOverlays({
  room,
  view,
  sheetOpen,
  deviceOpen,
  onCloseDevice,
  sheetMic,
  headphonesGate,
  lowStorage,
  onMicAction,
  joining,
  videoCapable,
  onJoin,
  onDecline,
  viewerWidth,
  onAir,
  announcement,
  toneAnnouncement,
  preRollAnnouncement,
  takeAnnouncement,
  leavePromptOpen,
  leavePageOnly,
  onFinishSending,
  onLeaveLater,
  saveLines,
}: GuestRoomOverlaysProps) {
  const {
    producer,
    snapshot,
    me,
    name,
    setName,
    headphones,
    setHeadphones,
    retryStorage,
    setDeviceId,
    liveMedia,
    liveLock,
    producerJoined,
    consented,
    error,
    output,
    roomTone,
    mic,
    monitor,
    connected,
    keeperActions,
  } = room;
  const state = snapshot?.state;

  return (
    <>
      {sheetOpen ? (
        <JoinSheet
          seat={producer ? "producer" : "guest"}
          {...joinSheetRoom(snapshot, me, name)}
          host={view.host}
          lookingIn={view.lookingIn}
          seenByRoom={view.seenByRoom}
          name={name}
          onNameChange={setName}
          mic={joinMic(sheetMic.input, sheetMic.options)}
          micNotes={view.micNotes}
          headphones={headphones}
          headphonesRule={headphonesGate}
          onHeadphonesChange={setHeadphones}
          lowStorage={lowStorage}
          blocker={view.storageBlocker}
          onBlockerAction={retryStorage}
          onMicAction={onMicAction}
          onInputChange={setDeviceId}
          joining={producer ? producerJoined : joining && consented !== true}
          videoCapable={videoCapable}
          mediaServer={liveMedia === "sfu"}
          liveLock={liveLock}
          take={state === "recording" || state === "paused" ? state : undefined}
          notice={
            producer && !producerJoined
              ? (recordSyncErrorCopy(error) ?? undefined)
              : undefined
          }
          onJoin={onJoin}
          onDecline={onDecline}
        />
      ) : null}
      {deviceOpen && !sheetOpen && !producer ? (
        <DeviceSheet
          viewerWidth={viewerWidth === "desktop" ? "desktop" : "phone"}
          mic={deviceMic(sheetMic.input, sheetMic.options)}
          micNotes={view.micNotes}
          onMicAction={onMicAction}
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
          onClose={onCloseDevice}
        />
      ) : null}
      <div aria-live="polite" className="sr-only">
        {takeAnnouncement.deviceLine ? <p>{LOCAL_KEEPER_COPY}</p> : null}
        {takeAnnouncement.line ? (
          <p key={`take-${takeAnnouncement.line.seq}`}>
            {takeAnnouncement.line.text}
          </p>
        ) : null}
        {monitor.hearing && connected ? <p>{HEARING_COPY}</p> : null}
        {keeperActions.notice ? <p>{keeperActions.notice}</p> : null}
        {view.lostTake ? <p>{view.lostTake}</p> : null}
        {view.spokenVideoLine &&
        view.spokenVideoLine !== view.spokenSettledLine ? (
          <p>{view.spokenVideoLine}</p>
        ) : null}
        {view.spokenSettledLine ? <p>{view.spokenSettledLine}</p> : null}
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
        {...videoLeaveWords(view.leaveAsk, leavePageOnly)}
        onFinishSending={onFinishSending}
        onLeaveLater={onLeaveLater}
        waitingMessage={
          view.leaveAsk === "audio" && keeperActions.limited
            ? keeperActions.notice
            : null
        }
        onSaveLocalCopy={
          view.leaveAsk === "audio" ? keeperActions.download : undefined
        }
        downloadBusy={
          keeperActions.busy && keeperActions.running === "download"
        }
      />
      <SaveAnnouncer lines={saveLines} />
    </>
  );
}
