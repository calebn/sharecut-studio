/** Which local files become envelopes: finished keeper segments, then room tone. */

import type { KeeperClipRegion } from "../keeper/clipRegions";
import {
  type ByteSink,
  copyBuffer,
  keeperMetaPath,
  keeperSessionTakeIndices,
  keeperWavPath,
  MAX_KEEPER_SEGMENTS,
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
};

export async function readWav(
  sink: ByteSink,
  path: string,
): Promise<Blob | null> {
  if (sink.readBlob) return sink.readBlob(path);
  const bytes = await sink.read(path);
  return bytes ? new Blob([copyBuffer(bytes)]) : null;
}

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
      const status = await inspectKeeperRecovery(sink, wavPath, {
        inspectPending: false,
      });
      if (status.kind !== "complete") continue;
      const meta = parseKeeperMeta(await sink.read(keeperMetaPath(wavPath)));
      sources.push({
        kind: "keeper",
        takeIndex,
        segmentIndex,
        wavPath,
        joinOffsetMs: status.joinOffsetMs,
        clippingRegions: status.clippingRegions,
        clippingTruncated: status.clippingTruncated,
        fileSha256: meta?.fileSha256,
        byteLength: meta?.byteLength,
      });
    }
  }
  const tone = roomToneWavPath(sessionId, participantId);
  if (await readWav(sink, tone)) {
    sources.push({
      kind: "room_tone",
      takeIndex: ROOM_TONE_TAKE_INDEX,
      segmentIndex: 0,
      wavPath: tone,
      joinOffsetMs: null,
    });
  }
  return sources;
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
