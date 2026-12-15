import {
  clipIdsBeforeCut,
  gapEdgeFadeSec,
  isCutJoin,
  shellGapEdges,
} from "../edit/joinRender";
import { DocumentCommand } from "../types/documentCommands.generated";
import { SPLIT_MICRO_FADE_MS } from "../types/limits.generated";
import type { ClipRow, FadeCurve, ProjectView } from "../types/project";
import { clipGainDb, dbToLinear } from "../utils/audio";
import { clipTimeScale } from "../utils/clipTiming";
import { clipEdgeCurve } from "../utils/fadeCurves";
import { originTrackId } from "../utils/timebase";
import {
  type AutomaticMuteSpan,
  automaticSpansOf,
  type MuteSpan,
  muteSpansOf,
  type VolumePoint,
} from "./gainCurve";
import { placeLikeRender } from "./renderClock";
import { expandTimedRows } from "./timedShells";

export interface ProxyArtifactManifest {
  readonly hash: string;
  readonly chunk_sec: number;
  readonly overlap_ms: number;
  readonly chunk_count: number;
  readonly duration_sec: number;
  readonly urls: readonly string[];
}

export interface ProxyClipBasis {
  readonly track_id: string;
  readonly origin_track_id: string;
  readonly source_id: string | null;
  readonly source_start: number;
  readonly source_end: number;
  readonly timeline_start: number;
  readonly timeline_end: number;
}

/**
 * A manifest is matched on `render_hashes` and `clips` only. `render_hashes` is,
 * per track whose artifacts the manifest builds, a digest of what they are built
 * from; the project carries it as `render_status.proxy_hashes`. `history_head_id`
 * moves on every save, audible or not, so it must not be compared.
 */
export interface ProxyProjectBasis {
  readonly history_head_id: string;
  readonly render_hashes: Readonly<Record<string, string>>;
  readonly clips: Readonly<Record<string, ProxyClipBasis>>;
}

/** Edited: the FX stems. Original: the raw recordings, same clips (host only). */
export type ProxyManifestMode = "edited" | "original";

export interface ProxyManifest {
  /** Which variant the chunks hold; a manifest without one (the guest's) is Edited. */
  readonly mode?: ProxyManifestMode;
  readonly revision: string;
  readonly project_basis: ProxyProjectBasis;
  readonly tracks: Readonly<Record<string, ProxyArtifactManifest>>;
  readonly artifacts: Readonly<Record<string, ProxyArtifactManifest>>;
  readonly occurrences: Readonly<Record<string, ProxyOccurrence>>;
}

export interface ProxyOccurrence {
  readonly artifactId: string;
  readonly outputTrackId: string;
  readonly bakesMutes: boolean;
}

export type ImmutableChunkRef = Readonly<{
  kind: "track" | "artifact";
  artifactId: string;
  hash: string;
  index: number;
  url: string;
}>;

export interface ClipEnvelope {
  readonly volume: readonly VolumePoint[];
  readonly timelineStartSec: number;
  readonly timelineEndSec: number;
  readonly sourceStartSec: number;
  /** The clip's mute-in-place spans (source seconds); room-tone fills and timing holes are not played. */
  readonly mute: readonly MuteSpan[];
  /** Off-speaker mutes (source seconds); an occurrence proxy has them baked in. */
  readonly automaticMute: readonly AutomaticMuteSpan[];
  readonly fadeInSec: number;
  readonly fadeOutSec: number;
  readonly fadeInCurve: FadeCurve;
  readonly fadeOutCurve: FadeCurve;
  readonly gainLinear: number;
  /** Timeline seconds per source second (#5589); absent at rate 1. */
  readonly timeScale?: number;
}

export interface ScheduledSlice {
  readonly chunk: ImmutableChunkRef;
  readonly outputTrackId: string;
  readonly bufferOffsetSec: number;
  readonly durationSec: number;
  readonly whenTimelineSec: number;
  readonly sourceStartSec: number;
  readonly sourceEndSec: number;
  readonly firstOfClip: boolean;
  readonly lastOfClip: boolean;
  readonly envelope: ClipEnvelope;
}

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw new Error("Invalid proxy manifest");
  return value as Record<string, unknown>;
}

function text(value: unknown): string {
  if (typeof value !== "string" || value.length === 0)
    throw new Error("Invalid proxy manifest string");
  return value;
}

const INVALID_MUTE_FLAG = "Invalid proxy manifest flag";

/** The old occurrence shape cannot be used to build a playback schedule. */
export class LegacyProxyOccurrencesError extends Error {
  constructor() {
    super(INVALID_MUTE_FLAG);
  }
}

