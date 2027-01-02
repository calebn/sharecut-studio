import type {
  CombinedUtterance,
  ProjectView,
  TranscriptWordView,
} from "../types/project";
import { sameItems } from "./reuseUnchanged";
import {
  sameEdgeSuppressedWords,
  sameIgnoredWords,
  sameLockedWords,
  sameRowHeader,
  sameSuppressedOnly,
} from "./transcriptRowHeader";

type Placement = ProjectView["clips"]["tracks"][string][number];
type TimingStep = NonNullable<
  NonNullable<Placement["timing"]>["steps"]
>[number];
type PlacementChange =
  { kind: "changed" } | { kind: "same"; delta: number | null };

type FlatPlacementIndex = {
  byTrack: Map<string, Placement[]>;
  bySource: Map<string, Placement[]>;
};

type StartBucket = Map<number, CombinedUtterance | QueueBucket>;
type SourceQueueIndex = Map<string, Map<string, StartBucket>>;

class QueueBucket {
  readonly items: (CombinedUtterance | undefined)[];
  head = 0;

  constructor(first: CombinedUtterance, second: CombinedUtterance) {
    this.items = [first, second];
  }
}

export function utteranceSourceKey(utterance: CombinedUtterance): string {
  return `${utterance.track_id}\0${utterance.source_id ?? ""}\0${utterance.start}\0${utterance.end}`;
}

function sameNumberOrNaN(a: number, b: number): boolean {
  return a === b || (Number.isNaN(a) && Number.isNaN(b));
}

function sameSourceIdentity(
  a: CombinedUtterance,
  b: CombinedUtterance,
): boolean {
  return (
    a.track_id === b.track_id &&
    (a.source_id ?? "") === (b.source_id ?? "") &&
    sameNumberOrNaN(a.start, b.start) &&
    sameNumberOrNaN(a.end, b.end)
  );
}

function getStartBucket(
  index: SourceQueueIndex,
  trackId: string,
  sourceId: string,
  create: boolean,
): StartBucket | undefined {
  let bySource = index.get(trackId);
  if (!bySource) {
    if (!create) return undefined;
    bySource = new Map();
    index.set(trackId, bySource);
  }
  let byStart = bySource.get(sourceId);
  if (!byStart) {
    if (!create) return undefined;
    byStart = new Map();
    bySource.set(sourceId, byStart);
  }
  return byStart;
}

function buildSourceQueue(
  utterances: readonly CombinedUtterance[],
  fromIndex: number,
): SourceQueueIndex {
  const index: SourceQueueIndex = new Map();
  for (let i = fromIndex; i < utterances.length; i += 1) {
    const utterance = utterances[i]!;
    if (!utterance.words) continue;
    const byStart = getStartBucket(
      index,
      utterance.track_id,
      utterance.source_id ?? "",
      true,
    )!;
    const existing = byStart.get(utterance.start);
    if (existing === undefined) {
      byStart.set(utterance.start, utterance);
    } else if (existing instanceof QueueBucket) {
      existing.items.push(utterance);
    } else {
      byStart.set(utterance.start, new QueueBucket(existing, utterance));
    }
  }
  return index;
}

function shiftSourceQueue(
  index: SourceQueueIndex,
  utterance: CombinedUtterance,
): CombinedUtterance | undefined {
  const byStart = getStartBucket(
    index,
    utterance.track_id,
    utterance.source_id ?? "",
    false,
  );
  if (!byStart) return undefined;
  const entry = byStart.get(utterance.start);
  if (entry === undefined) return undefined;
  if (!(entry instanceof QueueBucket)) {
    if (!sameNumberOrNaN(entry.end, utterance.end)) return undefined;
    byStart.delete(utterance.start);
    return entry;
  }
  const { items } = entry;
  for (let i = entry.head; i < items.length; i += 1) {
    const candidate = items[i];
    if (candidate === undefined) continue;
    if (sameNumberOrNaN(candidate.end, utterance.end)) {
      if (i === entry.head) {
        entry.head += 1;
        while (entry.head < items.length && items[entry.head] === undefined) {
          entry.head += 1;
        }
        if (entry.head >= items.length) byStart.delete(utterance.start);
      } else {
        // Rare: multiple rows share start with different end; mark consumed.
        items[i] = undefined;
      }
      return candidate;
    }
  }
  return undefined;
}

function remapOverlayWords(
  words: TranscriptWordView[],
  previous: CombinedUtterance,
  incoming: CombinedUtterance,
): TranscriptWordView[] {
  const prevStart = previous.timeline_start;
  const nextStart = incoming.timeline_start;
  const delta =
    typeof prevStart === "number" && typeof nextStart === "number"
      ? nextStart - prevStart
      : 0;
  return words.map((word) => {
    const next: TranscriptWordView = { ...word };
    if (typeof word.timeline_start === "number") {
      next.timeline_start = word.timeline_start + delta;
    }
    if (typeof word.timeline_end === "number") {
      next.timeline_end = word.timeline_end + delta;
    }
    if (word.mappable === undefined && incoming.mappable !== undefined) {
      next.mappable = incoming.mappable;
    }
    return next;
  });
}

