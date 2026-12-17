import { useState } from "react";
import { CommandButton, Field } from "../../ui";
import { RoomToneAskRow } from "./RoomToneAskRow";
import type { SessionBed } from "./sessionRoomToneBeds";

export function RoomToneFromSession({
  trackId,
  beds,
  disabledReason,
}: {
  trackId: string;
  beds: readonly SessionBed[];
  disabledReason?: string;
}) {
  const [picked, setPicked] = useState("");
  const bed = beds.find((b) => b.key === picked);
  const asks = beds.filter((b) => b.matchesTrack && b.askText !== null);
  return (
    <div>
      {asks.map((b) => (
        <RoomToneAskRow
          key={b.key}
          ask={{
            trackId,
            sessionId: b.sessionId,
            participantId: b.participantId,
            text: b.askText ?? "",
          }}
          disabledReason={disabledReason}
        />
      ))}
      <Field label="Use room tone from…">
        {(control) => (
          <select
            {...control}
            className="track-sheet-select"
            value={bed ? bed.key : ""}
            disabled={disabledReason !== undefined}
            onChange={(event) => setPicked(event.target.value)}
          >
            <option value="">Choose a session</option>
            {beds.map((b) => (
              <option key={b.key} value={b.key}>
                {b.label}
              </option>
            ))}
          </select>
        )}
      </Field>
      <CommandButton
        commandId="track.replaceRoomTone"
        className="track-sheet-action"
        args={{
          trackId,
          sessionId: bed?.sessionId,
          participantId: bed?.participantId,
        }}
        disabledReason={
          disabledReason ?? (bed ? undefined : "Choose a session first")
        }
      >
        Use this room tone
      </CommandButton>
    </div>
  );
}