function flag(value: unknown): boolean {
  if (typeof value !== "boolean") throw new Error(INVALID_MUTE_FLAG);
  return value;
}

function number(value: unknown): number {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0)
    throw new Error("Invalid proxy manifest geometry");
  return value;
}

function mapValues<T>(
  value: unknown,
  parse: (value: unknown, key: string) => T,
): Record<string, T> {
  return Object.fromEntries(
    Object.entries(record(value)).map(([key, item]) => [
      text(key),
      parse(item, key),
    ]),
  );
}

function parseArtifact(value: unknown): ProxyArtifactManifest {
  const raw = record(value);
  const hash = text(raw.hash);
  if (!/^(?:[a-f0-9]{16}|[a-f0-9]{64})$/.test(hash))
    throw new Error("Invalid proxy artifact hash");
  const chunk_sec = number(raw.chunk_sec);
  const overlap_ms = number(raw.overlap_ms);
  const chunk_count = number(raw.chunk_count);
  const duration_sec = number(raw.duration_sec);
  if (
    chunk_sec <= 0 ||
    !Number.isSafeInteger(chunk_count) ||
    !Array.isArray(raw.urls) ||
    raw.urls.length !== chunk_count
  )
    throw new Error("Invalid proxy chunk descriptor");
  return {
    hash,
    chunk_sec,
    overlap_ms,
    chunk_count,
    duration_sec,
    urls: raw.urls.map(text),
  };
}

function manifestMode(value: unknown): ProxyManifestMode {
  if (value === undefined) return "edited";
  if (value === "edited" || value === "original") return value;
  throw new Error("Invalid proxy manifest mode");
}

/** Parse network and persisted data before it can authorize playback. */
export function parseProxyManifest(value: unknown): ProxyManifest {
  const raw = record(value);
  const mode = manifestMode(raw.mode);
  const basis = record(raw.project_basis);
  const project_basis: ProxyProjectBasis = {
    history_head_id: text(basis.history_head_id),
    render_hashes: mapValues(basis.render_hashes, text),
    clips: mapValues(basis.clips, (value) => {
      const clip = record(value);
      const source_start = number(clip.source_start);
      const source_end = number(clip.source_end);
      const timeline_start = number(clip.timeline_start);
      const timeline_end = number(clip.timeline_end);
      if (source_end < source_start || timeline_end < timeline_start)
        throw new Error("Invalid proxy clip bounds");
      return {
        track_id: text(clip.track_id),
        origin_track_id: text(clip.origin_track_id),
        source_id: clip.source_id === null ? null : text(clip.source_id),
        source_start,
        source_end,
        timeline_start,
        timeline_end,
      };
    }),
  };
  const tracks = mapValues(raw.tracks, parseArtifact);
  const artifacts = mapValues(raw.artifacts, (value, id) => {
    const artifact = parseArtifact(value);
    if (id !== artifact.hash || id.length !== 64)
      throw new Error("Invalid occurrence artifact identity");
    return artifact;
  });
  const revision = text(raw.revision);
  const bindings = Object.entries(record(raw.occurrences));
  const occurrences: [string, ProxyOccurrence][] = [];
  for (const [key, value] of bindings) {
    const id = text(key);
    const binding = record(value);
    const artifactId = text(binding.artifactId);
    const outputTrackId = text(binding.outputTrackId);
    if (
      !Object.hasOwn(artifacts, artifactId) ||
      !Object.hasOwn(project_basis.clips, id)
    )
      throw new Error("Invalid proxy occurrence binding");
    if (Object.hasOwn(binding, "bakesMutes")) {
      const bakesMutes = flag(binding.bakesMutes);
      occurrences.push([id, { artifactId, outputTrackId, bakesMutes }]);
    }
  }
  if (occurrences.length !== bindings.length) {
    // Older writers omitted the flag on every occurrence. Mixed entries are malformed.
    if (!occurrences.length) throw new LegacyProxyOccurrencesError();
    throw new Error(INVALID_MUTE_FLAG);
  }
  return {
    mode,
    revision,
    project_basis,
    tracks,
    artifacts,
    occurrences: Object.fromEntries(occurrences),
  };
}

