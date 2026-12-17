import {
  liveRoomToneAsks,
  roomToneAskOf,
  useRecordHostStore,
} from "../../record";
import { BUSY_REASON } from "../../ui/disabledReason";
import { RoomToneAskRow } from "../edit/RoomToneAskRow";

export function LiveRoomToneAsks({ busy }: { busy: boolean }) {
  const sessions = useRecordHostStore((s) => s.recoverySessions);
  const rows = liveRoomToneAsks(sessions).flatMap(({ session, person }) => {
    const ask = roomToneAskOf(session.session_id, person);
    return ask
      ? [{ key: `${session.session_id}:${person.participant_id}`, ask }]
      : [];
  });
  if (rows.length === 0) return null;
  return (
    <ul className="stage-host-list stage-host-record-asks">
      {rows.map(({ key, ask }) => (
        <li key={key} className="stage-host-note stage-host-participant">
          <RoomToneAskRow
            ask={ask}
            disabledReason={busy ? BUSY_REASON : undefined}
          />
        </li>
      ))}
    </ul>
  );
}
