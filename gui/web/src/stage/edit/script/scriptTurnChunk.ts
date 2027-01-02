import {
  type CutawayWord,
  cutawayRef,
  cutWordKey,
} from "../../../edit/cutWords";
import { transcriptWordAnchorsOf } from "../../../presence/anchors";
import type { PersonData } from "../../../system/personData";
import type {
  ScriptMark,
  ScriptTurn,
  ScriptWord,
} from "../../../system/scriptPieces";
import type { BoundaryPlacement } from "../../../transcript/editBoundaryPlacement";
import {
  isLowConfidenceWord,
  isSuspectHallucinationWord,
} from "../../../transcript/lowConfidence";
import type {
  CombinedUtterance,
  EditBoundaryView,
  TranscriptWordView,
} from "../../../types/project";
import { formatTimeShort } from "../../../utils/time";
import {
  type TranscriptTurn,
  turnSeekSec,
  wordsForUtterance,
} from "../../../utils/transcript";
import type { ScriptWordRef } from "./scriptModel";

export type MarkableWord = { sourceMid: number; index: number; turn: number };
export type LanePoint = { sourceMid: number; localIndex: number };
export type CutEntry = { cutKey: string; localIndex: number };
export type DroppedEntry = { ref: ScriptWordRef; cutKey: string };
export type RecordingRange = { min: number; max: number };
export type AnchorerCache = Map<
  string,
  Map<string | null, (wordIndex: number) => string>
>;

export const DENSE_LIMIT = 65_536;
const NO_TIME = null;

export type RecordingRepeatState = {
  dense: Int32Array;
  sparse: Map<number, number> | null;
};

export type TurnPlacementView = {
  trackId: string;
  turnStart: number;
  wordEnds: readonly number[];
  smallestEnds: number[] | null;
};

export type TurnChunk = {
  readonly utterances: readonly CombinedUtterance[];
  readonly trackId: string;
  readonly speaker: string;
  readonly boundaries: readonly EditBoundaryView[];
  readonly afterWordIndices: readonly number[];
  readonly previews: readonly (readonly CutawayWord[])[];
  readonly turn: ScriptTurn;
  readonly turnStart: number | null;
  readonly turnEnd: number | null;
  readonly prevEndBefore: number | null;
  readonly wordStart: number;
  readonly wordCount: number;
  readonly refs: readonly ScriptWordRef[];
  readonly seeks: readonly (number | null)[];
  readonly ends: readonly (number | null)[];
  readonly starts: readonly number[];
  readonly cutAt: readonly boolean[];
  readonly texts: readonly string[];
  readonly silentCandidates: readonly ScriptWordRef[];
  readonly localLowConfidence: readonly number[];
  readonly cutAwayKeys: readonly string[];
  readonly cutIds: readonly string[];
  readonly lanePoints: readonly LanePoint[];
  readonly placementTurnStart: number;
  readonly placementWordEnds: readonly number[];
  readonly placementSmallestEnds: readonly number[] | null;
  readonly hasUnindexed: boolean;
  readonly unmappableCutKeys: readonly string[];
  readonly hasRepeat: boolean;
  readonly droppedAt: readonly DroppedEntry[];
  readonly cutEntries: readonly CutEntry[];
  readonly recordingRanges: ReadonlyMap<string, RecordingRange>;
  readonly indexedSequence: readonly (string | number | null)[];
};

export type LazyRecordings = Map<
  string,
  {
    dense: Int32Array;
    sparse: Map<number, number> | null;
    last: Map<number, number> | null;
  }
>;

export function recordingKey(ref: ScriptWordRef): string {
  return `${ref.trackId}:${ref.sourceId ?? ""}:`;
}

function wordSeek(word: TranscriptWordView): number | null {
  if (word.mappable === false) return NO_TIME;
  return word.timeline_start ?? NO_TIME;
}

function markOf(word: TranscriptWordView): ScriptMark | undefined {
  if (word.ignored || word.suppressed) return { kind: "muted" };
  return undefined;
}

