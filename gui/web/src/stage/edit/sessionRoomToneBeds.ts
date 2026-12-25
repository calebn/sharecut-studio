import { useMemo } from "react";
import { useRecordSessions } from "../../edit/useRecordSessions";
import {
  type RoomToneState,
  recoveryName,
  roomToneAskCopy,
  roomToneStateOf,
} from "../../record";
import { useDawStore } from "../../state/dawStore";

export type SessionBed = {
  key: string;
  sessionId: string;
  participantId: string;
  label: string;
  matchesTrack: boolean;
  state: RoomToneState | null;
  askText: string | null;
};

const STATE_LABEL: Partial<Record<RoomToneState, string>> = {
  saved: "current",
  held: "not saved yet",
  sending: "not saved yet",
  failed: "not saved yet",
  ask: "new, waiting for you",
  kept: "kept",
};

type Sessions = ReturnType<typeof useRecordSessions>;

function bedLabel(label: string, state: RoomToneState | null): string {
  const note = state ? STATE_LABEL[state] : undefined;
  return note ? `${label} (${note})` : label;
}

export function sessionRoomToneBeds(
  sessions: Sessions,
  trackId: string,
): SessionBed[] {
  const beds = sessions.flatMap((session) =>
    session.participants.flatMap((person) => {
      if (!person.room_tone) return [];
      const state = roomToneStateOf(person.room_tone);
      const sessionName = session.name ?? `Session ${session.planned_number}`;
      return [
        {
          key: `${session.session_id}/${person.participant_id}`,
          sessionId: session.session_id,
          participantId: person.participant_id,
          label: bedLabel(`${sessionName}: ${recoveryName(person)}`, state),
          matchesTrack: person.room_tone.track_id === trackId,
          state,
          askText:
            state === "ask"
              ? roomToneAskCopy(recoveryName(person), sessionName)
              : null,
        },
      ];
    }),
  );
  return [
    ...beds.filter((b) => b.matchesTrack),
    ...beds.filter((b) => !b.matchesTrack),
  ];
}

export function useSessionRoomToneBeds(
  trackId: string | null,
  enabled: boolean,
): SessionBed[] {
  const projectPath = useDawStore((s) => s.projectPath);
  const headId = useDawStore((s) => s.project?.history?.head_id ?? "");
  const rev = useDawStore((s) => s.recordSessionsRev);
  const sessions = useRecordSessions(
    projectPath,
    enabled && trackId ? `h:${headId}:${rev}` : "",
    enabled,
  );
  return useMemo(
    () => (trackId ? sessionRoomToneBeds(sessions, trackId) : []),
    [sessions, trackId],
  );
}
