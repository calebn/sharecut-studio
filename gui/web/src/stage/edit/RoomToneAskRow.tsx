import type { RoomToneAskView } from "../../record";
import { ROOM_TONE_KEEP_LABEL, ROOM_TONE_USE_NEW_LABEL } from "../../record";
import { CommandButton } from "../../ui";

export function RoomToneAskRow({
  ask,
  disabledReason,
}: {
  ask: Pick<
    RoomToneAskView,
    "trackId" | "sessionId" | "participantId" | "text"
  >;
  disabledReason?: string;
}) {
  const args = {
    trackId: ask.trackId,
    sessionId: ask.sessionId,
    participantId: ask.participantId,
  };
  return (
    <>
      <p className="stage-host-note stage-host-participant-detail">
        {ask.text}
      </p>
      <div className="stage-host-actions stage-host-participant-actions">
        <CommandButton
          commandId="track.replaceRoomTone"
          args={args}
          disabledReason={disabledReason}
        >
          {ROOM_TONE_USE_NEW_LABEL}
        </CommandButton>
        <CommandButton
          commandId="track.keepRoomTone"
          args={args}
          disabledReason={disabledReason}
        >
          {ROOM_TONE_KEEP_LABEL}
        </CommandButton>
      </div>
    </>
  );
}