export function projectProxyBasis(project: ProjectView): ProxyProjectBasis {
  const clips: Record<string, ProxyClipBasis> = {};
  for (const rows of Object.values(project.clips.tracks))
    for (const clip of rows) {
      if (Object.hasOwn(clips, clip.id))
        throw new Error("Duplicate proxy clip ID");
      clips[clip.id] = {
        track_id: clip.track_id,
        origin_track_id: originTrackId(clip),
        source_id: clip.source_id,
        source_start: clip.source_start,
        source_end: clip.source_end,
        timeline_start: clip.timeline_start,
        timeline_end: clip.timeline_end,
      };
    }
  return {
    history_head_id: project.history.head_id,
    render_hashes: { ...project.render_status.proxy_hashes },
    clips,
  };
}

function sortedMap<T>(value: Readonly<Record<string, T>>): [string, T][] {
  return Object.entries(value).sort(([a], [b]) => a.localeCompare(b));
}

export function proxyBasisKey(basis: ProxyProjectBasis): string {
  return JSON.stringify([
    sortedMap(basis.render_hashes),
    sortedMap(basis.clips).map(([id, c]) => [
      id,
      c.track_id,
      c.origin_track_id,
      c.source_id,
      c.source_start,
      c.source_end,
      c.timeline_start,
      c.timeline_end,
    ]),
  ]);
}

/** The queue proves only local placements over the same authored audio. */
export function isQueuedMoveOverlay(
  manifest: ProxyManifest,
  displayed: ProxyProjectBasis,
  queue: readonly {
    type: string;
    payload: Record<string, unknown>;
    structural_mode?: string;
  }[],
  trackIds: readonly string[],
): boolean {
  if (
    Object.keys(manifest.artifacts).length !== 0 ||
    Object.keys(manifest.occurrences).length !== 0 ||
    queue.length === 0 ||
    JSON.stringify(sortedMap(displayed.render_hashes)) !==
      JSON.stringify(sortedMap(manifest.project_basis.render_hashes))
  )
    return false;
  const clips = { ...manifest.project_basis.clips };
  for (const command of queue) {
    if (
      command.type !== DocumentCommand.MoveClips ||
      command.structural_mode === "propose" ||
      !Array.isArray(command.payload.clips) ||
      command.payload.clips.length === 0 ||
      command.payload.clips.length > 10_000
    )
      return false;
    const seen = new Set<string>();
    for (const item of command.payload.clips) {
      if (!item || typeof item !== "object" || Array.isArray(item))
        return false;
      const move = item as Record<string, unknown>;
      if (
        typeof move.clip_id !== "string" ||
        seen.has(move.clip_id) ||
        typeof move.track_id !== "string" ||
        !trackIds.includes(move.track_id) ||
        typeof move.timeline_start !== "number" ||
        !Number.isFinite(move.timeline_start) ||
        move.timeline_start < 0
      )
        return false;
      const clip = clips[move.clip_id];
      if (!clip) return false;
      seen.add(move.clip_id);
      clips[move.clip_id] = {
        ...clip,
        track_id: move.track_id,
        timeline_start: move.timeline_start,
        timeline_end:
          move.timeline_start + (clip.timeline_end - clip.timeline_start),
      };
    }
  }
  return (
    proxyBasisKey({ ...manifest.project_basis, clips }) ===
    proxyBasisKey(displayed)
  );
}

/**
 * Where the episode ends: the stored duration can lag the clips, and the render
 * plays to the later of it and the last clip end, so playback does too.
 */
export function episodeEndSec(
  storedDurationSec: number,
  clipsByTrack: Readonly<Record<string, readonly ClipRow[]>>,
): number {
  let end = Number.isNaN(storedDurationSec) ? 0 : storedDurationSec;
  for (const clips of Object.values(clipsByTrack))
    for (const clip of clips)
      if (Number.isFinite(clip.timeline_end) && clip.timeline_end > end)
        end = clip.timeline_end;
  return end;
}

/**
 * Episode end for display and transport actions. With no stored duration this
 * uses the last clip end, which is also where the proxy transport bounds playback.
 */
export function episodeDurationSec(project: ProjectView | null): number {
  return project
    ? episodeEndSec(project.timeline_duration_sec ?? 0, project.clips.tracks)
    : 0;
}

/** The upper bound for a seek: the episode end, or NaN (no bound) while the stored duration is unknown (the proxy transport still clamps a seek to the last clip end). */
export function seekLimitSec(project: ProjectView | null): number {
  return project?.timeline_duration_sec == null
    ? Number.NaN
    : episodeDurationSec(project);
}

export function chunkRefKey(ref: ImmutableChunkRef): string {
  return JSON.stringify([ref.kind, ref.artifactId, ref.hash, ref.index]);
}