function smallestFrom(values: readonly number[]): number[] {
  const out = new Array<number>(values.length);
  let min = Number.POSITIVE_INFINITY;
  for (let i = values.length - 1; i >= 0; i -= 1) {
    const v = values[i]!;
    if (v < min) min = v;
    out[i] = min;
  }
  return out;
}

function lastAtOrBefore(smallest: readonly number[], limit: number): number {
  let lo = 0;
  let hi = smallest.length;
  while (lo < hi) {
    const at = (lo + hi) >> 1;
    if (smallest[at]! <= limit) lo = at + 1;
    else hi = at;
  }
  return lo - 1;
}

export function placeBoundariesOnViews(
  views: readonly TurnPlacementView[],
  boundaries: readonly EditBoundaryView[],
): BoundaryPlacement[] {
  if (boundaries.length === 0) return [];
  const turnsOfTrack = new Map<string, number[]>();
  for (let turnIndex = 0; turnIndex < views.length; turnIndex += 1) {
    const trackId = views[turnIndex]!.trackId;
    const own = turnsOfTrack.get(trackId);
    if (own) own.push(turnIndex);
    else turnsOfTrack.set(trackId, [turnIndex]);
  }
  const startsOfTrack = new Map<string, number[]>();
  const startsOf = (trackId: string, own: readonly number[]): number[] => {
    let starts = startsOfTrack.get(trackId);
    if (!starts) {
      const raw = new Array<number>(own.length);
      for (let i = 0; i < own.length; i += 1) {
        raw[i] = views[own[i]!]!.turnStart;
      }
      starts = smallestFrom(raw);
      startsOfTrack.set(trackId, starts);
    }
    return starts;
  };
  const endsOf = (turnIndex: number): readonly number[] => {
    const view = views[turnIndex]!;
    if (!view.smallestEnds) {
      view.smallestEnds = smallestFrom(view.wordEnds);
    }
    return view.smallestEnds;
  };
  const out: BoundaryPlacement[] = [];
  for (const boundary of boundaries) {
    const own = turnsOfTrack.get(boundary.track_id);
    if (!own) continue;
    const join = boundary.timeline_join_sec;
    const at = lastAtOrBefore(startsOf(boundary.track_id, own), join + 1e-3);
    const turnIndex = own[Math.max(at, 0)]!;
    const afterWordIndex = lastAtOrBefore(endsOf(turnIndex), join + 0.05);
    out.push({ boundary, turnIndex, afterWordIndex });
  }
  out.sort(
    (a, b) =>
      a.turnIndex - b.turnIndex ||
      a.afterWordIndex - b.afterWordIndex ||
      a.boundary.timeline_join_sec - b.boundary.timeline_join_sec,
  );
  return out;
}

export function computePlacementView(
  turn: TranscriptTurn,
  shownAtJoin: ReadonlySet<string>,
): TurnPlacementView {
  const hasShown = shownAtJoin.size > 0;
  let turnStart = Number.POSITIVE_INFINITY;
  const wordEnds: number[] = [];
  for (const utterance of turn.utterances) {
    const trackId = utterance.track_id;
    const sourceId = utterance.source_id ?? null;
    for (const word of wordsForUtterance(utterance)) {
      if (hasShown && word.mappable === false && word.word_index != null) {
        const ref: ScriptWordRef = {
          trackId,
          sourceId,
          wordIndex: word.word_index,
        };
        if (shownAtJoin.has(cutWordKey(ref, word.text))) {
          continue;
        }
      }
      const seek = wordSeek(word);
      if (seek !== null && seek < turnStart) {
        turnStart = seek;
      }
      wordEnds.push(word.timeline_end ?? Number.POSITIVE_INFINITY);
    }
  }
  return {
    trackId: turn.trackId,
    turnStart: wordEnds.length === 0 ? Number.NEGATIVE_INFINITY : turnStart,
    wordEnds,
    smallestEnds: null,
  };
}

