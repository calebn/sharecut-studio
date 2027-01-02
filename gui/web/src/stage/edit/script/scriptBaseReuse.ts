import type { CutawayWord } from "../../../edit/cutWords";
import type { PersonData } from "../../../system/personData";
import type {
  CombinedUtterance,
  EditBoundaryView,
} from "../../../types/project";
import type { TranscriptTurn } from "../../../utils/transcript";
import type { ScriptWordRef } from "./scriptModel";
import {
  computePlacementView,
  type MarkableWord,
  placeBoundariesOnViews,
  type TurnChunk,
  type TurnPlacementView,
} from "./scriptTurnChunk";

export function sameStringSet(
  a: ReadonlySet<string>,
  b: ReadonlySet<string>,
): boolean {
  if (a === b) return true;
  if (a.size !== b.size) return false;
  for (const item of a) {
    if (!b.has(item)) return false;
  }
  return true;
}

export function sameRefs<T>(a: readonly T[], b: readonly T[]): boolean {
  if (a === b) return true;
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

export function samePreviewsList(
  a: readonly (readonly CutawayWord[])[],
  b: readonly (readonly CutawayWord[])[],
): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (!sameRefs(a[i]!, b[i]!)) return false;
  }
  return true;
}

export function sameIndexedSequence(a: TurnChunk, b: TurnChunk): boolean {
  const sa = a.indexedSequence;
  const sb = b.indexedSequence;
  if (sa.length !== sb.length) return false;
  for (let i = 0; i < sa.length; i += 1) {
    if (sa[i] !== sb[i]) return false;
  }
  return true;
}

function chunkContainsWord(
  chunk: TurnChunk,
  recKey: string,
  wi: number,
): boolean {
  const seq = chunk.indexedSequence;
  for (let i = 0; i < seq.length; i += 2) {
    if (seq[i] === recKey && seq[i + 1] === wi) return true;
  }
  return false;
}

export function hasRangeOverlap(
  dirty: TurnChunk,
  allChunks: readonly TurnChunk[],
  dirtySet: ReadonlySet<number>,
): boolean {
  if (dirty.hasRepeat) return true;
  const seq = dirty.indexedSequence;
  if (seq.length <= 256) {
    // Check each dirty wordIndex directly and verify exact membership on bounding-box hits
    // so an outlier cutaway word_index doesn't stretch a chunk across unrelated turns.
    for (let s = 0; s < seq.length; s += 2) {
      const recKey = seq[s] as string;
      const wi = seq[s + 1] as number | null;
      if (wi == null) continue;
      for (let i = 0; i < allChunks.length; i += 1) {
        if (dirtySet.has(i)) continue;
        const other = allChunks[i]!;
        const range = other.recordingRanges.get(recKey);
        if (
          range &&
          wi >= range.min &&
          wi <= range.max &&
          chunkContainsWord(other, recKey, wi)
        ) {
          return true;
        }
      }
    }
    return false;
  }
  for (const [recKey, range] of dirty.recordingRanges) {
    for (let i = 0; i < allChunks.length; i += 1) {
      if (dirtySet.has(i)) continue;
      const other = allChunks[i]!.recordingRanges.get(recKey);
      if (other && range.min <= other.max && other.min <= range.max)
        return true;
    }
  }
  return false;
}

export function copyInto<T>(
  target: T[],
  offset: number,
  source: readonly T[],
): void {
  for (let i = 0; i < source.length; i += 1) target[offset + i] = source[i]!;
}