/** Every chunk the manifest names, of every track and occurrence artifact. */
export function manifestChunkRefs(
  manifest: ProxyManifest,
): ImmutableChunkRef[] {
  const refs: ImmutableChunkRef[] = [];
  const name = (
    kind: ImmutableChunkRef["kind"],
    descriptors: Readonly<Record<string, ProxyArtifactManifest>>,
  ) => {
    for (const [artifactId, { hash, urls }] of Object.entries(descriptors))
      urls.forEach((url, index) =>
        refs.push({ kind, artifactId, hash, index, url }),
      );
  };
  name("track", manifest.tracks);
  name("artifact", manifest.artifacts);
  return refs;
}

export function chunkIndexForSource(srcSec: number, chunkSec: number): number {
  return chunkSec <= 0 ? 0 : Math.max(0, Math.floor(srcSec / chunkSec));
}

export function chunkFileStartSec(
  idx: number,
  chunkSec: number,
  overlapMs: number,
): number {
  return Math.max(0, idx * chunkSec - (idx === 0 ? 0 : overlapMs / 1000));
}

export function offsetInChunk(
  srcSec: number,
  idx: number,
  chunkSec: number,
  overlapMs: number,
): number {
  return Math.max(0, srcSec - chunkFileStartSec(idx, chunkSec, overlapMs));
}

export function buildSchedule(
  authoredClips: readonly ClipRow[],
  windowStartSec: number,
  windowEndSec: number,
  manifest: ProxyManifest,
  volumeByTrack: Readonly<Record<string, readonly VolumePoint[]>> = {},
  onMissing: "throw" | "skip" = "throw",
): ScheduledSlice[] {
  const out: ScheduledSlice[] = [];
  const shells = expandTimedRows(authoredClips);
  const {
    placed: clips,
    overlapIn,
    overlapOut,
    borrowIn,
    borrowOut,
  } = placeLikeRender(shells.rows);
  const beforeCut = clipIdsBeforeCut([...clips]);
  const { gapIn, gapOut, microFadeMsOf } = shellGapEdges(authoredClips, shells);
  for (const placedClip of clips) {
    // A blending join plays `borrow` seconds of the recording beyond each edge.
    // The borrows are timeline seconds; a drifting clip reads them at its rate (#5589).
    const lead = borrowIn.get(placedClip.id) ?? 0;
    const tail = borrowOut.get(placedClip.id) ?? 0;
    const scale = clipTimeScale(placedClip);
    const clip =
      lead > 0 || tail > 0
        ? {
            ...placedClip,
            source_start:
              placedClip.source_start - (scale === 1 ? lead : lead / scale),
            source_end:
              placedClip.source_end + (scale === 1 ? tail : tail / scale),
            timeline_start: placedClip.timeline_start - lead,
            timeline_end: placedClip.timeline_end + tail,
          }
        : placedClip;
    const overlapInSec = overlapIn.get(clip.id) ?? 0;
    const overlapAfter = overlapOut.get(clip.id) ?? 0;
    if (
      clip.timeline_end <= windowStartSec ||
      clip.timeline_start >= windowEndSec
    )
      continue;
    const binding =
      manifest.occurrences[shells.parentOf.get(clip.id) ?? clip.id];
    const artifactId = binding?.artifactId ?? originTrackId(clip);
    const descriptor = binding
      ? manifest.artifacts[artifactId]
      : manifest.tracks[artifactId];
    if (!descriptor) {
      if (onMissing === "skip") continue;
      throw new Error("Missing proxy descriptor for occurrence");
    }
    const microFadeMs = microFadeMsOf.get(clip.track_id) ?? SPLIT_MICRO_FADE_MS;
    const envelope: ClipEnvelope = {
      // The render applies the envelope of the lane the clip sits on, not the
      // lane its audio came from.
      volume: volumeByTrack[clip.track_id] ?? [],
      timelineStartSec: clip.timeline_start,
      timelineEndSec: clip.timeline_end,
      sourceStartSec: clip.source_start,
      // A bleed-restore occurrence has its mutes baked in (`source_proxy_audio.py`);
      // a plain recording proxy does not.
      mute: binding?.bakesMutes
        ? []
        : muteSpansOf([
            ...(clip.mute_regions ?? []),
            ...(clip.ignored_word_regions ?? []),
          ]),
      automaticMute: binding?.bakesMutes
        ? []
        : automaticSpansOf(clip.off_speaker_mute_regions),
      // A blending join replaces both edge fades with the overlap's ramps. An
      // edge facing a short gap never cuts: it keeps its fade, at least the declick.
      fadeInSec:
        overlapInSec > 0
          ? overlapInSec
          : gapIn.has(clip.id)
            ? gapEdgeFadeSec(placedClip, clip.fade_in_ms, microFadeMs) * scale
            : isCutJoin(clip)
              ? 0
              : (Math.max(0, clip.fade_in_ms) / 1000) * scale,
      fadeOutSec:
        overlapAfter > 0
          ? overlapAfter
          : gapOut.has(clip.id)
            ? gapEdgeFadeSec(placedClip, clip.fade_out_ms, microFadeMs) * scale
            : beforeCut.has(clip.id)
              ? 0
              : (Math.max(0, clip.fade_out_ms) / 1000) * scale,
      fadeInCurve:
        overlapInSec > 0 || (isCutJoin(clip) && !gapIn.has(clip.id))
          ? "linear"
          : clipEdgeCurve(clip, "in"),
      fadeOutCurve:
        overlapAfter > 0 || (beforeCut.has(clip.id) && !gapOut.has(clip.id))
          ? "linear"
          : clipEdgeCurve(clip, "out"),
      gainLinear: dbToLinear(clipGainDb(clip)),
      ...(scale !== 1 && { timeScale: scale }),
    };
    const first = chunkIndexForSource(clip.source_start, descriptor.chunk_sec);
    const last = chunkIndexForSource(
      Math.max(clip.source_start, clip.source_end - 1e-9),
      descriptor.chunk_sec,
    );
    for (let index = first; index <= last; index++) {
      const start = Math.max(clip.source_start, index * descriptor.chunk_sec);
      const end = Math.min(clip.source_end, (index + 1) * descriptor.chunk_sec);
      const whenTimelineSec =
        scale === 1
          ? clip.timeline_start + start - clip.source_start
          : clip.timeline_start + (start - clip.source_start) * scale;
      if (
        end <= start ||
        (scale === 1
          ? whenTimelineSec + end - start
          : whenTimelineSec + (end - start) * scale) <= windowStartSec ||
        whenTimelineSec >= windowEndSec
      )
        continue;
      const url = descriptor.urls[index];
      if (index >= descriptor.chunk_count || !url) {
        if (onMissing === "skip") continue;
        throw new Error("Missing proxy chunk for occurrence");
      }
      out.push({
        chunk: {
          kind: binding ? "artifact" : "track",
          artifactId,
          hash: descriptor.hash,
          index,
          url,
        },
        // The render stages, mutes and faders the lane the clip sits on.
        outputTrackId: clip.track_id,
        bufferOffsetSec: offsetInChunk(
          start,
          index,
          descriptor.chunk_sec,
          descriptor.overlap_ms,
        ),
        durationSec: scale === 1 ? end - start : (end - start) * scale,
        whenTimelineSec,
        sourceStartSec: start,
        sourceEndSec: end,
        firstOfClip: index === first,
        lastOfClip: index === last,
        envelope,
      });
    }
  }
  return out;
}

