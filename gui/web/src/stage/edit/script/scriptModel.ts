import { transcriptWordAnchorsOf } from "../../../presence/anchors";
import type { PersonData } from "../../../system/personData";
import type {
  ScriptMark,
  ScriptSelection,
  ScriptTurn,
  ScriptWord,
  WordsSelection,
} from "../../../system/scriptPieces";
import { placeEditBoundaries } from "../../../transcript/editBoundaryPlacement";
import {
  isLowConfidenceWord,
  isSuspectHallucinationWord,
} from "../../../transcript/lowConfidence";
import type {
  CombinedUtterance,
  EditBoundaryView,
  PendingEditView,
  Selection,
  TranscriptWordView,
} from "../../../types/project";
import { pendingKind } from "../../../utils/editMarkerRegistry";
import { pendingEditTrackIds } from "../../../utils/edits";
import { formatTimeShort } from "../../../utils/time";
import {
  groupConsecutiveSpeakerTurns,
  turnSeekSec,
  wordsForUtterance,
} from "../../../utils/transcript";

/**
 * Where a Script word lives in the project: the pane only knows its window index.
 * `wordIndex` is null for a word the project gives no index (a row that has no
 * word timings): it can be shown and seeked but never addressed.
 */
export type ScriptWordRef = {
  trackId: string;
  sourceId: string | null;
  wordIndex: number | null;
};

export type ScriptModelInput = {
  /** The utterances to show. The words an applied cut took out may remain among them as unmappable; the boundaries show those at the join. */
  utterances: readonly CombinedUtterance[];
  /** Applied cuts. Each carries the words it took out, which the model puts back as cut words at the join. */
  boundaries: readonly EditBoundaryView[];
  /** Suggestions the words fall under. Applied ones are skipped. */
  pending: readonly PendingEditView[];
  /** Who speaks on a track, by name and colour. */
  person: (trackId: string, speaker: string) => PersonData;
};

export type ScriptModel = {
  turns: readonly ScriptTurn[];
  /** The project word behind each window index. */
  refs: readonly ScriptWordRef[];
  /**
   * The window index of a project word, or undefined when the pane does not show
   * it. A word listed under two utterances (a word straddling them) has two:
   * `first` (default) gives the earlier one, `last` the later one.
   */
  indexOf: (ref: ScriptWordRef, side?: "first" | "last") => number | undefined;
  /** Where the playhead goes for a window index: the word's start on the timeline, or null for a cut word. */
  seekSecOf: (index: number) => number | null;
  /** The word's span on the timeline, or null for a cut word. */
  timeOf: (index: number) => { start: number; end: number } | null;
  /** Whether the index belongs to a cut preview or seam instead of running text. */
  isCut: (index: number) => boolean;
  /** Source seconds; a cut does not move it. */
  starts: readonly number[];
};

type MarkableWord = { sourceMid: number; index: number; turn: number };

/** The model before suggestions. `lanes` holds each track's uncut words by their middle in source time. */
export type ScriptBase = ScriptModel & {
  lanes: ReadonlyMap<string, readonly MarkableWord[]>;
};

/** The speaker palette has eight colours; a track takes one by its position. */
export function speakerColorIndex(trackPosition: number): number {
  return Math.max(trackPosition, 0) % 8;
}

/** Stable name for a word: the key the pane carries on `ScriptWord.key`. */
export function wordKey(ref: ScriptWordRef): string {
  return `${recordingKey(ref)}${ref.wordIndex ?? ""}`;
}

/** The part of `wordKey` every word of one recording shares. */
const recordingKey = (ref: ScriptWordRef) =>
  `${ref.trackId}:${ref.sourceId ?? ""}:`;

/** Where one recording's words sit in the model, by word index. `last` and `repeats` hold only words listed twice. */
type RecordingSlots = {
  key: string;
  first: Map<number, number>;
  last: Map<number, number>;
  repeats: Map<number, number>;
};

function cutWordKey(
  ref: ScriptWordRef,
  text: string,
  sourceSpan?: { start: number; end: number },
): string {
  const index = ref.wordIndex;
  const transcriptWordIndex = index != null && index < 0 ? -1 - index : index;
  return JSON.stringify([
    ref.trackId,
    ref.sourceId,
    transcriptWordIndex,
    text,
    ...(sourceSpan ? [sourceSpan.start, sourceSpan.end] : []),
  ]);
}

const NO_TIME = null;

