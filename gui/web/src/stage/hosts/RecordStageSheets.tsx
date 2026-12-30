import { runPointerCommand } from "../../commands/pointer";
import {
  copyForMicStatus,
  deviceMic,
  deviceTone,
  HOST_MIC_STILL_WAITING_COPY,
  type HostRoom,
  type hostMicStatus,
  MIC_SAVED_DEVICE_MISSING_COPY,
  type RecordSnapshot,
  type TakeInput as TrayInput,
  type useSheetMic,
} from "../../record";
import type { ShellBreakpoint } from "../../state/types";
import { DeviceSheet } from "../../system/DeviceSheet";
import { RecordMoreSheet } from "./RecordMoreSheet";
import { hostKept, moreSheetRoomToneReason } from "./recordStageModel";

type RecordStageSheetsProps = {
  readonly snapshot: RecordSnapshot | null;
  readonly room: HostRoom;
  readonly shell: ShellBreakpoint;
  readonly elapsed: number;
  readonly inputs: readonly TrayInput[];
  readonly micStatus: ReturnType<typeof hostMicStatus>;
  readonly micStillWaiting: boolean;
  readonly sheetMic: ReturnType<typeof useSheetMic>;
  readonly moreOpen: boolean;
  readonly setMoreOpen: (open: boolean) => void;
  readonly deviceOpen: boolean;
  readonly setDeviceOpen: (open: boolean) => void;
};

/** Renders the host Record stage's More options sheet and Device setup sheet. */
export function RecordStageSheets({
  snapshot,
  room,
  shell,
  elapsed,
  inputs,
  micStatus,
  micStillWaiting,
  sheetMic,
  moreOpen,
  setMoreOpen,
  deviceOpen,
  setDeviceOpen,
}: RecordStageSheetsProps) {
  if (!snapshot) {
    return null;
  }
  const { state, capture: cap } = room;
  const toneAvailable = state === "lobby" || state === "stopped";
  const roomToneReason = moreSheetRoomToneReason(
    snapshot,
    elapsed,
    room.roomTone.status === "capturing",
    room.transportBusy,
  );
  const micNotes = [
    cap.staleMic ? MIC_SAVED_DEVICE_MISSING_COPY : null,
    micStillWaiting ? HOST_MIC_STILL_WAITING_COPY : null,
    micStatus === "denied" ? copyForMicStatus("denied") : null,
  ].filter((note): note is string => !!note);

  return (
    <>
      <RecordMoreSheet
        open={moreOpen}
        onOpenChange={room.setMoreSheetOpen}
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
      {deviceOpen ? (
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
            ...room.roomTone,
            micReady: !!cap.stream,
            captureReady: room.sink !== null && room.roomTone.captureReady,
            takeRunning: !toneAvailable,
          })}
          onRecordRoomTone={room.roomTone.record}
          onResendRoomTone={room.roomTone.resend}
          onEndRoomToneEarly={room.roomTone.endEarly}
          onCancelRoomTone={room.roomTone.cancel}
          onClose={() => setDeviceOpen(false)}
        />
      ) : null}
    </>
  );
}