/**
 * Expand clip lanes for tracks whose manifest has audio but no clips reference
 * them, matching legacy full-length playback on unclipped tracks.
 */
export function proxyClipsByTrack(
  project: Pick<ProjectView, "tracks" | "clips">,
  manifest: ProxyManifest,
): Record<string, readonly ClipRow[]> {
  const originTrackIds = new Set<string>();
  for (const clips of Object.values(project.clips.tracks)) {
    for (const clip of clips) {
      originTrackIds.add(clip.origin_track_id ?? clip.track_id);
    }
  }
  let expanded: Record<string, readonly ClipRow[]> | null = null;
  for (const track of project.tracks) {
    if (track.timeline_empty) continue;
    if ((project.clips.tracks[track.id]?.length ?? 0) > 0) continue;
    if (originTrackIds.has(track.id)) continue;
    const manifestTrack = manifest.tracks[track.id];
    if (!manifestTrack || !(manifestTrack.duration_sec > 0)) continue;
    expanded ??= { ...project.clips.tracks };
    expanded[track.id] = [
      {
        id: `__implicit_track_${track.id}`,
        track_id: track.id,
        origin_track_id: track.id,
        source_id: null,
        source_start: 0,
        source_end: manifestTrack.duration_sec,
        timeline_start: 0,
        timeline_end: manifestTrack.duration_sec,
        fade_in_ms: 0,
        fade_out_ms: 0,
        join_in_mode: "cut",
        source_duration_sec: manifestTrack.duration_sec,
        recording_key: null,
      },
    ];
  }
  return expanded ?? project.clips.tracks;
}