function wordSeek(word: TranscriptWordView): number | null {
  if (word.mappable === false) return NO_TIME;
  return word.timeline_start ?? NO_TIME;
}

/** Pending cuts that can mark words, by track, so a word only looks at its own track's edits. */
function pendingByTrack(
  pending: readonly PendingEditView[],
): Map<string, PendingEditView[]> {
  const byTrack = new Map<string, PendingEditView[]>();
  for (const edit of pending) {
    if (
      edit.applied ||
      edit.source_start == null ||
      edit.source_end == null ||
      pendingKind(edit.type) !== "pending-remove"
    ) {
      continue;
    }
    for (const trackId of pendingEditTrackIds(edit)) {
      const list = byTrack.get(trackId);
      if (list) list.push(edit);
      else byTrack.set(trackId, [edit]);
    }
  }
  return byTrack;
}

function markOf(word: TranscriptWordView): ScriptMark | undefined {
  if (word.ignored || word.suppressed) return { kind: "muted" };
  return undefined;
}

/** A word on its way into the model, before window indices are handed out. */
type DraftWord = {
  ref: ScriptWordRef;
  text: string;
  start: number;
  sourceMid: number;
  seek: number | null;
  end: number | null;
  mark?: ScriptMark;
  lowConfidence: boolean;
  hallucination: boolean;
  locked: boolean;
  muted: boolean;
  /** A cut preview or text-free seam: shown, never seeked or addressed. */
  cut: boolean;
};

type DraftTurn = {
  trackId: string;
  speaker: string;
  startSec: number | null;
  words: DraftWord[];
};

type CutawayWord = EditBoundaryView["cutaway_word_ids"][number];

function cutawayRef(word: CutawayWord): ScriptWordRef {
  return {
    trackId: word.track_id,
    sourceId: word.source_id,
    wordIndex: word.word_index,
  };
}

function crossesCutawayEdge(
  word: CutawayWord,
  boundary: EditBoundaryView,
): boolean {
  return (
    word.end > boundary.cutaway_source_start &&
    word.start < boundary.cutaway_source_end &&
    (word.start < boundary.cutaway_source_start ||
      word.end > boundary.cutaway_source_end)
  );
}

/** Match source spans as well as indices so a renamed or renumbered word cannot hide a preview. */
function keptEdgeKeys(
  utterances: readonly CombinedUtterance[],
  boundaries: readonly EditBoundaryView[],
): ReadonlySet<string> {
  const candidates = new Set<string>();
  // The candidates' start times, so only a word that could match gets a key.
  const starts = new Set<number>();
  for (const boundary of boundaries) {
    for (const word of boundary.cutaway_word_ids) {
      if (!crossesCutawayEdge(word, boundary)) continue;
      candidates.add(cutWordKey(cutawayRef(word), word.text, word));
      starts.add(word.start);
    }
  }
  const kept = new Set<string>();
  if (candidates.size === 0) return kept;
  for (const utterance of utterances) {
    for (const word of utterance.words ?? []) {
      if (!starts.has(word.start)) continue;
      if (word.word_index == null || wordSeek(word) == null) continue;
      const target = word.timing_target;
      const ref = target
        ? {
            trackId: target.track_id,
            sourceId: target.source_id,
            wordIndex: target.word_index,
          }
        : {
            trackId: utterance.track_id,
            sourceId: utterance.source_id ?? null,
            wordIndex: word.word_index,
          };
      const key = cutWordKey(ref, word.text, word);
      if (candidates.has(key)) kept.add(key);
    }
  }
  return kept;
}

/** The words a boundary took out, as cut words to show at its join. */
function cutWordsOf(
  boundary: EditBoundaryView,
  previews: readonly CutawayWord[],
): DraftWord[] {
  const seconds = Math.max(
    0,
    boundary.cutaway_source_end - boundary.cutaway_source_start,
  );
  const seamOnly = previews.length === 0;
  const words = seamOnly ? boundary.cutaway_word_ids.slice(0, 1) : previews;
  return words.map((word) => ({
    ref: {
      ...cutawayRef(word),
      wordIndex: seamOnly ? null : word.word_index,
    },
    text: seamOnly ? "" : word.text,
    start: seamOnly ? boundary.cutaway_source_start : word.start,
    sourceMid: Number.NaN,
    seek: NO_TIME,
    end: NO_TIME,
    mark: {
      kind: "cut",
      id: boundary.id,
      seconds,
      ...(seamOnly ? { seamOnly: true } : {}),
    },
    lowConfidence: false,
    hallucination: false,
    locked: false,
    muted: false,
    cut: true,
  }));
}

