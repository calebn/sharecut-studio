import { useEffect, useRef } from "react";
import type { RecordSnapshot } from "./types";
import type { GuestVideoUploader } from "./upload/videoSegmentUpload";
import { videoReportDue } from "./videoLeft";
import type { VideoSendView } from "./videoSendStatus";

/**
 * Keeps the room's word on what is left of this guest's video true (#6041).
 * One take at a time: the snapshot that has it brings the next. A report that
 * got lost goes again with the next snapshot that still has it wrong.
 */
export function useVideoReport(
  snapshot: RecordSnapshot,
  participantId: string | undefined,
  send: VideoSendView | null,
  uploader: GuestVideoUploader,
): void {
  const { entries, checking, readDisk } = send ?? {};
  const report = uploader?.wakeKey == null ? null : uploader.report;
  /** The takes this page has told the room of: their video is, or was, its own. */
  const told = useRef(new Set<string>());
  useEffect(() => {
    if (!report || !participantId || !entries) return;
    const keyOf = (take: number) =>
      [snapshot.session_id, participantId, take].join(":");
    const due = videoReportDue(snapshot, participantId, {
      entries,
      checking: checking === true,
      isRead: (take) => readDisk === true || told.current.has(keyOf(take)),
    });
    if (!due) return;
    told.current.add(keyOf(due.take));
    report(due.take, due.leftBytes);
  }, [snapshot, participantId, entries, checking, readDisk, report]);
}
