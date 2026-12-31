import type { NeedTarget } from "../../models";
import type { SourceCardProps } from "../../system/SourceCard";
import type { PipelineJobSnapshot } from "../../types/pipeline";
import type { TrackView } from "../../types/project";
import { mergeTargetLanes } from "../../utils/speakerSplit";
import { formatTimeShort } from "../../utils/time";
import { sessionFailed } from "./agentRun";
import { rowOutcome, rowProgress } from "./prepareMappers";
import { isLive } from "./prepareShared";
import type { PrepareSession, PrepareSource } from "./prepareTypes";
import { isTrackSplittable } from "./splitSpeakersModel";

export function sourceTracks(tracks: readonly TrackView[]): TrackView[] {
  return tracks.filter((track) => track.role === "dialogue");
}

export function countSourceFiles(tracks: readonly TrackView[]): number {
  const splits = new Set<string>();
  let separateFiles = 0;
  for (const track of tracks) {
    if (track.speaker_split_id && track.speaker_audio_sec !== null) {
      splits.add(track.speaker_split_id);
    } else {
      separateFiles += 1;
    }
  }
  return separateFiles + splits.size;
}

export function hasMedia(track: Pick<TrackView, "media_path">): boolean {
  return Boolean(track.media_path);
}

function mediaName(track: TrackView): string {
  const path = track.media_path;
  if (!path) return track.id;
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] || track.id;
}

export function transcriptIndex(
  utterances: readonly { track_id: string; speaker: string }[] | undefined,
  tracks: readonly (Pick<TrackView, "id" | "transcribed"> &
    Partial<Pick<TrackView, "transcript_stale" | "media_path">>)[] = [],
  /** Whether the person kept this track's words when its audio was replaced. */
  isKept: (track: Pick<TrackView, "id" | "media_path">) => boolean = () =>
    false,
): { transcribed: ReadonlySet<string>; voices: ReadonlyMap<string, number> } {
  const speakers = new Map<string, Set<string>>();
  for (const row of utterances ?? []) {
    const set = speakers.get(row.track_id) ?? new Set<string>();
    set.add(row.speaker);
    speakers.set(row.track_id, set);
  }
  const transcribed = new Set(speakers.keys());
  for (const track of tracks) {
    if (track.transcribed) transcribed.add(track.id);
    // Its audio was replaced: these are the words of the file before.
    if (track.transcript_stale && !isKept(track)) transcribed.delete(track.id);
  }
  return {
    transcribed,
    voices: new Map([...speakers].map(([id, set]) => [id, set.size])),
  };
}

export type SplitProgress = { detail?: string; progress?: number };

type SessionsInput = {
  tracks: readonly TrackView[];
  transcribed: ReadonlySet<string>;
  /** A host may split; a review guest may not. */
  mayManage: boolean;
  ingestBusy: boolean;
  playingId: string | null;
  splitting: Readonly<Record<string, SplitProgress>>;
  splitFailed: Readonly<Record<string, string>>;
  /** Tracks whose split stopped for a missing model, which the card asks for in place. */
  splitNeeds?: Readonly<Record<string, NeedTarget>>;
  job: PipelineJobSnapshot | null;
  /** Tracks added to a project that already ran, not processed yet. */
  newTrackIds?: ReadonlySet<string>;
};

/** Any unsplit dialogue track with audio offers Split speakers to a host (#5840). */
function offersSplit(
  track: TrackView,
  input: Pick<SessionsInput, "mayManage">,
): boolean {
  return isTrackSplittable(track, input.mayManage);
}

function audioTime(track: TrackView): string | undefined {
  const seconds = track.speaker_audio_sec ?? track.duration_sec;
  return seconds != null && (seconds > 0 || track.speaker_audio_sec === 0)
    ? `${formatTimeShort(seconds)} of audio`
    : undefined;
}

function sourceState(
  track: TrackView,
  input: SessionsInput,
): { state: SourceCardProps["state"]; cause?: string; model?: NeedTarget } {
  const model = input.splitNeeds?.[track.id];
  if (model) return { state: "failed", model };
  const failure = input.splitFailed[track.id];
  if (failure) return { state: "failed", cause: failure };
  if (input.splitting[track.id]) return { state: "splitting" };
  if (!hasMedia(track)) {
    return input.ingestBusy
      ? { state: "uploading" }
      : { state: "failed", cause: "This track has no audio yet." };
  }
  if (input.ingestBusy && !(track.duration_sec && track.duration_sec > 0)) {
    return { state: "probing" };
  }
  if (!track.speaker?.trim()) return { state: "needs-name" };
  return { state: input.newTrackIds?.has(track.id) ? "new" : "ready" };
}

function prepareSource(track: TrackView, input: SessionsInput): PrepareSource {
  const splittable = offersSplit(track, input);
  const { state, cause, model } = sourceState(track, input);
  const split = input.splitting[track.id];
  return {
    id: track.id,
    state,
    name: track.speaker ?? "",
    fileName: mediaName(track),
    audioTime: audioTime(track),
    playing: input.playingId === track.id,
    canSplit: splittable,
    splitDetail: split?.detail,
    progress: split?.progress,
    cause,
    model,
    mergeInto: input.mayManage
      ? mergeTargetLanes(input.tracks, track.id).map((lane) => lane.id)
      : [],
  };
}

function sessionStatus(
  input: SessionsInput,
  sources: readonly TrackView[],
): Pick<PrepareSession, "status" | "progress"> {
  const job = input.job;
  if (isLive(job)) {
    const transcribe = rowOutcome(job, "transcribe");
    if (transcribe?.state === "done") return { status: "done" };
    if (transcribe?.state === "running") {
      return {
        status: "running",
        progress: rowProgress(job, "transcribe")?.value,
      };
    }
    if (transcribe?.state === "queued" && !transcribe.skipped) {
      return { status: "running" };
    }
  }
  if (sessionFailed(job)) return { status: "failed" };
  if (sources.some((t) => input.newTrackIds?.has(t.id))) {
    return { status: "new" };
  }
  const done =
    sources.length > 0 && sources.every((t) => input.transcribed.has(t.id));
  return { status: done ? "done" : "idle" };
}

/**
 * The Sources column. Imports are grouped into one session for now: the
 * project does not say which recording session a track came from, so true
 * sessions wait for the Record flow to leave that on the track.
 */
export function prepareSessions(input: SessionsInput): PrepareSession[] {
  const sources = sourceTracks(input.tracks);
  if (sources.length === 0) return [];
  const names = new Set(
    sources.map((t) => t.speaker?.trim().toLowerCase()).filter(Boolean),
  );
  const longest = Math.max(0, ...sources.map((t) => t.duration_sec ?? 0));
  return [
    {
      id: "session-1",
      title: "Session 1",
      people: Math.max(names.size, 1),
      takes: sources.length,
      duration: formatTimeShort(longest),
      target: "end",
      targetLocked: true,
      ...sessionStatus(input, sources),
      sources: sources.map((track) => prepareSource(track, input)),
    },
  ];
}

export function trackLabel(track: Pick<TrackView, "label" | "id">): string {
  return track.label || track.id;
}
