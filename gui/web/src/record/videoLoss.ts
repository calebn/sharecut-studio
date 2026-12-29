import type { RecordSessionSummary } from "./types";

/**
 * Seconds of an ended session's camera video that may never reach the timeline
 * by itself, by why.
 */
export type VideoLoss = Record<string, number>;

/** What the host has dismissed, by session id. */
export type VideoLossSeen = Record<string, VideoLoss>;

/** Seconds of growth that bring a dismissed card back. */
const GREW_SEC = 1;

export function videoLoss(session: RecordSessionSummary): VideoLoss {
  const loss: VideoLoss = {};
  if (session.state !== "ended") return loss;
  const add = (why: string, sec: number) => {
    loss[why] = (loss[why] ?? 0) + sec;
  };
  for (const { video } of [
    ...session.participants,
    ...(session.removed_people ?? []),
  ]) {
    if (!video) continue;
    for (const { kind, sec } of video.unused) add(`unused:${kind}`, sec);
    for (const { reason, sec } of video.refused) add(`refused:${reason}`, sec);
    for (const { reason, sec } of video.held) {
      if (reason === "waiting_audio" || reason === "probe_unreadable") {
        add(reason, sec);
      }
    }
    if (video.failed_sec > 0) add("failed", video.failed_sec);
    if (video.unfinished_sec > 0) add("unfinished", video.unfinished_sec);
  }
  return loss;
}

/** Video is missing that the host has not dismissed. */
export function sessionLostVideo(
  session: RecordSessionSummary,
  seen: VideoLossSeen = {},
): boolean {
  const before = seen[session.session_id] ?? {};
  return Object.entries(videoLoss(session)).some(([why, sec]) => {
    const was = before[why];
    return was === undefined || sec > was + GREW_SEC;
  });
}