function nextRepeatCount(
  state: RecordingRepeatState,
  wordIndex: number,
): number {
  if (wordIndex >= 0 && wordIndex < DENSE_LIMIT) {
    let { dense } = state;
    if (wordIndex >= dense.length) {
      let nextLen = dense.length * 2;
      while (nextLen <= wordIndex) nextLen *= 2;
      const grown = new Int32Array(Math.min(nextLen, DENSE_LIMIT));
      grown.set(dense);
      state.dense = grown;
      dense = grown;
    }
    const prev = dense[wordIndex]!;
    dense[wordIndex] = prev + 1;
    return prev;
  }
  const sparse = (state.sparse ??= new Map<number, number>());
  const prev = sparse.get(wordIndex) ?? 0;
  sparse.set(wordIndex, prev + 1);
  return prev;
}

function anchorerFor(
  cache: AnchorerCache,
  trackId: string,
  sourceId: string | null,
): (wordIndex: number) => string {
  let bySource = cache.get(trackId);
  if (!bySource) {
    bySource = new Map();
    cache.set(trackId, bySource);
  }
  let fn = bySource.get(sourceId);
  if (!fn) {
    fn = transcriptWordAnchorsOf(trackId, sourceId);
    bySource.set(sourceId, fn);
  }
  return fn;
}

