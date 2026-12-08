import type { ClipRow } from "../types/project";
import type { VolumePoint } from "./gainCurve";
import {
  buildSchedule,
  chunkFileStartSec,
  chunkRefKey,
  episodeEndSec,
  type ImmutableChunkRef,
  type ProxyArtifactManifest,
  type ProxyManifest,
  type ScheduledSlice,
} from "./proxyMath";
import {
  compileEnvelope,
  resolveTrackGains,
  type TransportTrackGainInput,
} from "./transport/transportPlan";
import type {
  Segment,
  TransportLayout,
  TransportTrack,
} from "./transport/transportProtocol";

export interface ProxyLayoutInput {
  readonly manifest: ProxyManifest;
  readonly clipsByTrack: Readonly<Record<string, readonly ClipRow[]>>;
  readonly tracks: readonly TransportTrackGainInput[];
  readonly volumeByTrack?: Readonly<Record<string, readonly VolumePoint[]>>;
  readonly durationSec: number;
  readonly playUntilSec: number | null;
}

export interface SegmentSource {
  readonly segmentId: number;
  readonly trackId: string;
  readonly chunk: ImmutableChunkRef;
  readonly chunkKey: string;
  readonly startFrame: number;
  readonly endFrame: number;
  readonly pcmStartFrame: number;
}

export type SegmentTable = ReadonlyMap<number, SegmentSource>;

export interface ProxyBounds {
  readonly startSec: 0;
  readonly endSec: number;
}

export interface ProxyLayout {
  readonly layout: TransportLayout;
  readonly table: SegmentTable;
  readonly bounds: ProxyBounds;
  readonly episodeEndSec: number;
  readonly missing: Error | null;
}

export class SegmentIdInterner {
  private ids = new Map<string, number>();
  private counter = 0;

  idFor(key: string): number {
    const known = this.ids.get(key);
    if (known !== undefined) return known;
    this.counter += 1;
    this.ids.set(key, this.counter);
    return this.counter;
  }

  retainOnly(keys: ReadonlySet<string>): void {
    for (const key of this.ids.keys()) if (!keys.has(key)) this.ids.delete(key);
  }

  get size(): number {
    return this.ids.size;
  }
}

export function proxyTrackGains(
  tracks: readonly TransportTrackGainInput[],
  listenMute: Readonly<Record<string, boolean>>,
  solo: Readonly<Record<string, boolean>>,
): Record<string, number> {
  const levels = resolveTrackGains(tracks, { ...listenMute }, { ...solo });
  const out: Record<string, number> = {};
  tracks.forEach((track, i) => {
    const level = levels[i] ?? 0;
    out[track.id] = Number.isFinite(level) ? level : 0;
  });
  return out;
}

export function proxyBounds(
  durationSec: number,
  playUntilSec: number | null,
  clipsByTrack: ProxyLayoutInput["clipsByTrack"],
): { startSec: 0; endSec: number; episodeEndSec: number } {
  const episode = Math.max(
    0,
    episodeEndSec(Number.isFinite(durationSec) ? durationSec : 0, clipsByTrack),
  );
  const endSec =
    playUntilSec !== null && Number.isFinite(playUntilSec)
      ? Math.max(0, Math.min(episode, playUntilSec))
      : episode;
  return { startSec: 0, endSec, episodeEndSec: episode };
}

function slicesOf(input: ProxyLayoutInput): {
  slices: ScheduledSlice[];
  missing: Error | null;
} {
  const slices: ScheduledSlice[] = [];
  let missing: Error | null = null;
  for (const clips of Object.values(input.clipsByTrack)) {
    const build = (onMissing: "throw" | "skip") =>
      buildSchedule(
        clips,
        Number.NEGATIVE_INFINITY,
        Number.POSITIVE_INFINITY,
        input.manifest,
        input.volumeByTrack,
        onMissing,
      );
    try {
      slices.push(...build("throw"));
    } catch (error) {
      missing ??= error instanceof Error ? error : new Error(String(error));
      slices.push(...build("skip"));
    }
  }
  return { slices, missing };
}

function descriptorOf(
  manifest: ProxyManifest,
  chunk: ImmutableChunkRef,
): ProxyArtifactManifest | undefined {
  return chunk.kind === "artifact"
    ? manifest.artifacts[chunk.artifactId]
    : manifest.tracks[chunk.artifactId];
}

