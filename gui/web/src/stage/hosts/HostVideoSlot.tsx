import { useEffect } from "react";
import {
  type RecordSnapshot,
  useRecordHostStore,
  useRoomLiveVideoCapable,
} from "../../record";
import type { RoomPerson } from "../../system/roomViewModel";

/**
 * Where the host's camera panel shows. The panel itself lives above the stages
 * (`panels/HostRoomVideo.tsx`), so the camera outlasts this one (#6042).
 */
export function HostVideoSlot({
  snapshot,
  people,
}: {
  snapshot: RecordSnapshot;
  people: readonly RoomPerson[];
}) {
  const capable = useRoomLiveVideoCapable({ snapshot });
  const setSlot = useRecordHostStore((s) => s.setLiveVideoSlot);
  const speaking = people
    .flatMap(({ id, speaking: speaks }) => (speaks && id ? [id] : []))
    .join("\n");
  useEffect(() => {
    const { setSpeakingIds } = useRecordHostStore.getState();
    setSpeakingIds(speaking === "" ? [] : speaking.split("\n"));
    return () => setSpeakingIds([]);
  }, [speaking]);
  return capable ? <div ref={setSlot} /> : null;
}