/**
 * The project's transcript as the Script pane's turns. A turn is a run of
 * utterances by one speaker on one track, as the old transcript grouped them.
 * An applied cut leaves its words in the utterances as unmappable ones; they
 * are dropped there and its boundary shows them as cut words where the join
 * falls. Window indices run over every word in
 * order, so the pane's selection and carets address words by one number and
 * `refs` maps them back.
 */
export function buildScriptBase(
  input: Omit<ScriptModelInput, "pending">,
): ScriptBase {
  const grouped = groupConsecutiveSpeakerTurns([...input.utterances]);
  const boundaries = input.boundaries.filter(
    (boundary) => boundary.has_cutaway && boundary.cutaway_word_ids.length > 0,
  );
  const keptEdges = keptEdgeKeys(input.utterances, boundaries);
  const previews = new Map<EditBoundaryView, CutawayWord[]>();
  const shownAtJoin = new Set<string>();
  // The utterance copies dropped below, by project word key, so a caller that
  // names one still finds its cut word at the join.
  const droppedAt: Array<{ ref: ScriptWordRef; cutKey: string }> = [];
  for (const boundary of boundaries) {
    const words = boundary.cutaway_word_ids.filter(
      (word) =>
        !crossesCutawayEdge(word, boundary) ||
        !keptEdges.has(cutWordKey(cutawayRef(word), word.text, word)),
    );
    previews.set(boundary, words);
    for (const word of words) {
      shownAtJoin.add(cutWordKey(cutawayRef(word), word.text));
    }
  }
  const drafts: DraftTurn[] = grouped.map((turn) => {
    const words: DraftWord[] = [];
    for (const utterance of turn.utterances) {
      for (const word of wordsForUtterance(utterance)) {
        const ref = {
          trackId: utterance.track_id,
          sourceId: utterance.source_id ?? null,
          wordIndex: word.word_index ?? null,
        };
        if (word.mappable === false && word.word_index != null) {
          const cutKey = cutWordKey(ref, word.text);
          if (shownAtJoin.has(cutKey)) {
            droppedAt.push({ ref, cutKey });
            continue;
          }
        }
        const mark = markOf(word);
        words.push({
          ref,
          text: word.text,
          start: word.start,
          sourceMid: (word.start + word.end) / 2,
          seek: wordSeek(word),
          end: word.timeline_end ?? NO_TIME,
          ...(mark ? { mark } : {}),
          lowConfidence: isLowConfidenceWord(word),
          hallucination: isSuspectHallucinationWord(word),
          locked: word.audibility_locked === true,
          muted: Boolean(word.ignored || word.suppressed),
          cut: false,
        });
      }
    }
    return {
      trackId: turn.trackId,
      speaker: turn.speaker,
      startSec: turnSeekSec(turn),
      words,
    };
  });

  if (boundaries.length > 0) {
    const placements = placeEditBoundaries(
      drafts.map((turn) => ({
        trackId: turn.trackId,
        words: turn.words.map((w) => ({
          timelineStart: w.seek ?? Number.POSITIVE_INFINITY,
          timelineEnd: w.end ?? Number.POSITIVE_INFINITY,
        })),
      })),
      boundaries,
    );
    // The placements come in order, so each turn is copied once, however many
    // cuts it holds.
    for (let at = 0; at < placements.length; ) {
      const { turnIndex } = placements[at]!;
      const draft = drafts[turnIndex]!;
      const shown: DraftWord[] = [];
      let from = 0;
      for (; placements[at]?.turnIndex === turnIndex; at++) {
        const { boundary, afterWordIndex } = placements[at]!;
        for (; from <= afterWordIndex; from++) shown.push(draft.words[from]!);
        shown.push(...cutWordsOf(boundary, previews.get(boundary) ?? []));
      }
      for (; from < draft.words.length; from++) shown.push(draft.words[from]!);
      draft.words = shown;
    }
  }

  const refs: ScriptWordRef[] = [];
  const times: Array<{ start: number; end: number } | null> = [];
  const cutAt: boolean[] = [];
  const seeks: Array<number | null> = [];
  const starts: number[] = [];
  const recordings = new Map<string, RecordingSlots>();
  const slotsOf = (ref: ScriptWordRef): RecordingSlots => {
    const key = recordingKey(ref);
    let slots = recordings.get(key);
    if (!slots) {
      slots = {
        key,
        first: new Map(),
        last: new Map(),
        repeats: new Map(),
      };
      recordings.set(key, slots);
    }
    return slots;
  };
  // Not held in `recordings`: its string key runs together ids that anchors
  // keep apart (a null and an empty source, a ":" inside an id).
  const anchorers = new Map<
    string,
    Map<string | null, (wordIndex: number) => string>
  >();
  const anchorerOf = ({ trackId, sourceId }: ScriptWordRef) => {
    let bySource = anchorers.get(trackId);
    if (!bySource) {
      bySource = new Map();
      anchorers.set(trackId, bySource);
    }
    let anchorOf = bySource.get(sourceId);
    if (!anchorOf) {
      anchorOf = transcriptWordAnchorsOf(trackId, sourceId);
      bySource.set(sourceId, anchorOf);
    }
    return anchorOf;
  };
  const cutFirst = new Map<string, number>();
  const cutLast = new Map<string, number>();
  const turns: ScriptTurn[] = [];
  let previousEnd: number | null = null;
  const lanes = new Map<string, MarkableWord[]>();

  for (const [turnAt, draft] of drafts.entries()) {
    const words: ScriptWord[] = [];
    let turnStart: number | null = null;
    let turnEnd: number | null = null;
    let slots: RecordingSlots | null = null;
    let slotsFor: ScriptWordRef | null = null;
    let anchorOf: ((wordIndex: number) => string) | null = null;
    for (const word of draft.words) {
      const index = refs.length;
      if (
        !slots ||
        !anchorOf ||
        slotsFor?.trackId !== word.ref.trackId ||
        slotsFor.sourceId !== word.ref.sourceId
      ) {
        slots = slotsOf(word.ref);
        anchorOf = anchorerOf(word.ref);
        slotsFor = word.ref;
      }
      if (!word.cut && Number.isFinite(word.sourceMid)) {
        const lane = lanes.get(draft.trackId);
        const at = { sourceMid: word.sourceMid, index, turn: turnAt };
        if (lane) lane.push(at);
        else lanes.set(draft.trackId, [at]);
      }
      refs.push(word.ref);
      seeks.push(word.seek);
      starts.push(word.start);
      cutAt.push(word.cut);
      times.push(
        word.seek != null && word.end != null
          ? { start: word.seek, end: word.end }
          : null,
      );
      if (word.seek != null) {
        turnStart =
          turnStart == null ? word.seek : Math.min(turnStart, word.seek);
        if (word.end != null) {
          turnEnd = turnEnd == null ? word.end : Math.max(turnEnd, word.end);
        }
      }
      // A word with no index has no project name: key it by where it sits.
      const { wordIndex } = word.ref;
      const base = `${slots.key}${wordIndex ?? `@${index}`}`;
      let repeat = 0;
      if (wordIndex != null) {
        if (slots.first.has(wordIndex)) {
          repeat = (slots.repeats.get(wordIndex) ?? 0) + 1;
          slots.repeats.set(wordIndex, repeat);
          slots.last.set(wordIndex, index);
        } else {
          slots.first.set(wordIndex, index);
        }
        if (word.cut && wordIndex < 0) {
          const cutKey = cutWordKey(word.ref, word.text);
          if (!cutFirst.has(cutKey)) cutFirst.set(cutKey, index);
          cutLast.set(cutKey, index);
        }
      }
      const shown: ScriptWord = {
        index,
        key: repeat === 0 ? base : `${base}~${repeat + 1}`,
        text: word.text,
      };
      if (wordIndex != null && !word.cut) shown.anchor = anchorOf(wordIndex);
      if (word.mark) shown.mark = word.mark;
      if (word.lowConfidence) shown.lowConfidence = true;
      if (word.hallucination) shown.hallucination = true;
      if (word.locked) shown.locked = true;
      if (word.muted) shown.muted = true;
      words.push(shown);
    }
    const startSec = draft.startSec ?? turnStart;
    const pauseBefore =
      previousEnd != null && turnStart != null
        ? Math.max(0, turnStart - previousEnd)
        : undefined;
    turns.push({
      id: `${draft.trackId}:${words[0]?.key ?? turnAt}`,
      speakerId: draft.trackId,
      speaker: input.person(draft.trackId, draft.speaker),
      time: startSec == null ? "" : formatTimeShort(startSec),
      ...(pauseBefore != null ? { pauseBefore } : {}),
      words,
    });
    if (turnEnd != null) previousEnd = turnEnd;
  }

  for (const { ref, cutKey } of droppedAt) {
    const at = cutFirst.get(cutKey);
    if (at === undefined || ref.wordIndex == null) continue;
    const slots = slotsOf(ref);
    slots.first.set(ref.wordIndex, at);
    slots.last.set(ref.wordIndex, cutLast.get(cutKey) ?? at);
  }

  for (const lane of lanes.values())
    lane.sort((a, b) => a.sourceMid - b.sourceMid);

  return {
    lanes,
    turns,
    refs,
    indexOf: (ref, side = "first") => {
      if (ref.wordIndex == null) return undefined;
      const slots = recordings.get(recordingKey(ref));
      const first = slots?.first.get(ref.wordIndex);
      return side === "first"
        ? first
        : (slots?.last.get(ref.wordIndex) ?? first);
    },
    seekSecOf: (index) => seeks[index] ?? NO_TIME,
    timeOf: (index) => times[index] ?? NO_TIME,
    isCut: (index) => cutAt[index] === true,
    starts,
  };
}