export function patchArraysFromDirty(
  prev: {
    refs: readonly ScriptWordRef[];
    seeks: readonly (number | null)[];
    ends: readonly (number | null)[];
    starts: readonly number[];
    cutAt: readonly boolean[];
    texts: readonly string[];
  },
  chunks: readonly TurnChunk[],
  dirtyIndices: ReadonlySet<number>,
  totalWords: number,
) {
  const refs = prev.refs.slice();
  const seeks = prev.seeks.slice();
  const ends = prev.ends.slice();
  const starts = prev.starts.slice();
  const cutAt = prev.cutAt.slice();
  const texts = prev.texts.slice();
  for (const idx of dirtyIndices) {
    const ch = chunks[idx]!;
    const off = ch.wordStart;
    copyInto(refs, off, ch.refs);
    copyInto(seeks, off, ch.seeks);
    copyInto(ends, off, ch.ends);
    copyInto(starts, off, ch.starts);
    copyInto(cutAt, off, ch.cutAt);
    copyInto(texts, off, ch.texts);
  }
  if (refs.length !== totalWords) {
    refs.length = totalWords;
    seeks.length = totalWords;
    ends.length = totalWords;
    starts.length = totalWords;
    cutAt.length = totalWords;
    texts.length = totalWords;
  }
  return { refs, seeks, ends, starts, cutAt, texts };
}

function candidateMatchesTurn(
  candidate: TurnChunk,
  gt: TranscriptTurn,
  resolvePerson: (trackId: string, speaker: string) => PersonData,
  changedShownKeys: ReadonlySet<string> | null,
): boolean {
  if (
    candidate.trackId !== gt.trackId ||
    candidate.speaker !== gt.speaker ||
    !sameRefs(candidate.utterances, gt.utterances)
  ) {
    return false;
  }
  const pd = resolvePerson(gt.trackId, gt.speaker);
  if (
    candidate.turn.speaker.name !== pd.name ||
    candidate.turn.speaker.colorIndex !== pd.colorIndex
  ) {
    return false;
  }
  if (
    changedShownKeys &&
    changedShownKeys.size > 0 &&
    candidate.unmappableCutKeys.length > 0
  ) {
    for (const ck of candidate.unmappableCutKeys) {
      if (changedShownKeys.has(ck)) return false;
    }
  }
  return true;
}

export function matchPreviousChunks(
  grouped: readonly TranscriptTurn[],
  prevChunks: readonly TurnChunk[],
  prevActiveBoundaries: readonly EditBoundaryView[],
  prevShownAtJoin: ReadonlySet<string>,
  activeBoundaries: readonly EditBoundaryView[],
  shownAtJoin: ReadonlySet<string>,
  resolvePerson: (trackId: string, speaker: string) => PersonData,
) {
  const sameBoundariesAndShown =
    sameRefs(activeBoundaries, prevActiveBoundaries) &&
    sameStringSet(shownAtJoin, prevShownAtJoin);
  let changedShownKeys: Set<string> | null = null;
  if (!sameBoundariesAndShown && prevShownAtJoin.size + shownAtJoin.size > 0) {
    changedShownKeys = new Set<string>();
    for (const key of prevShownAtJoin) {
      if (!shownAtJoin.has(key)) changedShownKeys.add(key);
    }
    for (const key of shownAtJoin) {
      if (!prevShownAtJoin.has(key)) changedShownKeys.add(key);
    }
  }

  const matchedPrev: (TurnChunk | null)[] = new Array(grouped.length).fill(
    null,
  );
  let allUtterancesMatched = grouped.length === prevChunks.length;
  const unmatchedPrev: TurnChunk[] = [];
  const unmatchedTargets: number[] = [];
  const matchedPos = new Set<TurnChunk>();
  const minLen = Math.min(grouped.length, prevChunks.length);

  for (let t = 0; t < minLen; t += 1) {
    const positional = prevChunks[t]!;
    if (
      candidateMatchesTurn(
        positional,
        grouped[t]!,
        resolvePerson,
        changedShownKeys,
      )
    ) {
      matchedPrev[t] = positional;
      matchedPos.add(positional);
    } else {
      allUtterancesMatched = false;
      unmatchedPrev.push(positional);
      unmatchedTargets.push(t);
    }
  }
  for (let t = minLen; t < prevChunks.length; t += 1) {
    unmatchedPrev.push(prevChunks[t]!);
  }
  for (let t = minLen; t < grouped.length; t += 1) {
    unmatchedTargets.push(t);
  }

  if (unmatchedTargets.length > 0 && unmatchedPrev.length > 0) {
    const prevByLead = new Map<CombinedUtterance, TurnChunk[]>();
    for (const chunk of unmatchedPrev) {
      const lead = chunk.utterances[0];
      if (!lead) continue;
      const list = prevByLead.get(lead);
      if (list) list.push(chunk);
      else prevByLead.set(lead, [chunk]);
    }
    for (const t of unmatchedTargets) {
      const gt = grouped[t]!;
      const candidates = gt.utterances[0]
        ? prevByLead.get(gt.utterances[0])
        : undefined;
      if (!candidates) continue;
      for (const c of candidates) {
        if (
          !matchedPos.has(c) &&
          candidateMatchesTurn(c, gt, resolvePerson, changedShownKeys)
        ) {
          matchedPos.add(c);
          matchedPrev[t] = c;
          break;
        }
      }
    }
  }

  return { matchedPrev, allUtterancesMatched, sameBoundariesAndShown };
}