export function buildTurnChunk(params: {
  turnAt: number;
  groupedTurn: TranscriptTurn;
  speakerData: PersonData;
  wordStart: number;
  prevEndBefore: number | null;
  shownAtJoin: ReadonlySet<string>;
  boundaries: readonly EditBoundaryView[];
  afterWordIndices: readonly number[];
  previews: readonly (readonly CutawayWord[])[];
  anchorers: AnchorerCache;
  repeatStates: Map<string, RecordingRepeatState>;
  placementView: TurnPlacementView | null;
  skipRepeats: boolean;
}): TurnChunk {
  const {
    turnAt,
    groupedTurn,
    speakerData,
    wordStart,
    prevEndBefore,
    shownAtJoin,
    boundaries,
    afterWordIndices,
    previews,
    anchorers,
    repeatStates,
    placementView,
    skipRepeats,
  } = params;
  const hasShown = shownAtJoin.size > 0;
  const hasBoundaries = boundaries.length > 0;

  const words: ScriptWord[] = [];
  const refs: ScriptWordRef[] = [];
  const seeks: (number | null)[] = [];
  const ends: (number | null)[] = [];
  const starts: number[] = [];
  const cutAt: boolean[] = [];
  const texts: string[] = [];
  const silentCandidates: ScriptWordRef[] = [];
  const localLowConfidence: number[] = [];
  const cutAwayKeys: string[] = [];
  const cutIds: string[] = [];
  const lanePoints: LanePoint[] = [];
  const unmappableCutKeys: string[] = [];
  const droppedAt: DroppedEntry[] = [];
  const cutEntries: CutEntry[] = [];
  const recordingRanges = new Map<string, RecordingRange>();
  const indexedSequence: (string | number | null)[] = [];
  const placementEnds: number[] = [];
  let placementTurnStart = Number.POSITIVE_INFINITY;

  let curRecKey = "";
  let curTrackId = "";
  let curSourceId: string | null = null;
  let curAnchorOf: ((wordIndex: number) => string) | null = null;
  let curRepeatState: RecordingRepeatState | null = null;
  let curRange: RecordingRange | null = null;
  let turnStart: number | null = null;
  let turnEnd: number | null = null;
  let hasUnindexed = false;
  let hasRepeat = false;
  let activeWordPos = -1;
  let boundaryCursor = 0;

  const emitWord = (
    ref: ScriptWordRef,
    text: string,
    start: number,
    sourceMid: number,
    seek: number | null,
    end: number | null,
    mark: ScriptMark | undefined,
    lowConfidence: boolean,
    hallucination: boolean,
    locked: boolean,
    muted: boolean,
    cut: boolean,
  ): void => {
    const localIndex = refs.length;
    const index = wordStart + localIndex;
    if (
      curAnchorOf === null ||
      curTrackId !== ref.trackId ||
      curSourceId !== ref.sourceId
    ) {
      curTrackId = ref.trackId;
      curSourceId = ref.sourceId;
      curRecKey = `${curTrackId}:${curSourceId ?? ""}:`;
      curAnchorOf = anchorerFor(anchorers, curTrackId, curSourceId);
      if (!skipRepeats) {
        curRepeatState = repeatStates.get(curRecKey) ?? null;
        if (!curRepeatState) {
          curRepeatState = { dense: new Int32Array(1024), sparse: null };
          repeatStates.set(curRecKey, curRepeatState);
        }
      }
      curRange = recordingRanges.get(curRecKey) ?? null;
    }

    if (!cut && Number.isFinite(sourceMid)) {
      lanePoints.push({ sourceMid, localIndex });
    }
    refs.push(ref);
    seeks.push(seek);
    ends.push(end);
    starts.push(start);
    cutAt.push(cut);
    texts.push(text);
    if (seek != null) {
      turnStart = turnStart == null ? seek : Math.min(turnStart, seek);
      if (end != null) {
        turnEnd = turnEnd == null ? end : Math.max(turnEnd, end);
      }
    }

    const { wordIndex } = ref;
    indexedSequence.push(curRecKey, wordIndex);
    let repeat = 0;
    if (wordIndex != null) {
      if (!curRange) {
        curRange = { min: wordIndex, max: wordIndex };
        recordingRanges.set(curRecKey, curRange);
      } else {
        if (wordIndex < curRange.min) curRange.min = wordIndex;
        if (wordIndex > curRange.max) curRange.max = wordIndex;
      }
      if (!skipRepeats && curRepeatState) {
        repeat = nextRepeatCount(curRepeatState, wordIndex);
        if (repeat > 0) hasRepeat = true;
      }
      if (cut && wordIndex < 0) {
        cutEntries.push({ cutKey: cutWordKey(ref, text), localIndex });
      }
    } else {
      hasUnindexed = true;
    }

    const baseKey = `${curRecKey}${wordIndex ?? `@${index}`}`;
    const shown: ScriptWord = {
      index,
      key: repeat === 0 ? baseKey : `${baseKey}~${repeat + 1}`,
      text,
    };
    if (wordIndex != null && !cut) shown.anchor = curAnchorOf(wordIndex);
    if (mark) {
      shown.mark = mark;
      if (mark.kind === "cut") cutIds.push(mark.id);
    }
    if (lowConfidence) {
      shown.lowConfidence = true;
      if (wordIndex != null) localLowConfidence.push(localIndex);
    }
    if (hallucination) shown.hallucination = true;
    if (locked) shown.locked = true;
    if (muted) shown.muted = true;
    words.push(shown);
  };

  const emitCutawaysForPos = (pos: number): void => {
    while (
      boundaryCursor < afterWordIndices.length &&
      afterWordIndices[boundaryCursor] === pos
    ) {
      const boundary = boundaries[boundaryCursor]!;
      const preview = previews[boundaryCursor]!;
      boundaryCursor += 1;
      const seconds = Math.max(
        0,
        boundary.cutaway_source_end - boundary.cutaway_source_start,
      );
      const seamOnly = preview.length === 0;
      const cutList = seamOnly
        ? boundary.cutaway_word_ids.slice(0, 1)
        : preview;
      for (const cw of cutList) {
        const ref = {
          ...cutawayRef(cw),
          wordIndex: seamOnly ? null : cw.word_index,
        };
        emitWord(
          ref,
          seamOnly ? "" : cw.text,
          seamOnly ? boundary.cutaway_source_start : cw.start,
          Number.NaN,
          NO_TIME,
          NO_TIME,
          {
            kind: "cut",
            id: boundary.id,
            seconds,
            ...(seamOnly ? { seamOnly: true } : {}),
          },
          false,
          false,
          false,
          false,
          true,
        );
      }
    }
  };

  if (hasBoundaries) {
    emitCutawaysForPos(-1);
  }

  for (const utterance of groupedTurn.utterances) {
    const trackId = utterance.track_id;
    const sourceId = utterance.source_id ?? null;
    const hasRealWords = Boolean(utterance.words && utterance.words.length > 0);
    const suppressedOnly = hasRealWords && Boolean(utterance.suppressed_only);
    let prefix: string | null = null;
    for (const word of wordsForUtterance(utterance)) {
      const wordIndex = word.word_index ?? null;
      const ref: ScriptWordRef = { trackId, sourceId, wordIndex };
      if (hasRealWords && wordIndex != null) {
        if (word.mappable === false) {
          prefix ??= `${trackId}:${sourceId ?? ""}:`;
          cutAwayKeys.push(`${prefix}${wordIndex}`);
        }
        if (suppressedOnly) {
          silentCandidates.push(ref);
        }
      }
      if (word.mappable === false && wordIndex != null) {
        const ck = cutWordKey(ref, word.text);
        unmappableCutKeys.push(ck);
        if (hasShown && shownAtJoin.has(ck)) {
          droppedAt.push({ ref, cutKey: ck });
          continue;
        }
      }
      const seek = wordSeek(word);
      const end = word.timeline_end ?? NO_TIME;
      if (!placementView) {
        if (seek !== null && seek < placementTurnStart) {
          placementTurnStart = seek;
        }
        placementEnds.push(end ?? Number.POSITIVE_INFINITY);
      }
      activeWordPos += 1;
      emitWord(
        ref,
        word.text,
        word.start,
        (word.start + word.end) / 2,
        seek,
        end,
        markOf(word),
        isLowConfidenceWord(word),
        isSuspectHallucinationWord(word),
        word.audibility_locked === true,
        Boolean(word.ignored || word.suppressed),
        false,
      );
      if (hasBoundaries) {
        emitCutawaysForPos(activeWordPos);
      }
    }
  }

  const draftStartSec = turnSeekSec(groupedTurn);
  const startSec = draftStartSec ?? turnStart;
  const pauseBefore =
    prevEndBefore != null && turnStart != null
      ? Math.max(0, turnStart - prevEndBefore)
      : undefined;
  const builtTurn: ScriptTurn = {
    id: `${groupedTurn.trackId}:${words[0]?.key ?? turnAt}`,
    speakerId: groupedTurn.trackId,
    speaker: speakerData,
    time: startSec == null ? "" : formatTimeShort(startSec),
    words,
  };
  if (pauseBefore != null) builtTurn.pauseBefore = pauseBefore;

  return {
    utterances: groupedTurn.utterances,
    trackId: groupedTurn.trackId,
    speaker: groupedTurn.speaker,
    boundaries,
    afterWordIndices,
    previews,
    turn: builtTurn,
    turnStart,
    turnEnd,
    prevEndBefore,
    wordStart,
    wordCount: refs.length,
    refs,
    seeks,
    ends,
    starts,
    cutAt,
    texts,
    silentCandidates,
    localLowConfidence,
    cutAwayKeys,
    cutIds,
    lanePoints,
    placementTurnStart: placementView
      ? placementView.turnStart
      : placementEnds.length === 0
        ? Number.NEGATIVE_INFINITY
        : placementTurnStart,
    placementWordEnds: placementView ? placementView.wordEnds : placementEnds,
    placementSmallestEnds: placementView ? placementView.smallestEnds : null,
    hasUnindexed,
    unmappableCutKeys,
    hasRepeat,
    droppedAt,
    cutEntries,
    recordingRanges,
    indexedSequence,
  };
}

