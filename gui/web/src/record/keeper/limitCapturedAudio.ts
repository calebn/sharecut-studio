import type { SegmentWriter } from "./keeperFiles";
import { KEEPER_SAMPLE_RATE } from "./pcm";
import { upperOffset } from "./receipt";
import type { RoomStart } from "./roomStart";

// The last packet is dated independently of WAV duration. A fast sound
// card and a delayed control message do not imply the same recording end.
export function limitCapturedAudio(
  segment: SegmentWriter,
  start: RoomStart,
  incomplete: () => void,
) {
  const { accepted } = segment;
  const soundMs = (accepted * 1000) / KEEPER_SAMPLE_RATE;
  const { sessionId, endAt } = segment;
  const bound = endAt === undefined ? undefined : upperOffset(sessionId, endAt);
  const lastMs =
    endAt !== undefined && bound !== undefined ? endAt + bound : undefined;
  if (lastMs !== undefined)
    segment.upperWall = Math.max(start.wallMs, lastMs - soundMs);
  segment.waiting =
    segment.upperWall === null ||
    !start.permitted(segment.participantId, soundMs, segment.upperWall) ||
    start.needsHistory(soundMs, segment.upperWall);
  if (segment.upperWall === null) incomplete();
  const known = start.capturedPrefix(soundMs);
  const safe = start.capturedPrefix(soundMs, lastMs);
  const kept = segment.waiting
    ? accepted
    : Math.min(
        accepted,
        Math.ceil((safe * KEEPER_SAMPLE_RATE) / 1000 - 0.0001),
      );
  if (kept === 0 && known > 0) {
    segment.waiting = true;
    incomplete();
    return;
  }
  if (kept < accepted) {
    if (kept < Math.round((known * KEEPER_SAMPLE_RATE) / 1000)) incomplete();
    segment.keep = kept;
    if (kept === 0) segment.excludedAt = Math.floor(start.wallMs);
  }
}
