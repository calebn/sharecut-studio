import { keeperFileFingerprint } from "./fingerprint";
import { type ByteSink, keeperMetaMatchesPath, keeperMetaPath } from "./store";

export type Exclusion = {
  sessionId: string;
  participantId: string;
  takeIndex: number;
  segmentIndex: number;
  joinOffsetMs: number;
  start_wall_ms: number;
  end_wall_ms: number;
  excluded: true;
  removedSha256?: string;
};

// Distinct from pending, pruned and complete metadata. A legacy reader cannot
// promote this to a partial recording, even after an interrupted cleanup.
export function readExclusion(
  bytes: Uint8Array | null,
  path: string,
): Exclusion | null {
  if (!bytes) return null;
  try {
    const value = JSON.parse(new TextDecoder().decode(bytes));
    if (
      value?.excluded !== true ||
      "complete" in value ||
      "waiting" in value ||
      !keeperMetaMatchesPath(value, path) ||
      !Number.isSafeInteger(value.start_wall_ms) ||
      !Number.isSafeInteger(value.end_wall_ms) ||
      value.start_wall_ms < 0 ||
      value.end_wall_ms <= value.start_wall_ms
    )
      return null;
    return value;
  } catch {
    return null;
  }
}
export async function exclusionAt(sink: ByteSink, path: string) {
  const marker = readExclusion(await sink.read(keeperMetaPath(path)), path);
  if (marker?.removedSha256) {
    // A crash can interrupt cleanup after the durable marker. Never remove
    // another writer's replacement, even under the same index.
    const fingerprint = await keeperFileFingerprint(sink, path);
    if (fingerprint) {
      if (
        fingerprint.fileSha256 !== marker.removedSha256 ||
        readExclusion(await sink.read(keeperMetaPath(path)), path)
          ?.removedSha256 !== marker.removedSha256
      )
        throw new Error("An excluded recording changed on this device.");
      await sink.remove(path);
    }
  }
  return marker;
}

export async function reserveExclusion(
  sink: ByteSink,
  path: string,
  marker: Exclusion,
) {
  if (!keeperMetaMatchesPath(marker, path))
    throw new Error("Invalid segment identity");
  const removedSha256 = (await keeperFileFingerprint(sink, path))?.fileSha256;
  const sidecar = await sink.read(keeperMetaPath(path));
  const existing = readExclusion(sidecar, path);
  if (existing) {
    if (
      existing.start_wall_ms !== marker.start_wall_ms ||
      existing.end_wall_ms !== marker.end_wall_ms
    )
      throw new Error("Conflicting exclusion.");
    await exclusionAt(sink, path);
    return;
  }
  // Neither a stale retry nor a later recovery pass owns a confirmed file.
  // Only the pending journal can authorize removal of the provisional WAV.
  if (sidecar || removedSha256) {
    const raw = sidecar && JSON.parse(new TextDecoder().decode(sidecar));
    if (
      raw?.waiting !== true ||
      "complete" in raw ||
      "excluded" in raw ||
      "parts" in raw ||
      !keeperMetaMatchesPath(raw, path) ||
      !removedSha256
    )
      throw new Error("Cannot exclude a confirmed or unknown recording.");
  }
  await sink.write(
    keeperMetaPath(path),
    new TextEncoder().encode(JSON.stringify({ ...marker, removedSha256 })),
  );
  if (removedSha256) await exclusionAt(sink, path);
}