export function shiftChunk(
  chunk: TurnChunk,
  newWordStart: number,
  prevEndBefore: number | null,
): TurnChunk {
  const delta = newWordStart - chunk.wordStart;
  const pauseChanged = prevEndBefore !== chunk.prevEndBefore;
  const prevTurn = chunk.turn;
  let nextTurn = prevTurn;
  if (delta !== 0) {
    const words = prevTurn.words.map((w) => ({ ...w, index: w.index + delta }));
    nextTurn = { ...prevTurn, words };
  }
  if (pauseChanged) {
    const pauseBefore =
      prevEndBefore != null && chunk.turnStart != null
        ? Math.max(0, chunk.turnStart - prevEndBefore)
        : undefined;
    if (pauseBefore != null) {
      nextTurn =
        nextTurn === prevTurn
          ? { ...prevTurn, pauseBefore }
          : { ...nextTurn, pauseBefore };
    } else if (nextTurn.pauseBefore !== undefined) {
      const { pauseBefore: _dropped, ...rest } =
        nextTurn === prevTurn ? { ...prevTurn } : nextTurn;
      nextTurn = rest;
    }
  }
  return {
    ...chunk,
    turn: nextTurn,
    prevEndBefore,
    wordStart: newWordStart,
  };
}

function ensureSlot(recordings: LazyRecordings, key: string) {
  let slot = recordings.get(key);
  if (!slot) {
    slot = {
      dense: new Int32Array(1024).fill(-1),
      sparse: null,
      last: null,
    };
    recordings.set(key, slot);
  }
  return slot;
}

