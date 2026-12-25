import { pcmWavHeader } from "../../audio/wavHeader";
import {
  KEEPER_CHANNELS,
  KEEPER_FRAME_BYTES,
  KEEPER_SAMPLE_RATE,
} from "../keeper/pcm";
import { RECORD_UPLOAD_WAV_HEADER } from "./chunker";

export const KEEPER_BYTES_PER_MS =
  (KEEPER_SAMPLE_RATE * KEEPER_FRAME_BYTES) / 1000;

type Pause = { at_ms: number; length_ms: number };

/** A stretch of a file, in ms from its start, and where it begins on the recording clock. */
export type KeeperPiece = {
  startMs: number;
  endMs: number;
  joinOffsetMs: number;
};

/**
 * The stretches of a file recorded before `limitMs` on the recording clock. A
 * page that heard every pause closed its file at each one, so its file is one
 * stretch. A page that missed a pause recorded through it: the pause is left out
 * and the rest is its own stretch. Must match the server's `on_record_spans`.
 */
export function recordedPieces(
  joinOffsetMs: number,
  durationMs: number,
  limitMs: number,
  pauses: readonly Pause[],
): KeeperPiece[] {
  const pieces: KeeperPiece[] = [];
  let startMs = 0;
  let clockMs = joinOffsetMs;
  for (const pause of pauses) {
    if (pause.at_ms <= joinOffsetMs) continue;
    const endMs = startMs + (pause.at_ms - clockMs);
    if (endMs >= durationMs) break;
    pieces.push({ startMs, endMs, joinOffsetMs: clockMs });
    startMs = endMs + pause.length_ms;
    clockMs = pause.at_ms;
  }
  const endMs = Math.min(durationMs, startMs + Math.floor(limitMs - clockMs));
  pieces.push({ startMs, endMs, joinOffsetMs: clockMs });
  return pieces.filter((piece) => piece.endMs > piece.startMs);
}

/** The bytes of a keeper WAV from `startMs` to `endMs`, under their own header. The input is never changed. */
export function sliceKeeperWav(
  wav: Uint8Array,
  startMs: number,
  endMs: number,
): Uint8Array {
  const pcm = wav.subarray(
    RECORD_UPLOAD_WAV_HEADER + Math.round(startMs * KEEPER_BYTES_PER_MS),
    RECORD_UPLOAD_WAV_HEADER + Math.round(endMs * KEEPER_BYTES_PER_MS),
  );
  if (RECORD_UPLOAD_WAV_HEADER + pcm.byteLength === wav.byteLength) return wav;
  const sliced = new Uint8Array(RECORD_UPLOAD_WAV_HEADER + pcm.byteLength);
  sliced.set(pcmWavHeader(pcm.byteLength, KEEPER_SAMPLE_RATE, KEEPER_CHANNELS));
  sliced.set(pcm, RECORD_UPLOAD_WAV_HEADER);
  return sliced;
}
