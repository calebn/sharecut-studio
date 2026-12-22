import { pcmWavHeader } from "../../audio/wavHeader";
import type { KeeperClipRegion } from "../../record/keeper/clipRegions";
import { sha256Hex } from "../../record/keeper/fingerprint";
import {
  type ByteSink,
  keeperWavPath,
  roomToneWavPath,
  writeKeeperMeta,
} from "../../record/keeper/store";

export const SESSION = "sess-1";
export const PARTICIPANT = "p_0a1b2c3d";

export function wavOf(pcmLength: number, seed = 1): Uint8Array {
  const wav = new Uint8Array(44 + pcmLength);
  wav.set(pcmWavHeader(pcmLength), 0);
  for (let i = 0; i < pcmLength; i += 1) wav[44 + i] = (i * 31 + seed) % 251;
  return wav;
}

export type KeeperSpec = {
  sessionId?: string;
  participantId?: string;
  takeIndex?: number;
  segmentIndex?: number;
  pcmLength?: number;
  seed?: number;
  complete?: boolean;
  joinOffsetMs?: number;
  clippingRegions?: KeeperClipRegion[];
  clippingTruncated?: boolean;
};

/** A finalized keeper segment as capture leaves it: WAV plus completion meta. */
export async function seedKeeper(
  sink: ByteSink,
  spec: KeeperSpec = {},
): Promise<{ wavPath: string; wav: Uint8Array; fileSha256: string }> {
  const ids = {
    sessionId: spec.sessionId ?? SESSION,
    participantId: spec.participantId ?? PARTICIPANT,
    takeIndex: spec.takeIndex ?? 0,
    segmentIndex: spec.segmentIndex ?? 0,
  };
  const wav = wavOf(spec.pcmLength ?? 1000, spec.seed);
  const wavPath = keeperWavPath(ids);
  const fileSha256 = await sha256Hex(wav);
  await sink.write(wavPath, wav);
  await writeKeeperMeta(sink, wavPath, {
    ...ids,
    sampleRate: 48_000,
    joinOffsetMs: spec.joinOffsetMs ?? 0,
    samplesWritten: (wav.length - 44) / 2,
    complete: spec.complete ?? true,
    fileSha256,
    byteLength: wav.length,
    ...(spec.clippingRegions ? { clippingRegions: spec.clippingRegions } : {}),
    ...(spec.clippingTruncated === undefined
      ? {}
      : { clippingTruncated: spec.clippingTruncated }),
  });
  return { wavPath, wav, fileSha256 };
}

export async function seedRoomTone(
  sink: ByteSink,
  pcmLength = 2000,
): Promise<{ wavPath: string; wav: Uint8Array }> {
  const wavPath = roomToneWavPath(SESSION, PARTICIPANT);
  const wav = wavOf(pcmLength, 5);
  await sink.write(wavPath, wav);
  return { wavPath, wav };
}
