/**
 * Carries the media server's frames from the record socket to the room's
 * live media (#6557), as `signalBus.ts` carries the mesh's `Signal` frames.
 *
 * Nothing is held for later: a reply only comes after a request, which the
 * listener makes, and a `LiveTracks` change that arrives before anyone
 * listens is covered by the `list` the media connection asks for first.
 */

import {
  isLiveReply,
  isLiveTracks,
  type LiveRefusal,
  type LiveReply,
  type LiveTracksEvent,
} from "./liveChannel";

export type RecordLiveFrame = LiveReply | LiveTracksEvent | LiveRefusal;

const listeners = new Set<(msg: RecordLiveFrame) => void>();

/** True for a media server reply or a `LiveTracks` event. */
export function isRecordLiveFrame(msg: unknown): msg is RecordLiveFrame {
  return isLiveReply(msg) || isLiveTracks(msg);
}

export function emitRecordLive(msg: RecordLiveFrame): void {
  for (const listener of [...listeners]) listener(msg);
}

export function subscribeRecordLive(
  listener: (msg: RecordLiveFrame) => void,
): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
