import { pcmWavHeader } from "../../audio/wavHeader";
import {
  KEEPER_CHANNELS,
  KEEPER_FRAME_BYTES,
  KEEPER_SAMPLE_RATE,
} from "../keeper/pcm";
import { RECORD_UPLOAD_WAV_HEADER } from "./chunker";

export const KEEPER_BYTES_PER_MS =
  (KEEPER_SAMPLE_RATE * KEEPER_FRAME_BYTES) / 1000;

/**
 * The part of a keeper WAV that falls before `limitMs` on the recording clock,
 * for a file that starts at `joinOffsetMs`. The same array when all of it does,
 * a shorter copy with its own header when it crosses, and null when it starts at
 * or past the limit. The input is never changed.
 */
export function trimKeeperWav(
  wav: Uint8Array,
  joinOffsetMs: number,
  limitMs: number,
): Uint8Array | null {
  const keptBytes = Math.floor(limitMs - joinOffsetMs) * KEEPER_BYTES_PER_MS;
  if (keptBytes <= 0) return null;
  if (wav.byteLength - RECORD_UPLOAD_WAV_HEADER <= keptBytes) return wav;
  const trimmed = new Uint8Array(RECORD_UPLOAD_WAV_HEADER + keptBytes);
  trimmed.set(pcmWavHeader(keptBytes, KEEPER_SAMPLE_RATE, KEEPER_CHANNELS));
  trimmed.set(
    wav.subarray(
      RECORD_UPLOAD_WAV_HEADER,
      RECORD_UPLOAD_WAV_HEADER + keptBytes,
    ),
    RECORD_UPLOAD_WAV_HEADER,
  );
  return trimmed;
}
