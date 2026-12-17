import { useRef } from "react";
import {
  liveRoomToneAsks,
  type RoomToneAskView,
  roomToneAskOf,
  useRecordHostStore,
} from "../../record";
import { BUSY_REASON } from "../../ui/disabledReason";
import { RoomToneAskRow } from "../edit/RoomToneAskRow";

const RETAKING_REASON = "Wait for the new take to finish saving.";

type Row = { key: string; ask: RoomToneAskView; retaking: boolean };

/**
 * The ask a guest's held room tone raises while the room is still open. A row
 * stays on screen, its buttons off, while that guest re-records room tone, so
 * a retake does not make it vanish and return.
 */
export function LiveRoomToneAsks({ busy }: { busy: boolean }) {
  const sessions = useRecordHostStore((s) => s.recoverySessions);
  const seen = useRef(new Map<string, RoomToneAskView>());
  const rows: Row[] = [];
  const kept = new Set<string>();
  for (const { session, person } of liveRoomToneAsks(sessions)) {
    const ask = roomToneAskOf(session.session_id, person);
    if (!ask) continue;
    const key = `${session.session_id}:${person.participant_id}`;
    seen.current.set(key, ask);
    kept.add(key);
    rows.push({ key, ask, retaking: false });
  }
  for (const session of sessions) {
    if (session.state !== "open") continue;
    for (const person of session.participants) {
      const key = `${session.session_id}:${person.participant_id}`;
      const before = seen.current.get(key);
      if (before && !kept.has(key) && person.room_tone?.state === "sending") {
        kept.add(key);
        rows.push({ key, ask: before, retaking: true });
      }
    }
  }
  for (const key of [...seen.current.keys()]) {
    if (!kept.has(key)) seen.current.delete(key);
  }
  if (rows.length === 0) return null;
  return (
    <ul className="stage-host-list">
      {rows.map(({ key, ask, retaking }) => (
        <li key={key} className="stage-host-note stage-host-participant">
          <RoomToneAskRow
            ask={ask}
            disabledReason={
              retaking ? RETAKING_REASON : busy ? BUSY_REASON : undefined
            }
          />
        </li>
      ))}
    </ul>
  );
}