function remapWouldFillMappable(
  words: readonly TranscriptWordView[],
  row: CombinedUtterance,
): boolean {
  return (
    row.mappable !== undefined && words.some((w) => w.mappable === undefined)
  );
}

function samePlacementTranslation(
  previous: CombinedUtterance,
  incoming: CombinedUtterance,
): boolean {
  if (previous.mappable !== incoming.mappable) return false;
  const before = previous.timeline_spans;
  const after = incoming.timeline_spans;
  if (!before?.length && !after?.length) return true;
  if (!before || !after || before.length !== after.length) return false;
  const delta = (incoming.timeline_start ?? 0) - (previous.timeline_start ?? 0);
  for (let i = 0; i < before.length; i += 1) {
    const span = before[i]!;
    const afterSpan = after[i]!;
    if (
      !(Math.abs(span.start + delta - afterSpan.start) < 1e-7) ||
      !(Math.abs(span.end + delta - afterSpan.end) < 1e-7)
    ) {
      return false;
    }
  }
  return true;
}

function sameTimingSteps(
  a: readonly TimingStep[] | undefined,
  b: readonly TimingStep[] | undefined,
): boolean {
  if (!a?.length && !b?.length) return true;
  if (!a || !b) return false;
  return sameItems(
    a,
    b,
    (x, y) => x.at === y.at && x.delta_sec === y.delta_sec,
  );
}

function pushGrouped(
  map: Map<string, Placement[]>,
  key: string,
  clip: Placement,
): void {
  const list = map.get(key);
  if (list) list.push(clip);
  else map.set(key, [clip]);
}

function indexPlacements(project: ProjectView): FlatPlacementIndex {
  const byTrack = new Map<string, Placement[]>();
  const bySource = new Map<string, Placement[]>();
  for (const lane of Object.values(project.clips.tracks)) {
    for (let i = 0; i < lane.length; i += 1) {
      const clip = lane[i]!;
      pushGrouped(byTrack, clip.track_id, clip);
      if (
        clip.origin_track_id != null &&
        clip.origin_track_id !== clip.track_id
      ) {
        pushGrouped(byTrack, clip.origin_track_id, clip);
      }
      if (clip.source_id != null) {
        pushGrouped(bySource, clip.source_id, clip);
      }
    }
  }
  return { byTrack, bySource };
}

function recordingPlacementsMap(
  index: FlatPlacementIndex,
  trackId: string,
  sourceId: string | null,
): Map<string, Placement> {
  const clips = new Map<string, Placement>();
  const trackList = index.byTrack.get(trackId);
  if (trackList) {
    for (let i = 0; i < trackList.length; i += 1) {
      const clip = trackList[i]!;
      clips.set(clip.id, clip);
    }
  }
  if (sourceId != null) {
    const sourceList = index.bySource.get(sourceId);
    if (sourceList) {
      for (let i = 0; i < sourceList.length; i += 1) {
        const clip = sourceList[i]!;
        clips.set(clip.id, clip);
      }
    }
  }
  return clips;
}

function comparePlacements(
  before: Map<string, Placement>,
  after: Map<string, Placement>,
): PlacementChange {
  if (before.size !== after.size) return { kind: "changed" };
  let delta: number | null = null;
  for (const [id, clip] of before) {
    const next = after.get(id);
    if (!next) return { kind: "changed" };
    delta ??= next.timeline_start - clip.timeline_start;
    if (
      clip.track_id !== next.track_id ||
      clip.origin_track_id !== next.origin_track_id ||
      clip.source_id !== next.source_id ||
      clip.recording_key !== next.recording_key ||
      clip.timing_steps !== next.timing_steps ||
      clip.timing_summary !== next.timing_summary ||
      clip.source_start !== next.source_start ||
      clip.source_end !== next.source_end ||
      Math.abs(next.timeline_start - clip.timeline_start - delta) >= 1e-7 ||
      Math.abs(next.timeline_end - clip.timeline_end - delta) >= 1e-7 ||
      !sameTimingSteps(clip.timing?.steps, next.timing?.steps)
    ) {
      return { kind: "changed" };
    }
  }
  return { kind: "same", delta };
}

