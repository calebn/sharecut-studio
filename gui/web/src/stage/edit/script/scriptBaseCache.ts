import { cutawayRef, cutWordKey, goneCutWords } from "../../../edit/cutWords";
import type { PersonData } from "../../../system/personData";
import type { ScriptTurn } from "../../../system/scriptPieces";
import type {
  CombinedUtterance,
  EditBoundaryView,
} from "../../../types/project";
import { groupConsecutiveSpeakerTurns } from "../../../utils/transcript";
import {
  assembleLanes,
  copyInto,
  hasRangeOverlap,
  matchPreviousChunks,
  patchArraysFromDirty,
  planTurnBoundaries,
  sameIndexedSequence,
  samePreviewsList,
  sameRefs,
} from "./scriptBaseReuse";
import type { ScriptBase, ScriptWordRef } from "./scriptModel";
import { registerTurnMarks } from "./scriptModelIndex";
import {
  type AnchorerCache,
  buildLazyRecordings,
  buildTurnChunk,
  DENSE_LIMIT,
  type LazyRecordings,
  type MarkableWord,
  type RecordingRepeatState,
  recordingKey,
  shiftChunk,
  type TurnChunk,
} from "./scriptTurnChunk";

export type HostExtras = {
  readonly texts: readonly string[];
  readonly silent: ReadonlySet<number>;
  readonly unsure: readonly number[];
  readonly cutAway: ReadonlySet<string>;
  readonly hasWords: boolean;
};

type ScriptBaseSnapshot = {
  readonly chunks: readonly TurnChunk[];
  readonly activeBoundaries: readonly EditBoundaryView[];
  readonly shownAtJoin: ReadonlySet<string>;
  readonly hasAnyRepeat: boolean;
  readonly lanes: ReadonlyMap<string, readonly MarkableWord[]>;
  readonly refs: readonly ScriptWordRef[];
  readonly seeks: readonly (number | null)[];
  readonly ends: readonly (number | null)[];
  readonly starts: readonly number[];
  readonly cutAt: readonly boolean[];
  readonly totalWords: number;
  readonly hostExtras: HostExtras;
};

const snapshotsByBase = new WeakMap<ScriptBase, ScriptBaseSnapshot>();
const EMPTY_MARK_IDS: ReadonlySet<string> = new Set();
const NO_TIME = null;

export function getHostExtras(base: ScriptBase): HostExtras | undefined {
  return snapshotsByBase.get(base)?.hostExtras;
}

/**
 * Build a `ScriptBase` along with cached `HostExtras`, reusing unchanged turns
 * and untouched track lanes when `previous` was produced by this builder.
 */