function firstAtOrAfter(lane: readonly MarkableWord[], sec: number): number {
  let lo = 0;
  let hi = lane.length;
  while (lo < hi) {
    const at = (lo + hi) >> 1;
    if (lane[at]!.sourceMid < sec) lo = at + 1;
    else hi = at;
  }
  return lo;
}

/**
 * The base with the pending cuts' marks on its words. Copies only the turns a
 * cut touches; every other turn, and all word lookup, is the base's own. Where
 * cuts overlap, the first in the list marks the word.
 */
export function withSuggestions(
  { lanes, ...model }: ScriptBase,
  pending: readonly PendingEditView[],
): ScriptModel {
  const marks = new Map<number, string>();
  const touched = new Set<number>();
  for (const [trackId, edits] of pendingByTrack(pending)) {
    const lane = lanes.get(trackId);
    if (!lane) continue;
    for (const { id, source_start: from, source_end: to } of edits) {
      if (from == null || to == null) continue;
      for (let at = firstAtOrAfter(lane, from); at < lane.length; at++) {
        const word = lane[at]!;
        if (word.sourceMid > to) break;
        if (marks.has(word.index)) continue;
        marks.set(word.index, id);
        touched.add(word.turn);
      }
    }
  }
  if (marks.size === 0) return model;
  const turns = [...model.turns];
  for (const at of touched) {
    const turn = turns[at]!;
    turns[at] = {
      ...turn,
      words: turn.words.map((word) => {
        const id = marks.get(word.index);
        return id === undefined
          ? word
          : { ...word, mark: { kind: "suggested", id } };
      }),
    };
  }
  return { ...model, turns };
}

