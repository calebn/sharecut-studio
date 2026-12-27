import type { RecordSnapshot } from "../../record";

/** What `LiveRoomVideo` needs of the open room; nothing without one. */
export function liveRoomVideoOf(snapshot: RecordSnapshot | null) {
  return snapshot
    ? {
        sessionId: snapshot.session_id,
        videoEnabled: snapshot.video_enabled === true,
      }
    : undefined;
}