export function planTurnBoundaries(params: {
  grouped: readonly TranscriptTurn[];
  activeBoundaries: readonly EditBoundaryView[];
  previewsMap: Map<EditBoundaryView, CutawayWord[]> | null;
  shownAtJoin: ReadonlySet<string>;
  prevChunks: readonly TurnChunk[] | undefined;
  matchedPrev: readonly (TurnChunk | null)[];
  allUtterancesMatched: boolean;
  sameBoundariesAndShown: boolean;
}) {
  const {
    grouped,
    activeBoundaries,
    previewsMap,
    shownAtJoin,
    prevChunks,
    matchedPrev,
    allUtterancesMatched,
    sameBoundariesAndShown,
  } = params;
  const turnBoundaries: EditBoundaryView[][] = new Array(grouped.length);
  const turnAfterIndices: number[][] = new Array(grouped.length);
  const turnPreviews: (readonly CutawayWord[])[][] = new Array(grouped.length);
  const placementViews: (TurnPlacementView | null)[] = new Array(
    grouped.length,
  ).fill(null);

  if (activeBoundaries.length === 0) {
    for (let t = 0; t < grouped.length; t += 1) {
      turnBoundaries[t] = [];
      turnAfterIndices[t] = [];
      turnPreviews[t] = [];
    }
    return { turnBoundaries, turnAfterIndices, turnPreviews, placementViews };
  }

  let placementsUnchanged = allUtterancesMatched && sameBoundariesAndShown;
  if (
    !placementsUnchanged &&
    sameBoundariesAndShown &&
    prevChunks &&
    grouped.length === prevChunks.length
  ) {
    placementsUnchanged = true;
    for (let t = 0; t < grouped.length; t += 1) {
      if (matchedPrev[t] === prevChunks[t]) continue;
      const pv = computePlacementView(grouped[t]!, shownAtJoin);
      placementViews[t] = pv;
      const oldChunk = prevChunks[t]!;
      if (
        pv.trackId !== oldChunk.trackId ||
        pv.turnStart !== oldChunk.placementTurnStart ||
        !sameRefs(pv.wordEnds, oldChunk.placementWordEnds)
      ) {
        placementsUnchanged = false;
        break;
      }
    }
  }

  if (placementsUnchanged && prevChunks) {
    for (let t = 0; t < grouped.length; t += 1) {
      const prev = prevChunks[t]!;
      turnBoundaries[t] = prev.boundaries as EditBoundaryView[];
      turnAfterIndices[t] = prev.afterWordIndices as number[];
      if (prev.boundaries.length === 0) {
        turnPreviews[t] = prev.previews as (readonly CutawayWord[])[];
      } else {
        let previewsMatch = prev.previews.length === prev.boundaries.length;
        const fresh: (readonly CutawayWord[])[] = new Array(
          prev.boundaries.length,
        );
        for (let b = 0; b < prev.boundaries.length; b += 1) {
          const nextPreview = previewsMap!.get(prev.boundaries[b]!) ?? [];
          fresh[b] = nextPreview;
          if (previewsMatch && !sameRefs(prev.previews[b]!, nextPreview)) {
            previewsMatch = false;
          }
        }
        turnPreviews[t] = previewsMatch
          ? (prev.previews as (readonly CutawayWord[])[])
          : fresh;
      }
    }
    return { turnBoundaries, turnAfterIndices, turnPreviews, placementViews };
  }

  for (let t = 0; t < grouped.length; t += 1) {
    if (placementViews[t] === null) {
      const matched = matchedPrev[t];
      placementViews[t] = matched
        ? {
            trackId: matched.trackId,
            turnStart: matched.placementTurnStart,
            wordEnds: matched.placementWordEnds,
            smallestEnds: matched.placementSmallestEnds
              ? (matched.placementSmallestEnds as number[])
              : null,
          }
        : computePlacementView(grouped[t]!, shownAtJoin);
    }
    turnBoundaries[t] = [];
    turnAfterIndices[t] = [];
    turnPreviews[t] = [];
  }

  const placements = placeBoundariesOnViews(
    placementViews as TurnPlacementView[],
    activeBoundaries,
  );
  for (const p of placements) {
    turnBoundaries[p.turnIndex]!.push(p.boundary);
    turnAfterIndices[p.turnIndex]!.push(p.afterWordIndex);
    turnPreviews[p.turnIndex]!.push(previewsMap!.get(p.boundary) ?? []);
  }
  return { turnBoundaries, turnAfterIndices, turnPreviews, placementViews };
}