export function buildScriptModel(input: ScriptModelInput): ScriptModel {
  return withSuggestions(buildScriptBase(input), input.pending);
}

/**
 * What the pane shows for the store's selection. Only a run of words in one
 * track, or a range across tracks, is a Script selection; anything else (a clip,
 * a marker) leaves the pane with nothing selected.
 */
export function scriptSelectionOf(
  model: ScriptModel,
  selection: Selection | null,
): ScriptSelection | null {
  if (selection?.kind === "range") return rangeSelectionOf(model, selection);
  if (selection?.kind !== "transcriptRange") return null;
  const sourceId = selection.sourceId ?? null;
  const anchor = model.indexOf({
    trackId: selection.trackId,
    sourceId,
    wordIndex: selection.startWordIndex,
  });
  const head = model.indexOf(
    {
      trackId: selection.trackId,
      sourceId,
      wordIndex: selection.endWordIndex,
    },
    "last",
  );
  if (anchor === undefined || head === undefined) return null;
  return { kind: "words", anchor, head };
}

/** Whether any word of the model carries this mark: the Script draws the seam or suggestion. */
function modelHasMark(
  model: ScriptModel,
  kind: "cut" | "suggested",
  id: string,
): boolean {
  return model.turns.some((turn) =>
    turn.words.some((w) => w.mark?.kind === kind && w.mark.id === id),
  );
}

/**
 * What the pane shows for the store's selection once the seam and suggestion
 * the Script draws are counted. Words and ranges come first; a selected pending
 * edit is the suggestion with that id; a selected seam is the cut seam with that
 * id. Anything the Script does not
 * draw selects nothing.
 */
