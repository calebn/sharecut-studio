import type { PersonData } from "../../../system/personData";
import type {
  CombinedUtterance,
  EditBoundaryView,
  PendingEditView,
  ProjectView,
  TrackView,
} from "../../../types/project";
import { getHostExtras } from "./scriptBaseCache";
import {
  buildScriptBase,
  type ScriptBase,
  type ScriptModel,
  speakerColorIndex,
  withSuggestions,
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

type HostBase = Omit<ScriptHostModel, "model"> & { base: ScriptBase };

function fallbackExtrasOf(
  base: ScriptBase,
  utterances: readonly CombinedUtterance[],
) {
  const silent = new Set<number>();
  const cutAway = new Set<string>();
  for (const utterance of utterances) {
    const words = utterance.words;
    if (!words || words.length === 0) continue;
    const suppressedOnly = Boolean(utterance.suppressed_only);
    let prefix: string | null = null;
    for (const word of words) {
      if (word.word_index == null) continue;
      if (word.mappable !== false && !suppressedOnly) continue;
      if (word.mappable === false) {
        prefix ??= `${utterance.track_id}:${utterance.source_id ?? ""}:`;
        cutAway.add(`${prefix}${word.word_index}`);
      }
      if (!suppressedOnly) continue;
      const index = base.indexOf({
        trackId: utterance.track_id,
        sourceId: utterance.source_id ?? null,
        wordIndex: word.word_index,
      });
      if (index !== undefined) silent.add(index);
    }
  }
  const texts = new Array<string>(base.refs.length);
  const unsure: number[] = [];
  const hasCutAway = cutAway.size > 0;
  for (const turn of base.turns) {
    for (const word of turn.words) {
      texts[word.index] = word.text;
      if (word.lowConfidence && !silent.has(word.index)) {
        const ref = base.refs[word.index];
        if (
          ref?.wordIndex != null &&
          (!hasCutAway || !cutAway.has(wordKey(ref)))
        ) {
          unsure.push(word.index);
        }
      }
    }
  }
  return {
    texts,
    silent,
    unsure,
    cutAway,
    hasWords: base.refs.length > 0,
  };
}

const MAX_RECENT_BASES = 4;
const recentBaseByKey = new Map<string, ScriptBase>();

function rememberRecentBase(key: string, base: ScriptBase): void {
  recentBaseByKey.delete(key);
  recentBaseByKey.set(key, base);
  if (recentBaseByKey.size > MAX_RECENT_BASES) {
    const oldest = recentBaseByKey.keys().next().value;
    if (oldest !== undefined) recentBaseByKey.delete(oldest);
  }
}

function hostBaseOf(
  source: Pick<ScriptModelSource, "utterances" | "boundaries">,
  person: (trackId: string, speaker: string) => PersonData,
  peopleKey: string,
): HostBase {
  const { utterances, boundaries } = source;
  const previous = recentBaseByKey.get(peopleKey);
  const base = buildScriptBase({ utterances, boundaries, person }, previous);
  rememberRecentBase(peopleKey, base);
  const extras = getHostExtras(base) ?? fallbackExtrasOf(base, utterances);
  return { base, ...extras };
}

type PeopleModel = { key: string; model: ScriptHostModel };
type Layers = {
  latest: { key: string; base: HostBase } | null;
  byPending: WeakMap<readonly PendingEditView[], PeopleModel>;
};
type BoundariesMap = WeakMap<readonly EditBoundaryView[], Layers>;

const modelsByInputs = new WeakMap<
  readonly CombinedUtterance[],
  BoundariesMap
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
  const people = tracks.map(
    ({ id, speaker }): TrackPerson => ({
      id,
      speaker,
    }),
  );
  const key = JSON.stringify(people);
  const layers = getOrCreate(
    byBoundaries,
    boundaries,
    (): Layers => ({ latest: null, byPending: new WeakMap() }),
  );
  const shown = layers.byPending.get(pending);
  if (shown?.key === key) return shown.model;
  if (layers.latest?.key !== key)
    layers.latest = { key, base: hostBaseOf(source, personOf(people), key) };
  const { base, ...rest } = layers.latest.base;
  const model = { ...rest, model: withSuggestions(base, pending) };
  layers.byPending.set(pending, { key, model });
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