export function buildScriptBaseCached(
  input: {
    utterances: readonly CombinedUtterance[];
    boundaries: readonly EditBoundaryView[];
    person: (trackId: string, speaker: string) => PersonData;
  },
  previous?: ScriptBase,
): ScriptBase {
  const prevSnapshot = previous ? snapshotsByBase.get(previous) : undefined;
  const grouped = groupConsecutiveSpeakerTurns(
    input.utterances as CombinedUtterance[],
  );
  const activeBoundaries = input.boundaries.filter(
    (boundary) => boundary.has_cutaway && boundary.cutaway_word_ids.length > 0,
  );
  const previewsMap =
    activeBoundaries.length > 0
      ? goneCutWords(input.utterances, activeBoundaries)
      : null;
  const shownAtJoin = new Set<string>();
  if (previewsMap) {
    for (const words of previewsMap.values()) {
      for (const word of words) {
        shownAtJoin.add(cutWordKey(cutawayRef(word), word.text));
      }
    }
  }

  const personCache = new Map<string, Map<string, PersonData>>();
  const resolvePerson = (trackId: string, speaker: string): PersonData => {
    let bySpeaker = personCache.get(trackId);
    if (!bySpeaker) {
      bySpeaker = new Map();
      personCache.set(trackId, bySpeaker);
    }
    let pd = bySpeaker.get(speaker);
    if (!pd) {
      pd = input.person(trackId, speaker);
      bySpeaker.set(speaker, pd);
    }
    return pd;
  };

  const { matchedPrev, allUtterancesMatched, sameBoundariesAndShown } =
    prevSnapshot
      ? matchPreviousChunks(
          grouped,
          prevSnapshot.chunks,
          prevSnapshot.activeBoundaries,
          prevSnapshot.shownAtJoin,
          activeBoundaries,
          shownAtJoin,
          resolvePerson,
        )
      : {
          matchedPrev: new Array<TurnChunk | null>(grouped.length).fill(null),
          allUtterancesMatched: false,
          sameBoundariesAndShown: false,
        };

  const { turnBoundaries, turnAfterIndices, turnPreviews, placementViews } =
    planTurnBoundaries({
      grouped,
      activeBoundaries,
      previewsMap,
      shownAtJoin,
      prevChunks: prevSnapshot?.chunks,
      matchedPrev,
      allUtterancesMatched,
      sameBoundariesAndShown,
    });

  const canReuse: boolean[] = new Array(grouped.length).fill(false);
  const canIncremental = prevSnapshot !== undefined && grouped.length > 0;
  if (canIncremental) {
    for (let t = 0; t < grouped.length; t += 1) {
      const matched = matchedPrev[t];
      if (
        matched &&
        sameRefs(matched.boundaries, turnBoundaries[t]!) &&
        sameRefs(matched.afterWordIndices, turnAfterIndices[t]!) &&
        samePreviewsList(matched.previews, turnPreviews[t]!)
      ) {
        canReuse[t] = true;
      }
    }
  }

  const anchorers: AnchorerCache = new Map();
  const repeatStates = new Map<string, RecordingRepeatState>();

  const buildChunks = (
    forceFullRepeat: boolean,
  ): {
    chunks: TurnChunk[];
    dirtyIndices: Set<number>;
    allStartsMatch: boolean;
    inheritedRepeat: boolean;
  } => {
    const chunks = new Array<TurnChunk>(grouped.length);
    const dirtyIndices = new Set<number>();
    const rebuiltIndices = new Set<number>();
    let allStartsMatch =
      !forceFullRepeat &&
      prevSnapshot !== undefined &&
      grouped.length === prevSnapshot.chunks.length;
    let wordStart = 0;
    let previousEnd: number | null = null;

    for (let t = 0; t < grouped.length; t += 1) {
      const prevChunk =
        !forceFullRepeat && canReuse[t] ? matchedPrev[t]! : null;
      const canShift =
        prevChunk !== null &&
        !(wordStart !== prevChunk.wordStart && prevChunk.hasUnindexed) &&
        !(prevChunk.wordCount === 0 && prevSnapshot?.chunks[t] !== prevChunk);
      if (canShift) {
        const chunk: TurnChunk =
          wordStart === prevChunk.wordStart &&
          previousEnd === prevChunk.prevEndBefore
            ? prevChunk
            : shiftChunk(prevChunk, wordStart, previousEnd);
        if (allStartsMatch) {
          const posOld = prevSnapshot!.chunks[t]!;
          if (
            wordStart !== posOld.wordStart ||
            chunk.wordCount !== posOld.wordCount
          ) {
            allStartsMatch = false;
          } else if (chunk !== posOld) {
            dirtyIndices.add(t);
          }
        }
        chunks[t] = chunk;
        wordStart += chunk.wordCount;
        if (chunk.turnEnd != null) previousEnd = chunk.turnEnd;
      } else {
        const gt = grouped[t]!;
        const built = buildTurnChunk({
          turnAt: t,
          groupedTurn: gt,
          speakerData: resolvePerson(gt.trackId, gt.speaker),
          wordStart,
          prevEndBefore: previousEnd,
          shownAtJoin,
          boundaries: turnBoundaries[t]!,
          afterWordIndices: turnAfterIndices[t]!,
          previews: turnPreviews[t]!,
          anchorers,
          repeatStates,
          placementView: placementViews[t] ?? null,
          skipRepeats: false,
        });
        chunks[t] = built;
        dirtyIndices.add(t);
        rebuiltIndices.add(t);
        if (allStartsMatch) {
          const posOld = prevSnapshot!.chunks[t]!;
          if (
            built.wordStart !== posOld.wordStart ||
            built.wordCount !== posOld.wordCount
          ) {
            allStartsMatch = false;
          }
        }
        wordStart += built.wordCount;
        if (built.turnEnd != null) previousEnd = built.turnEnd;
      }
    }

    let inheritedRepeat = false;
    if (!forceFullRepeat && canIncremental && prevSnapshot) {
      let allSequencesMatch = chunks.length === prevSnapshot.chunks.length;
      if (allSequencesMatch) {
        for (let t = 0; t < chunks.length; t += 1) {
          const ch = chunks[t]!;
          const posOld = prevSnapshot.chunks[t]!;
          if (rebuiltIndices.has(t)) {
            if (!sameIndexedSequence(ch, posOld)) {
              allSequencesMatch = false;
              break;
            }
          } else if (matchedPrev[t] !== posOld) {
            allSequencesMatch = false;
            break;
          }
        }
      }

      if (prevSnapshot.hasAnyRepeat) {
        if (!allSequencesMatch) {
          repeatStates.clear();
          return buildChunks(true);
        }
        inheritedRepeat = true;
        for (const idx of rebuiltIndices) {
          const dc = chunks[idx]!;
          const posOld = prevSnapshot.chunks[idx]!;
          let firstKeyChanged = false;
          for (let wi = 0; wi < dc.turn.words.length; wi += 1) {
            const oldKey = posOld.turn.words[wi]?.key;
            const curWord = dc.turn.words[wi];
            if (oldKey !== undefined && curWord && curWord.key !== oldKey) {
              (curWord as { key: string }).key = oldKey;
              if (wi === 0) firstKeyChanged = true;
            }
          }
          if (firstKeyChanged && dc.turn.words.length > 0) {
            chunks[idx] = {
              ...dc,
              turn: {
                ...dc.turn,
                id: `${dc.trackId}:${dc.turn.words[0]!.key}`,
              },
            };
          }
        }
      } else if (rebuiltIndices.size > 0) {
        let needFullRepeatCheck = false;
        for (const idx of rebuiltIndices) {
          const dc = chunks[idx]!;
          if (dc.hasRepeat) {
            needFullRepeatCheck = true;
            break;
          }
          if (
            !allSequencesMatch &&
            hasRangeOverlap(dc, chunks, rebuiltIndices)
          ) {
            needFullRepeatCheck = true;
            break;
          }
        }
        if (needFullRepeatCheck) {
          repeatStates.clear();
          return buildChunks(true);
        }
      }
    }

    return { chunks, dirtyIndices, allStartsMatch, inheritedRepeat };
  };

  const { chunks, dirtyIndices, allStartsMatch, inheritedRepeat } = buildChunks(
    !canIncremental,
  );

  let totalWords = 0;
  let hasAnyRepeat = inheritedRepeat;
  const turns = new Array<ScriptTurn>(chunks.length);
  const cutIds = new Set<string>();
  const cutAway = new Set<string>();
  for (let t = 0; t < chunks.length; t += 1) {
    const ch = chunks[t]!;
    totalWords += ch.wordCount;
    turns[t] = ch.turn;
    if (
      ch.hasRepeat ||
      (prevSnapshot?.hasAnyRepeat && ch === prevSnapshot.chunks[t])
    ) {
      hasAnyRepeat = true;
    }
    for (const id of ch.cutIds) cutIds.add(id);
    for (const ck of ch.cutAwayKeys) cutAway.add(ck);
  }

  let refs: ScriptWordRef[];
  let seeks: (number | null)[];
  let ends: (number | null)[];
  let starts: number[];
  let cutAt: boolean[];
  let texts: string[];

  if (
    allStartsMatch &&
    prevSnapshot &&
    totalWords === prevSnapshot.totalWords
  ) {
    ({ refs, seeks, ends, starts, cutAt, texts } = patchArraysFromDirty(
      {
        refs: prevSnapshot.refs,
        seeks: prevSnapshot.seeks,
        ends: prevSnapshot.ends,
        starts: prevSnapshot.starts,
        cutAt: prevSnapshot.cutAt,
        texts: prevSnapshot.hostExtras.texts,
      },
      chunks,
      dirtyIndices,
      totalWords,
    ));
  } else {
    refs = new Array<ScriptWordRef>(totalWords);
    seeks = new Array<number | null>(totalWords);
    ends = new Array<number | null>(totalWords);
    starts = new Array<number>(totalWords);
    cutAt = new Array<boolean>(totalWords);
    texts = new Array<string>(totalWords);
    for (let t = 0; t < chunks.length; t += 1) {
      const ch = chunks[t]!;
      const off = ch.wordStart;
      copyInto(refs, off, ch.refs);
      copyInto(seeks, off, ch.seeks);
      copyInto(ends, off, ch.ends);
      copyInto(starts, off, ch.starts);
      copyInto(cutAt, off, ch.cutAt);
      copyInto(texts, off, ch.texts);
    }
  }

  const lanes = assembleLanes(
    chunks,
    prevSnapshot?.chunks,
    prevSnapshot?.lanes,
  );
  registerTurnMarks(turns, cutIds, EMPTY_MARK_IDS);

  let lazyRecordings: LazyRecordings | null = null;
  const indexOf = (
    ref: ScriptWordRef,
    side: "first" | "last" = "first",
  ): number | undefined => {
    if (ref.wordIndex == null) return undefined;
    lazyRecordings ??= buildLazyRecordings(chunks);
    const slot = lazyRecordings.get(recordingKey(ref));
    if (!slot) return undefined;
    const wi = ref.wordIndex;
    let first: number | undefined;
    if (wi >= 0 && wi < DENSE_LIMIT) {
      const val = wi < slot.dense.length ? slot.dense[wi]! : -1;
      first = val >= 0 ? val : undefined;
    } else {
      first = slot.sparse?.get(wi);
    }
    return side === "first" ? first : (slot.last?.get(wi) ?? first);
  };

  const silent = new Set<number>();
  for (let t = 0; t < chunks.length; t += 1) {
    const cands = chunks[t]!.silentCandidates;
    for (let i = 0; i < cands.length; i += 1) {
      const idx = indexOf(cands[i]!);
      if (idx !== undefined) silent.add(idx);
    }
  }

  const unsure: number[] = [];
  const hasCutAway = cutAway.size > 0;
  for (let t = 0; t < chunks.length; t += 1) {
    const ch = chunks[t]!;
    if (ch.localLowConfidence.length === 0) continue;
    const off = ch.wordStart;
    for (const localIdx of ch.localLowConfidence) {
      const wordIndex = off + localIdx;
      if (silent.has(wordIndex)) continue;
      const ref = refs[wordIndex];
      if (
        ref?.wordIndex != null &&
        (!hasCutAway || !cutAway.has(`${recordingKey(ref)}${ref.wordIndex}`))
      ) {
        unsure.push(wordIndex);
      }
    }
  }

  const base: ScriptBase = {
    lanes,
    turns,
    refs,
    indexOf,
    seekSecOf: (index) => seeks[index] ?? NO_TIME,
    timeOf: (index) => {
      const s = seeks[index];
      const e = ends[index];
      return s != null && e != null ? { start: s, end: e } : NO_TIME;
    },
    isCut: (index) => cutAt[index] === true,
    starts,
  };

  snapshotsByBase.set(base, {
    chunks,
    activeBoundaries,
    shownAtJoin,
    hasAnyRepeat,
    lanes,
    refs,
    seeks,
    ends,
    starts,
    cutAt,
    totalWords,
    hostExtras: { texts, silent, unsure, cutAway, hasWords: totalWords > 0 },
  });

  return base;
}