export function scriptReviewSelectionOf(
  model: ScriptModel,
  selection: Selection | null,
): ScriptSelection | null {
  const words = scriptSelectionOf(model, selection);
  if (words) return words;
  if (
    selection?.kind === "pending" &&
    modelHasMark(model, "suggested", selection.id)
  ) {
    return { kind: "suggestion", id: selection.id };
  }
  if (selection?.kind === "seam" && modelHasMark(model, "cut", selection.id)) {
    return { kind: "cut", id: selection.id };
  }
  return null;
}

/** How far a word's time may stray from a stored range edge and still lie inside it. */
const RANGE_EDGE_SEC = 1e-3;

/**
 * A stored `range` (what a selection across tracks becomes) as the Script's
 * words: from the first to the last uncut word, on a track the range covers,
 * that lies inside its time.
 */
function rangeSelectionOf(
  model: ScriptModel,
  selection: Extract<Selection, { kind: "range" }>,
): ScriptSelection | null {
  const { intervals, track_ids: tracks } = selection.target;
  const lo = Math.min(...intervals.map((r) => r.start)) - RANGE_EDGE_SEC;
  const hi = Math.max(...intervals.map((r) => r.end)) + RANGE_EDGE_SEC;
  let first: number | undefined;
  let last: number | undefined;
  for (let at = 0; at < model.refs.length; at++) {
    const ref = model.refs[at];
    const time = model.timeOf(at);
    if (!ref || !time || model.isCut(at) || !tracks.includes(ref.trackId))
      continue;
    if (time.start < lo || time.end > hi) continue;
    first ??= at;
    last = at;
  }
  return first === undefined || last === undefined
    ? null
    : { kind: "words", anchor: first, head: last };
}

/** What a settled words selection means for the project. */
export type WordsTarget =
  /** Every selected word is on one track: the store's `transcriptRange`. */
  | {
      kind: "track";
      trackId: string;
      sourceId: string | null;
      startWordIndex: number;
      endWordIndex: number;
    }
  /**
   * The selection crosses tracks, so it covers that time on every track it
   * touches (Caleb, 2026-10-28). `trackIds` are the tracks with a selected word.
   */
  | {
      kind: "time";
      start: number;
      end: number;
      trackIds: readonly string[];
    };

export function wordBefore(model: ScriptModel, before: number): number | null {
  const lane = model.refs[before] ?? model.refs[before - 1];
  for (let at = before - 1; at >= 0; at--) {
    if (model.isCut(at)) continue;
    const ref = model.refs[at];
    if (
      !lane ||
      !ref ||
      ref.wordIndex === null ||
      ref.trackId !== lane.trackId ||
      ref.sourceId !== lane.sourceId
    )
      return null;
    return at;
  }
  return null;
}

/**
 * The project meaning of a words selection, or null when it covers no word the
 * model knows. A time target needs timed words: a selection of cut words only
 * has no time and gives null.
 */
export function wordsTargetOf(
  model: ScriptModel,
  selection: WordsSelection,
): WordsTarget | null {
  const lo = Math.min(selection.anchor, selection.head);
  const hi = Math.max(selection.anchor, selection.head);
  const tracks: string[] = [];
  let first: ScriptWordRef | null = null;
  let last: ScriptWordRef | null = null;
  let sameLane = true;
  let start: number | null = null;
  let end: number | null = null;
  for (let at = lo; at <= hi; at++) {
    const ref = model.refs[at];
    if (!ref) return null;
    // A cut is its own selection: the words it took out are not part of a range.
    if (model.isCut(at)) continue;
    if (!tracks.includes(ref.trackId)) tracks.push(ref.trackId);
    if (first == null) first = ref;
    last = ref;
    if (ref.trackId !== first.trackId || ref.sourceId !== first.sourceId) {
      sameLane = false;
    }
    const time = model.timeOf(at);
    if (time) {
      start = start == null ? time.start : Math.min(start, time.start);
      end = end == null ? time.end : Math.max(end, time.end);
    }
  }
  if (first == null || last == null) return null;
  if (sameLane) {
    const indices = model.refs
      .slice(lo, hi + 1)
      .flatMap((ref, at) =>
        model.isCut(lo + at) || ref.wordIndex == null ? [] : [ref.wordIndex],
      );
    if (indices.length > 0) {
      return {
        kind: "track",
        trackId: first.trackId,
        sourceId: first.sourceId,
        startWordIndex: Math.min(...indices),
        endWordIndex: Math.max(...indices),
      };
    }
  }
  if (start == null || end == null) return null;
  return { kind: "time", start, end, trackIds: tracks };
}