function setSlotFirst(
  slot: {
    dense: Int32Array;
    sparse: Map<number, number> | null;
    last: Map<number, number> | null;
  },
  wordIndex: number,
  index: number,
): void {
  if (wordIndex >= 0 && wordIndex < DENSE_LIMIT) {
    if (wordIndex >= slot.dense.length) {
      let nextLen = slot.dense.length * 2;
      while (nextLen <= wordIndex) nextLen *= 2;
      const grown = new Int32Array(Math.min(nextLen, DENSE_LIMIT)).fill(-1);
      grown.set(slot.dense);
      slot.dense = grown;
    }
    if (slot.dense[wordIndex] === -1) {
      slot.dense[wordIndex] = index;
    } else {
      (slot.last ??= new Map()).set(wordIndex, index);
    }
    return;
  }
  const sparse = (slot.sparse ??= new Map<number, number>());
  if (!sparse.has(wordIndex)) {
    sparse.set(wordIndex, index);
  } else {
    (slot.last ??= new Map()).set(wordIndex, index);
  }
}

export function buildLazyRecordings(
  chunks: readonly TurnChunk[],
): LazyRecordings {
  const recordings: LazyRecordings = new Map();
  let cutFirst: Map<string, number> | null = null;
  let cutLast: Map<string, number> | null = null;

  for (let c = 0; c < chunks.length; c += 1) {
    const chunk = chunks[c]!;
    const { refs, wordStart } = chunk;
    let curKey = "";
    let curTrack = "";
    let curSource: string | null = null;
    let curSlot: ReturnType<typeof ensureSlot> | null = null;
    for (let i = 0; i < refs.length; i += 1) {
      const ref = refs[i]!;
      const wi = ref.wordIndex;
      if (wi == null) continue;
      if (
        curSlot === null ||
        curTrack !== ref.trackId ||
        curSource !== ref.sourceId
      ) {
        curTrack = ref.trackId;
        curSource = ref.sourceId;
        curKey = `${curTrack}:${curSource ?? ""}:`;
        curSlot = ensureSlot(recordings, curKey);
      }
      setSlotFirst(curSlot, wi, wordStart + i);
    }
    if (chunk.cutEntries.length > 0) {
      cutFirst ??= new Map();
      cutLast ??= new Map();
      for (const entry of chunk.cutEntries) {
        const at = wordStart + entry.localIndex;
        if (!cutFirst.has(entry.cutKey)) cutFirst.set(entry.cutKey, at);
        cutLast.set(entry.cutKey, at);
      }
    }
  }

  for (let c = 0; c < chunks.length; c += 1) {
    const chunk = chunks[c]!;
    if (chunk.droppedAt.length === 0) continue;
    for (const { ref, cutKey } of chunk.droppedAt) {
      const at = cutFirst?.get(cutKey);
      if (at === undefined || ref.wordIndex == null) continue;
      const slot = ensureSlot(recordings, recordingKey(ref));
      if (ref.wordIndex >= 0 && ref.wordIndex < DENSE_LIMIT) {
        if (ref.wordIndex >= slot.dense.length) {
          let nextLen = slot.dense.length * 2;
          while (nextLen <= ref.wordIndex) nextLen *= 2;
          const grown = new Int32Array(Math.min(nextLen, DENSE_LIMIT)).fill(-1);
          grown.set(slot.dense);
          slot.dense = grown;
        }
        slot.dense[ref.wordIndex] = at;
      } else {
        (slot.sparse ??= new Map()).set(ref.wordIndex, at);
      }
      (slot.last ??= new Map()).set(ref.wordIndex, cutLast?.get(cutKey) ?? at);
    }
  }

  return recordings;
}
