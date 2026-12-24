/** What a recovery page knows of the recording files on this device. */

import { useCallback, useRef } from "react";
import { ROOM_TONE_TAKE_INDEX } from "../inbox/wire";
import {
  type ByteSink,
  createOpfsSink,
  roomToneWavPath,
} from "../keeper/store";
import { RECORD_UPLOAD_WAV_HEADER } from "./chunker";
import type { ScannedKeeperSegment } from "./recovery";

/** A recording file this device holds, named as the guest inbox names it. */
export type LocalSegment = { takeIndex: number; segmentIndex: number };

export const ROOM_TONE_SEGMENT: LocalSegment = {
  takeIndex: ROOM_TONE_TAKE_INDEX,
  segmentIndex: 0,
};

/** A file that cannot be read may still be there. */
export async function hasRoomTone(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
): Promise<boolean> {
  const path = roomToneWavPath(sessionId, participantId);
  try {
    const found = sink.readBlob
      ? await sink.readBlob(path)
      : await sink.read(path);
    return found !== null;
  } catch {
    return true;
  }
}

/** What a scan says is on this device. */
export function computeLocalFlags(segments: readonly ScannedKeeperSegment[]) {
  const complete = segments.filter(
    (seg) =>
      seg.state === "complete" && seg.byteLength > RECORD_UPLOAD_WAV_HEADER,
  );
  const recoverable = segments.filter(
    (seg) => seg.state === "recoverable" && seg.plan !== undefined,
  );
  const unrecoverable = segments.filter((seg) => seg.state === "unrecoverable");
  const reclaimed = segments.filter((seg) => seg.state === "reclaimed");
  const pruned = segments.filter((seg) => seg.state === "pruned");
  const hasLocalCopy =
    complete.length > 0 ||
    recoverable.length > 0 ||
    unrecoverable.some((seg) => seg.byteLength > RECORD_UPLOAD_WAV_HEADER);
  const named = ({ takeIndex, segmentIndex }: ScannedKeeperSegment) => ({
    takeIndex,
    segmentIndex,
  });
  const localSegments: LocalSegment[] = [
    ...complete,
    ...recoverable,
    ...unrecoverable,
  ].map(named);
  const localSegmentCount = localSegments.length;
  /* Audio no route can send: still here once all the rest is saved. */
  const stranded: LocalSegment[] = unrecoverable
    .filter((seg) => seg.byteLength > RECORD_UPLOAD_WAV_HEADER)
    .map(named);
  return {
    localSegments,
    stranded,
    complete,
    recoverable,
    unrecoverable,
    reclaimed,
    pruned,
    hasLocalCopy,
    localSegmentCount,
  };
}

/** The one sink of a page, opened on first use. */
export function useKeeperSink(
  sinkFactory: (() => Promise<ByteSink>) | undefined,
): () => Promise<ByteSink> {
  const sinkRef = useRef<Promise<ByteSink> | null>(null);
  return useCallback((): Promise<ByteSink> => {
    if (sinkRef.current) return sinkRef.current;
    const opening = (async () =>
      sinkFactory
        ? sinkFactory()
        : createOpfsSink({ verifyWritable: false }))();
    sinkRef.current = opening;
    // A failed open is tried again, or Retry could never read storage.
    opening.catch(() => {
      if (sinkRef.current === opening) sinkRef.current = null;
    });
    return opening;
  }, [sinkFactory]);
}
