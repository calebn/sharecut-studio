import type { PersonData } from "../../../system/personData";
import type {
  CombinedUtterance,
  EditBoundaryView,
  PendingEditView,
  ProjectView,
  TrackView,
} from "../../../types/project";
import { wordsForUtterance } from "../../../utils/transcript";
import {
  buildScriptModel,
  type ScriptModel,
  type ScriptWordRef,
  speakerColorIndex,
  wordKey,
} from "./scriptModel";

export const NO_UTTERANCES: readonly CombinedUtterance[] = [];
export const NO_BOUNDARIES: readonly EditBoundaryView[] = [];
export const NO_PENDING: readonly PendingEditView[] = [];
export const NO_TRACKS: readonly TrackView[] = [];

export type ScriptHostModel = {
  model: ScriptModel;
  texts: readonly string[];
  silent: ReadonlySet<number>;
  unsure: readonly number[];
  cutAway: ReadonlySet<string>;
  hasWords: boolean;
};

export type ScriptModelSource = {
  utterances: readonly CombinedUtterance[];
  boundaries: readonly EditBoundaryView[];
  pending: readonly PendingEditView[];
  tracks: readonly TrackView[];
};

export function personOf(
  tracks: readonly TrackView[],
): (trackId: string, speaker: string) => PersonData {
  return (trackId, speaker) => {
    const at = tracks.findIndex((track) => track.id === trackId);
    return {
      name: speaker || tracks[at]?.speaker || trackId,
      colorIndex: speakerColorIndex(at),
    };
  };
}

export function scriptHostModelOf(
  source: ScriptModelSource,
  person: (trackId: string, speaker: string) => PersonData,
): ScriptHostModel {
  const { utterances, boundaries, pending } = source;
  const model = buildScriptModel({
    utterances,
    boundaries,
    pending,
    person,
  });
  const silent = new Set<number>();
  const cutAway = new Set<string>();
  for (const utterance of utterances) {
    for (const word of wordsForUtterance(utterance)) {
      if (word.word_index == null) continue;
      const ref: ScriptWordRef = {
        trackId: utterance.track_id,
        sourceId: utterance.source_id ?? null,
        wordIndex: word.word_index,
      };
      if (word.mappable === false) cutAway.add(wordKey(ref));
      if (!utterance.suppressed_only) continue;
      const index = model.indexOf(ref);
      if (index !== undefined) silent.add(index);
    }
  }
  const texts: string[] = [];
  const unsure: number[] = [];
  for (const turn of model.turns) {
    for (const word of turn.words) {
      texts[word.index] = word.text;
      if (
        word.lowConfidence &&
        !silent.has(word.index) &&
        model.refs[word.index]?.wordIndex != null &&
        !cutAway.has(wordKey(model.refs[word.index]))
      ) {
        unsure.push(word.index);
      }
    }
  }
  return {
    model,
    texts,
    silent,
    unsure,
    cutAway,
    hasWords: model.refs.length > 0,
  };
}

type TracksModelMap = WeakMap<readonly TrackView[], ScriptHostModel>;
type PendingModelMap = WeakMap<readonly PendingEditView[], TracksModelMap>;
type BoundariesModelMap = WeakMap<readonly EditBoundaryView[], PendingModelMap>;

const modelsByInputs = new WeakMap<
  readonly CombinedUtterance[],
  BoundariesModelMap
>();

function getOrCreate<K extends object, V>(
  map: WeakMap<K, V>,
  key: K,
  create: () => V,
): V {
  const existing = map.get(key);
  if (existing !== undefined) return existing;
  const created = create();
  map.set(key, created);
  return created;
}

export function scriptModelForInputs(
  source: ScriptModelSource,
): ScriptHostModel {
  const { utterances, boundaries, pending, tracks } = source;
  const byBoundaries = getOrCreate(
    modelsByInputs,
    utterances,
    () => new WeakMap(),
  );
  const byPending = getOrCreate(byBoundaries, boundaries, () => new WeakMap());
  const byTracks = getOrCreate(byPending, pending, () => new WeakMap());
  return getOrCreate(byTracks, tracks, () =>
    scriptHostModelOf(source, personOf(tracks)),
  );
}

export function scriptModelFor(project: ProjectView): ScriptHostModel {
  return scriptModelForInputs({
    utterances: project.transcript?.utterances ?? NO_UTTERANCES,
    boundaries: project.edit_boundaries ?? NO_BOUNDARIES,
    pending: project.pending_edits ?? NO_PENDING,
    tracks: project.tracks ?? NO_TRACKS,
  });
}