function clipMappingComparison(previous: ProjectView, incoming: ProjectView) {
  let beforeIndex: FlatPlacementIndex | null = null;
  let afterIndex: FlatPlacementIndex | null = null;
  const sameTracksRef = previous.clips.tracks === incoming.clips.tracks;
  const changes = new Map<string, Map<string | null, PlacementChange>>();

  const getChange = (
    trackId: string,
    sourceId: string | null,
  ): PlacementChange => {
    let bySource = changes.get(trackId);
    if (bySource) {
      const existing = bySource.get(sourceId);
      if (existing) return existing;
    } else {
      bySource = new Map();
      changes.set(trackId, bySource);
    }
    beforeIndex ??= indexPlacements(previous);
    let change: PlacementChange;
    if (sameTracksRef) {
      const hasTrackClips = (beforeIndex.byTrack.get(trackId)?.length ?? 0) > 0;
      const hasSourceClips =
        sourceId !== null &&
        (beforeIndex.bySource.get(sourceId)?.length ?? 0) > 0;
      change = {
        kind: "same",
        delta: hasTrackClips || hasSourceClips ? 0 : null,
      };
    } else {
      afterIndex ??= indexPlacements(incoming);
      change = comparePlacements(
        recordingPlacementsMap(beforeIndex, trackId, sourceId),
        recordingPlacementsMap(afterIndex, trackId, sourceId),
      );
    }
    bySource.set(sourceId, change);
    return change;
  };

  return (row: CombinedUtterance, next: CombinedUtterance): boolean => {
    const change = getChange(row.track_id, row.source_id ?? null);
    const delta = (next.timeline_start ?? 0) - (row.timeline_start ?? 0);
    return (
      change.kind === "same" &&
      (change.delta === null || Math.abs(change.delta - delta) < 1e-7)
    );
  };
}

/**
 * Re-seat hydrated `words` from `previous` onto `incoming` shell utterances
 * whenever row headers, timing, and governing clip placements still agree.
 */
export function overlayTranscriptWords(
  previous: ProjectView["transcript"],
  incoming: ProjectView["transcript"],
  previousProject: ProjectView,
  incomingProject: ProjectView,
): { transcript: ProjectView["transcript"]; complete: boolean } {
  if (!incoming) {
    return { transcript: incoming, complete: false };
  }
  const prevUtterances = previous?.utterances ?? [];
  const nextUtterances = incoming.utterances;
  const sameClipMapping = clipMappingComparison(
    previousProject,
    incomingProject,
  );
  let prevCursor = 0;
  let sawIncomingWords = false;
  let lazyBySource: SourceQueueIndex | null = null;
  let complete = nextUtterances.length > 0;
  let allSameAsPrev =
    previous !== undefined && prevUtterances.length === nextUtterances.length;
  const utterances = new Array<CombinedUtterance>(nextUtterances.length);

  for (let i = 0; i < nextUtterances.length; i += 1) {
    const utterance = nextUtterances[i]!;
    if (utterance.words) {
      sawIncomingWords = true;
      utterances[i] = utterance;
      if (allSameAsPrev && utterance !== prevUtterances[i]) {
        allSameAsPrev = false;
      }
      continue;
    }
    let prior: CombinedUtterance | undefined;
    if (lazyBySource === null) {
      if (!sawIncomingWords) {
        while (
          prevCursor < prevUtterances.length &&
          !prevUtterances[prevCursor]!.words
        ) {
          prevCursor += 1;
        }
        if (
          prevCursor < prevUtterances.length &&
          sameSourceIdentity(prevUtterances[prevCursor]!, utterance)
        ) {
          prior = prevUtterances[prevCursor++];
        } else {
          lazyBySource = buildSourceQueue(prevUtterances, prevCursor);
          prior = shiftSourceQueue(lazyBySource, utterance);
        }
      } else {
        lazyBySource = buildSourceQueue(prevUtterances, prevCursor);
        prior = shiftSourceQueue(lazyBySource, utterance);
      }
    } else {
      prior = shiftSourceQueue(lazyBySource, utterance);
    }

    if (
      !prior?.words ||
      prior.text !== utterance.text ||
      prior.word_split !== utterance.word_split ||
      !sameClipMapping(prior, utterance) ||
      !samePlacementTranslation(prior, utterance) ||
      !sameIgnoredWords(prior, utterance) ||
      !sameEdgeSuppressedWords(prior, utterance) ||
      !sameSuppressedOnly(prior, utterance) ||
      !sameLockedWords(prior, utterance)
    ) {
      complete = false;
      utterances[i] = utterance;
      if (allSameAsPrev && utterance !== prevUtterances[i]) {
        allSameAsPrev = false;
      }
      continue;
    }
    const resolved =
      sameRowHeader(prior, utterance) &&
      !remapWouldFillMappable(prior.words, utterance)
        ? prior
        : {
            ...utterance,
            words: remapOverlayWords(prior.words, prior, utterance),
          };
    utterances[i] = resolved;
    if (allSameAsPrev && resolved !== prevUtterances[i]) {
      allSameAsPrev = false;
    }
  }

  const kept = allSameAsPrev && previous ? previous.utterances : utterances;
  return { transcript: { ...incoming, utterances: kept }, complete };
}
