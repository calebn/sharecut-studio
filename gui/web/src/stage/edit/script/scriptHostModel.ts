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

type TrackPerson = Pick<TrackView, "id" | "speaker">;

export function personOf(
  tracks: readonly TrackPerson[],
): (trackId: string, speaker: string) => PersonData {
  const byId = new Map<string, { track: TrackPerson; index: number }>();
  for (let i = 0; i < tracks.length; i += 1) {
    const track = tracks[i]!;
    if (!byId.has(track.id)) {
      byId.set(track.id, { track, index: i });
    }
  }
  return (trackId, speaker) => {
    const entry = byId.get(trackId);
    const at = entry ? entry.index : -1;
    return {
      name: speaker || entry?.track.speaker || trackId,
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
    const suppressedOnly = Boolean(utterance.suppressed_only);
    for (const word of wordsForUtterance(utterance)) {
      if (word.word_index == null) continue;
      if (word.mappable !== false && !suppressedOnly) continue;
      const ref: ScriptWordRef = {
        trackId: utterance.track_id,
        sourceId: utterance.source_id ?? null,
        wordIndex: word.word_index,
      };
      if (word.mappable === false) cutAway.add(wordKey(ref));
      if (!suppressedOnly) continue;
      const index = model.indexOf(ref);
      if (index !== undefined) silent.add(index);
    }
  }
  const texts: string[] = [];
  const unsure: number[] = [];
  for (const turn of model.turns) {
    for (const word of turn.words) {
      texts[word.index] = word.text;
      const ref = model.refs[word.index];
      if (
        word.lowConfidence &&
        !silent.has(word.index) &&
        ref?.wordIndex != null &&
        !cutAway.has(wordKey(ref))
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

type PeopleModel = { key: string; model: ScriptHostModel };
type PendingModelMap = WeakMap<readonly PendingEditView[], PeopleModel>;
type BoundariesModelMap = WeakMap<readonly EditBoundaryView[], PendingModelMap>;

const modelsByInputs = new WeakMap<
  readonly CombinedUtterance[],
  BoundariesModelMap
>();

function getOrCreate<K, V>(
  map: { get(key: K): V | undefined; set(key: K, value: V): unknown },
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
  const people = tracks.map(
    ({ id, speaker }): TrackPerson => ({
      id,
      speaker,
    }),
  );
  const key = JSON.stringify(people);
  const latest = byPending.get(pending);
  if (latest?.key === key) return latest.model;
  const model = scriptHostModelOf(source, personOf(people));
  byPending.set(pending, { key, model });
  return model;
}

export function scriptModelFor(project: ProjectView): ScriptHostModel {
  return scriptModelForInputs({
    utterances: project.transcript?.utterances ?? NO_UTTERANCES,
    boundaries: project.edit_boundaries ?? NO_BOUNDARIES,
    pending: project.pending_edits ?? NO_PENDING,
    tracks: project.tracks ?? NO_TRACKS,
  });
}