export function assembleLanes(
  chunks: readonly TurnChunk[],
  prevChunks: readonly TurnChunk[] | undefined,
  prevLanes: ReadonlyMap<string, readonly MarkableWord[]> | undefined,
): Map<string, MarkableWord[]> {
  const dirtyTracks = new Set<string>();
  const prevTrackSet = new Set<string>();
  if (prevChunks && prevLanes) {
    const trackSeen = new Set<string>();
    for (let t = 0; t < chunks.length; t += 1) {
      const ch = chunks[t]!;
      const prevCh = prevChunks[t];
      trackSeen.add(ch.trackId);
      if (ch !== prevCh) {
        dirtyTracks.add(ch.trackId);
        if (prevCh) dirtyTracks.add(prevCh.trackId);
      }
    }
    for (let t = chunks.length; t < prevChunks.length; t += 1) {
      dirtyTracks.add(prevChunks[t]!.trackId);
    }
    for (const trackId of prevLanes.keys()) {
      prevTrackSet.add(trackId);
      if (!trackSeen.has(trackId)) dirtyTracks.add(trackId);
    }
  }

  const lanes = new Map<string, MarkableWord[]>();
  if (prevLanes) {
    for (const [trackId, prevLane] of prevLanes) {
      if (!dirtyTracks.has(trackId)) {
        lanes.set(trackId, prevLane as MarkableWord[]);
      }
    }
  }
  for (let t = 0; t < chunks.length; t += 1) {
    const ch = chunks[t]!;
    if (
      prevLanes &&
      prevTrackSet.has(ch.trackId) &&
      !dirtyTracks.has(ch.trackId)
    ) {
      continue;
    }
    let lane = lanes.get(ch.trackId);
    if (!lane) {
      lane = [];
      lanes.set(ch.trackId, lane);
    }
    const off = ch.wordStart;
    for (const lp of ch.lanePoints) {
      lane.push({
        sourceMid: lp.sourceMid,
        index: off + lp.localIndex,
        turn: t,
      });
    }
  }
  for (const [trackId, lane] of lanes) {
    if (prevLanes && prevTrackSet.has(trackId) && !dirtyTracks.has(trackId)) {
      continue;
    }
    for (let i = 1; i < lane.length; i += 1) {
      if (lane[i]!.sourceMid < lane[i - 1]!.sourceMid) {
        lane.sort((a, b) => a.sourceMid - b.sourceMid);
        break;
      }
    }
  }
  return lanes;
}
