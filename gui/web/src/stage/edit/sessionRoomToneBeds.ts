import { useMemo } from "react";
import { useRecordSessions } from "../../edit/useRecordSessions";
import { useDawStore } from "../../state/dawStore";

export type SessionBed = {
  key: string;
  sessionId: string;
  participantId: string;
  label: string;
  matchesTrack: boolean;
};

type Sessions = ReturnType<typeof useRecordSessions>;

export function sessionRoomToneBeds(
  sessions: Sessions,
  trackId: string,
): SessionBed[] {
  const beds = sessions.flatMap((session) =>
    session.participants.flatMap((person) =>
      person.room_tone
        ? [
            {
              key: `${session.session_id}/${person.participant_id}`,
              sessionId: session.session_id,
              participantId: person.participant_id,
              label: `${session.name ?? `Session ${session.planned_number}`}: ${person.display_name}`,
              matchesTrack: person.room_tone.track_id === trackId,
            },
          ]
        : [],
    ),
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
  const sessions = useRecordSessions(
    projectPath,
    enabled && trackId ? `h:${headId}` : "",
    enabled,
  );
  return useMemo(
    () => (trackId ? sessionRoomToneBeds(sessions, trackId) : []),
    [sessions, trackId],
  );
}