interface Placed {
  readonly slice: ScheduledSlice;
  readonly chunkKey: string;
  readonly startFrame: number;
  readonly endFrame: number;
  readonly pcmStartFrame: number;
}

function place(
  slice: ScheduledSlice,
  manifest: ProxyManifest,
  sampleRate: number,
): Placed | null {
  const descriptor = descriptorOf(manifest, slice.chunk);
  if (!descriptor) return null;
  const { envelope } = slice;
  const shiftSec = envelope.timelineStartSec - envelope.sourceStartSec;
  const shift = Math.round(shiftSec * sampleRate);
  const pcmStartFrame =
    Math.round(
      chunkFileStartSec(
        slice.chunk.index,
        descriptor.chunk_sec,
        descriptor.overlap_ms,
      ) * sampleRate,
    ) + shift;
  const seam = (sourceSec: number) =>
    Math.round(sourceSec * sampleRate) + shift;
  const startFrame = Math.max(
    pcmStartFrame,
    slice.firstOfClip
      ? Math.round(envelope.timelineStartSec * sampleRate)
      : seam(slice.sourceStartSec),
  );
  const endFrame = slice.lastOfClip
    ? Math.round(envelope.timelineEndSec * sampleRate)
    : seam(slice.sourceEndSec);
  return {
    slice,
    chunkKey: chunkRefKey(slice.chunk),
    startFrame,
    endFrame,
    pcmStartFrame,
  };
}

export function pinEnvelope(
  env: Float64Array,
  startFrame: number,
  endFrame: number,
): void {
  env[0] = startFrame;
  env[env.length - 2] = endFrame;
  for (let i = 2; i < env.length - 2; i += 2) {
    const frame = Math.min(endFrame, Math.max(startFrame, env[i] as number));
    env[i] = Math.max(frame, env[i - 2] as number);
  }
}

export function buildProxyLayout(
  input: ProxyLayoutInput,
  sampleRate: number,
  ids: SegmentIdInterner,
): ProxyLayout {
  const { slices, missing } = slicesOf(input);
  const bounds = proxyBounds(
    input.durationSec,
    input.playUntilSec,
    input.clipsByTrack,
  );
  const episodeEndFrame = Math.round(bounds.episodeEndSec * sampleRate);
  const segments = new Map<string, Segment[]>(
    input.tracks.map((track) => [track.id, []]),
  );
  const table = new Map<number, SegmentSource>();
  const seen = new Map<string, number>();
  const live = new Set<string>();
  for (const slice of slices) {
    const into = segments.get(slice.outputTrackId);
    if (!into) continue;
    const placed = place(slice, input.manifest, sampleRate);
    if (!placed || placed.endFrame <= placed.startFrame) continue;
    const tuple = [
      slice.outputTrackId,
      placed.chunkKey,
      placed.pcmStartFrame,
      placed.startFrame,
      placed.endFrame,
    ];
    const base = JSON.stringify(tuple);
    const ordinal = seen.get(base) ?? 0;
    seen.set(base, ordinal + 1);
    const key = JSON.stringify([...tuple, ordinal]);
    live.add(key);
    if (placed.startFrame >= episodeEndFrame) continue;
    const id = ids.idFor(key);
    const env = compileEnvelope(
      slice.envelope,
      placed.startFrame / sampleRate,
      placed.endFrame / sampleRate,
      sampleRate,
    );
    pinEnvelope(env, placed.startFrame, placed.endFrame);
    into.push({
      id,
      startFrame: placed.startFrame,
      endFrame: placed.endFrame,
      channels: 1,
      env,
    });
    table.set(id, {
      segmentId: id,
      trackId: slice.outputTrackId,
      chunk: slice.chunk,
      chunkKey: placed.chunkKey,
      startFrame: placed.startFrame,
      endFrame: placed.endFrame,
      pcmStartFrame: placed.pcmStartFrame,
    });
  }
  ids.retainOnly(live);
  const tracks: TransportTrack[] = input.tracks.map((track) => ({
    id: track.id,
    segments: segments.get(track.id) ?? [],
  }));
  return {
    layout: { tracks },
    table,
    bounds: { startSec: 0, endSec: bounds.endSec },
    episodeEndSec: bounds.episodeEndSec,
    missing,
  };
}
