/** Which local files become envelopes: finished keeper segments, then room tone. */

import type { KeeperClipRegion } from "../keeper/clipRegions";
import {
  type ByteSink,
  copyBuffer,
  keeperMetaPath,
  keeperSessionTakeIndices,
  keeperWavPath,
  MAX_KEEPER_SEGMENTS,
  missingKeeperWavState,
  parseKeeperMeta,
  roomToneWavPath,
} from "../keeper/store";
import { inspectKeeperRecovery } from "../upload/recovery";
import type { LocalCopy } from "./policy";
import { type ManifestKind, ROOM_TONE_TAKE_INDEX } from "./wire";

export type Source = {
  kind: ManifestKind;
  takeIndex: number;
  segmentIndex: number;
  wavPath: string;
  joinOffsetMs: number | null;
  clippingRegions?: KeeperClipRegion[];
  clippingTruncated?: boolean;
  /** From keeper meta, when it has them. */
  fileSha256?: string;
  byteLength?: number;
  /** It could not be read just now; it is tried again later. */
  unreadable?: true;
};

/** One listed file and what the loop knows about its content. */
export type FileFact = {
  source: Source;
  /** Null until the file has been hashed. */
  segmentKey: string | null;
  size: number;
  /** Changes whenever the file does, as far as the sink can tell. */
  version: string;
  /** Its WAV is cleanly not there, as after the direct route reclaimed it. */
  gone?: true;
};

export async function readWav(
  sink: ByteSink,
  path: string,
): Promise<Blob | null> {
  if (sink.readBlob) return sink.readBlob(path);
  const bytes = await sink.read(path);
  return bytes ? new Blob([copyBuffer(bytes)]) : null;
}

async function keeperSource(
  sink: ByteSink,
  takeIndex: number,
  segmentIndex: number,
  wavPath: string,
): Promise<Source | null> {
  const status = await inspectKeeperRecovery(sink, wavPath, {
    inspectPending: false,
  });
  if (status.kind !== "complete") return null;
  const meta = parseKeeperMeta(await sink.read(keeperMetaPath(wavPath)));
  return {
    kind: "keeper",
    takeIndex,
    segmentIndex,
    wavPath,
    joinOffsetMs: status.joinOffsetMs,
    clippingRegions: status.clippingRegions,
    clippingTruncated: status.clippingTruncated,
    fileSha256: meta?.fileSha256,
    byteLength: meta?.byteLength,
  };
}

/** A file that cannot be read is listed as such and stops no other. */
export async function listSources(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
): Promise<Source[]> {
  const sources: Source[] = [];
  for (const takeIndex of await keeperSessionTakeIndices(sink, sessionId)) {
    const count = Math.min(
      await sink.nextSegmentIndex(sessionId, takeIndex, participantId),
      MAX_KEEPER_SEGMENTS,
    );
    for (let segmentIndex = 0; segmentIndex < count; segmentIndex += 1) {
      const wavPath = keeperWavPath({
        sessionId,
        takeIndex,
        participantId,
        segmentIndex,
      });
      try {
        const source = await keeperSource(
          sink,
          takeIndex,
          segmentIndex,
          wavPath,
        );
        if (source) sources.push(source);
      } catch {
        sources.push({
          kind: "keeper",
          takeIndex,
          segmentIndex,
          wavPath,
          joinOffsetMs: null,
          unreadable: true,
        });
      }
    }
  }
  const tone: Source = {
    kind: "room_tone",
    takeIndex: ROOM_TONE_TAKE_INDEX,
    segmentIndex: 0,
    wavPath: roomToneWavPath(sessionId, participantId),
    joinOffsetMs: null,
  };
  try {
    if (await readWav(sink, tone.wavPath)) sources.push(tone);
  } catch {
    sources.push({ ...tone, unreadable: true });
  }
  return sources;
}

/** Takes with any segment file, finished or not, and room tone if it is there. */
export async function takesOnDisk(
  sink: ByteSink,
  sessionId: string,
  participantId: string,
): Promise<number[]> {
  const takes: number[] = [];
  for (const takeIndex of await keeperSessionTakeIndices(sink, sessionId)) {
    if (await sink.nextSegmentIndex(sessionId, takeIndex, participantId)) {
      takes.push(takeIndex);
    }
  }
  if (await readWav(sink, roomToneWavPath(sessionId, participantId))) {
    takes.push(ROOM_TONE_TAKE_INDEX);
  }
  return takes;
}

/** A clean "not found" is `absent`; a locked or changed file is `unknown`. */
export async function probeLocalCopy(
  sink: ByteSink,
  wavPath: string,
  byteLength: number,
): Promise<LocalCopy> {
  try {
    const blob = await readWav(sink, wavPath);
    if (!blob) return "absent";
    return blob.size === byteLength ? "present" : "unknown";
  } catch {
    return "unknown";
  }
}

/**
 * `reclaimed`: gone after the host took it, so its marker is still there.
 * `replaced`: the path now holds other audio.
 */
export type FileProbe = LocalCopy | "reclaimed" | "replaced";

export function localCopyOf(probe: FileProbe): LocalCopy {
  return probe === "reclaimed" || probe === "replaced" ? "absent" : probe;
}

export async function probeFile(
  sink: ByteSink,
  wavPath: string,
  byteLength: number,
): Promise<FileProbe> {
  const copy = await probeLocalCopy(sink, wavPath, byteLength);
  if (copy !== "absent") return copy;
  try {
    const state = await missingKeeperWavState(sink, wavPath);
    return state === "reclaimed" ? "reclaimed" : "absent";
  } catch {
    return "unknown";
  }
}
