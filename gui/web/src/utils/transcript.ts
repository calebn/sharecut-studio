import {
  presenceAnchor,
  transcriptWordPresenceAnchor,
} from "../presence/anchors";
import type {
  CombinedUtterance,
  ProjectView,
  TimelineSpan,
  TranscriptWordView,
} from "../types/project";
import { memoByRef } from "./memoByRef";
import {
  getLaneWordIndex,
  laneWordsInOrder,
  visitFirstWordsInRange,
} from "./transcriptWordIndex";

/** First indexed word on a track among these utterances, in transcript order. */
export function findTranscriptWordIn(
  utterances: readonly CombinedUtterance[],
  trackId: string,
  wordIndex: number,
  sourceId?: string | null,
): TranscriptWordView | null {
  if (Number.isNaN(wordIndex)) return null;
  const lane = getLaneWordIndex(utterances, trackId, sourceId);
  return lane ? (lane.firstByIndex.get(wordIndex) ?? null) : null;
}

/** First indexed word on a track, in transcript order. For display; the #650 guard text goes through `transcriptSpanText`, which rejects disagreeing duplicates. */
export function findTranscriptWord(
  project: ProjectView | null,
  trackId: string,
  wordIndex: number,
  sourceId?: string | null,
): TranscriptWordView | null {
  return findTranscriptWordIn(
    project?.transcript?.utterances ?? [],
    trackId,
    wordIndex,
    sourceId,
  );
}

/** Indexed words on `trackId` with `lo <= word_index <= hi`, in transcript order (duplicates included). */
function* trackWordsInRange(
  project: Pick<ProjectView, "transcript"> | null,
  trackId: string,
  lo: number,
  hi: number,
  sourceId?: string | null,
): Generator<{ index: number; word: TranscriptWordView }> {
  const entries = laneWordsInOrder(
    project?.transcript?.utterances,
    trackId,
    sourceId,
  );
  for (let i = 0; i < entries.length; i += 1) {
    const entry = entries[i]!;
    if (entry.index < lo || entry.index > hi) {
      continue;
    }
    yield entry;
  }
}

/** `findTranscriptWord` for every index from `lo` to `hi`, in one pass that ends once all are found. */
export function findTranscriptWords(
  project: Pick<ProjectView, "transcript"> | null,
  trackId: string,
  lo: number,
  hi: number,
  sourceId?: string | null,
): ReadonlyMap<number, TranscriptWordView> {
  const found = new Map<number, TranscriptWordView>();
  const lane = getLaneWordIndex(
    project?.transcript?.utterances,
    trackId,
    sourceId,
  );
  if (!lane) return found;
  visitFirstWordsInRange(lane, lo, hi, (index, word) => {
    found.set(index, word);
  });
  return found;
}

/**
 * Record `text` for `index` once: the one duplicate-index rule shared by
 * `transcriptWordRange` and `collectWordTexts` (#650). Returns false when a
 * second loaded listing of the index disagrees with the first; the first
 * listing is kept in `texts` either way — a caller that wants a disagreement
 * to read as unverifiable (`collectWordTexts`) overwrites it with `null`
 * itself.
 */
function addIndexedText(
  texts: Map<number, string | null>,
  index: number,
  text: string,
): boolean {
  const seen = texts.get(index);
  if (seen === undefined) {
    texts.set(index, text);
    return true;
  }
  return seen === text;
}

/** Texts space-joined in ascending `word_index` order. */
function joinIndexedTexts(texts: Map<number, string>): string {
  return [...texts.entries()]
    .sort(([a], [b]) => a - b)
    .map(([, text]) => text)
    .join(" ");
}

/**
 * Inclusive indexed range on a track; uses mapped times when present, and no word
 * that was cut out. `text`
 * lists each `word_index` once, in index order. It is a clipboard/presence
 * copy, not a guard, so a duplicate that disagrees keeps its first listing.
 */
export function transcriptWordRange(
  project: Pick<ProjectView, "transcript"> | null,
  trackId: string,
  startWordIndex: number,
  endWordIndex: number,
  options?: { boundsOnly?: false; sourceId?: string | null },
): { start: number; end: number; text: string } | null;
export function transcriptWordRange(
  project: Pick<ProjectView, "transcript"> | null,
  trackId: string,
  startWordIndex: number,
  endWordIndex: number,
  options: { boundsOnly: true; sourceId?: string | null },
): { start: number; end: number } | null;
export function transcriptWordRange(
  project: Pick<ProjectView, "transcript"> | null,
  trackId: string,
  startWordIndex: number,
  endWordIndex: number,
  options?: { boundsOnly?: boolean; sourceId?: string | null },
): { start: number; end: number; text?: string } | null {
  const lo = Math.min(startWordIndex, endWordIndex);
  const hi = Math.max(startWordIndex, endWordIndex);
  let start = Number.POSITIVE_INFINITY;
  let end = Number.NEGATIVE_INFINITY;
  const texts: Map<number, string> | null = options?.boundsOnly
    ? null
    : new Map();
  for (const { index, word } of trackWordsInRange(
    project,
    trackId,
    lo,
    hi,
    options?.sourceId,
  )) {
    if (texts) {
      addIndexedText(texts, index, word.text);
    }
    // The seconds of a word that was cut out are the recording's, not the show's.
    if (word.mappable === false) continue;
    start = Math.min(start, word.timeline_start ?? word.start);
    end = Math.max(end, word.timeline_end ?? word.end);
  }
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) {
    return null;
  }
  return texts ? { start, end, text: joinIndexedTexts(texts) } : { start, end };
}

/**
 * Where the words of an index range play, in the order they are heard. More than
 * one stretch when other words of the recording play between them: Script keeps
 * the recorded order, so words next to each other there can be minutes apart
 * once a part was moved.
 */
export function transcriptWordStretches(
  project: Pick<ProjectView, "transcript"> | null,
  trackId: string,
  startWordIndex: number,
  endWordIndex: number,
  sourceId?: string | null,
): { start: number; end: number }[] {
  const lo = Math.min(startWordIndex, endWordIndex);
  const hi = Math.max(startWordIndex, endWordIndex);
  const hull = transcriptWordRange(project, trackId, lo, hi, {
    boundsOnly: true,
    sourceId,
  });
  if (!hull) return [];
  const heard = [
    ...trackWordsInRange(
      project,
      trackId,
      Number.NEGATIVE_INFINITY,
      Number.POSITIVE_INFINITY,
      sourceId,
    ),
  ]
    .filter(({ word }) => word.mappable !== false)
    .map(({ index, word }) => ({
      chosen: index >= lo && index <= hi,
      start: word.timeline_start ?? word.start,
      end: word.timeline_end ?? word.end,
    }))
    .filter(({ start }) => start >= hull.start && start <= hull.end)
    .sort((a, b) => a.start - b.start);
  const stretches: { start: number; end: number }[] = [];
  let apart = true;
  for (const { chosen, start, end } of heard) {
    const last = stretches.at(-1);
    if (!chosen) apart = true;
    else if (last && !apart) last.end = Math.max(last.end, end);
    else stretches.push({ start, end });
    if (chosen) apart = false;
  }
  return stretches;
}

/** Snapshot of loaded word text by `word_index` on one track (#650). A disagreeing duplicate listing maps to `null`; a `word_index` not in the snapshot is simply absent. */
export type TrackWordTexts = ReadonlyMap<number, string | null>;

/** True when `startWordIndex..endWordIndex` is a valid ascending integer word-index range. */
function isWordSpan(startWordIndex: number, endWordIndex: number): boolean {
  return (
    Number.isInteger(startWordIndex) &&
    Number.isInteger(endWordIndex) &&
    endWordIndex >= startWordIndex
  );
}

/**
 * Text for every loaded `word_index` on `trackId` within `[lo, hi]` (#650).
 * A word listed under two utterances (one straddling an utterance boundary)
 * maps once: the mapper emits both listings from the same per-track word
 * view, so their text is identical. If two loaded listings still disagree,
 * the index is unverifiable and maps to `null` rather than guessing which
 * listing is current.
 */
function collectWordTexts(
  project: ProjectView | null,
  trackId: string,
  lo: number,
  hi: number,
  sourceId?: string | null,
): Map<number, string | null> {
  const texts = new Map<number, string | null>();
  const lane = getLaneWordIndex(
    project?.transcript?.utterances,
    trackId,
    sourceId,
  );
  if (!lane) return texts;
  visitFirstWordsInRange(lane, lo, hi, (index, word) => {
    texts.set(index, word.text);
  });
  if (lane.conflictingIndices.size > 0) {
    for (const idx of lane.conflictingIndices) {
      if (texts.has(idx)) {
        texts.set(idx, null);
      }
    }
  }
  return texts;
}

/** Every loaded word on `trackId`, keyed by `word_index` (#650). Covers the full range loaded in `project`, not one span. */
export function trackWordTexts(
  project: ProjectView | null,
  trackId: string,
  sourceId?: string | null,
): TrackWordTexts {
  return collectWordTexts(
    project,
    trackId,
    Number.NEGATIVE_INFINITY,
    Number.POSITIVE_INFINITY,
    sourceId,
  );
}

/**
 * Space-joined text of an inclusive word-index range read from a
 * `TrackWordTexts` snapshot, or null unless every index in the range is
 * present and unambiguous (#650 stale-correction guard). O(span) — callers on
 * a hot path (e.g. every keystroke) should build `texts` once and reuse it.
 */
export function spanTextFromIndex(
  texts: TrackWordTexts,
  startWordIndex: number,
  endWordIndex: number,
): string | null {
  if (!isWordSpan(startWordIndex, endWordIndex)) {
    return null;
  }
  const parts: string[] = [];
  for (let index = startWordIndex; index <= endWordIndex; index++) {
    const text = texts.get(index);
    if (text == null) {
      return null;
    }
    parts.push(text);
  }
  return parts.join(" ");
}

/**
 * Space-joined text of an inclusive word-index range on a track, or null unless
 * every index in the range is in this snapshot (#650 stale-correction guard).
 * See `collectWordTexts` for the duplicate-index rule.
 */
export function transcriptSpanText(
  project: ProjectView | null,
  trackId: string,
  startWordIndex: number,
  endWordIndex: number,
  sourceId?: string | null,
): string | null {
  if (!isWordSpan(startWordIndex, endWordIndex)) {
    return null;
  }
  return spanTextFromIndex(
    collectWordTexts(project, trackId, startWordIndex, endWordIndex, sourceId),
    startWordIndex,
    endWordIndex,
  );
}

/** Timeline intervals for a mapped utterance; empty when cut away / unmapped. */
export function utteranceTimelineSpans(u: CombinedUtterance): TimelineSpan[] {
  if (!isMappedUtterance(u)) {
    return [];
  }
  if (u.timeline_spans && u.timeline_spans.length > 0) {
    return u.timeline_spans;
  }
  if (u.timeline_start != null && u.timeline_end != null) {
    return [{ start: u.timeline_start, end: u.timeline_end }];
  }
  return [];
}

/**
 * Where the row is read. A row that also plays in a copied part, such as a teaser,
 * has spans outside `timeline_start` and `timeline_end`.
 */
export function utteranceTimelineStart(u: CombinedUtterance): number | null {
  const spans = utteranceTimelineSpans(u);
  return spans.length ? (u.timeline_start ?? spans[0]!.start) : null;
}

export function utteranceTimelineEnd(u: CombinedUtterance): number | null {
  const spans = utteranceTimelineSpans(u);
  return spans.length ? (u.timeline_end ?? spans.at(-1)!.end) : null;
}

/** True when playhead lies in any surviving timeline span (half-open). */
export function isUtteranceActive(
  u: CombinedUtterance,
  playheadSec: number,
): boolean {
  for (const span of utteranceTimelineSpans(u)) {
    if (playheadSec >= span.start && playheadSec < span.end) {
      return true;
    }
  }
  return false;
}

/** Seek target for a click, or null when the utterance is cut away. */
export function utteranceSeekSec(u: CombinedUtterance): number | null {
  return utteranceTimelineStart(u);
}

/** Timeline seek for a word, or null when cut away / unmapped. */
export function wordSeekSec(w: TranscriptWordView): number | null {
  if (w.mappable === false) {
    return null;
  }
  return w.timeline_start ?? null;
}

/** How far from its start a zero-length word still counts as active (s). */
export const INSTANT_WORD_SEC = 0.05;

/** True when playhead lies in this word's timeline span (half-open). */
export function isWordActive(
  w: TranscriptWordView,
  playheadSec: number,
): boolean {
  if (w.mappable === false || w.timeline_start == null) {
    return false;
  }
  const end = w.timeline_end ?? w.timeline_start;
  if (end <= w.timeline_start) {
    return Math.abs(playheadSec - w.timeline_start) < INSTANT_WORD_SEC;
  }
  return playheadSec >= w.timeline_start && playheadSec < end;
}

/** Whether `u` maps onto the current timeline (not cut away). */
export function isMappedUtterance(u: CombinedUtterance): boolean {
  return u.mappable !== false;
}

export function selectUnmappedUtterances(
  utterances: CombinedUtterance[],
): CombinedUtterance[] {
  return utterances.filter((u) => !isMappedUtterance(u));
}

/** Display turn: consecutive same-speaker (same track) utterances. */
export interface TranscriptTurn {
  speaker: string;
  trackId: string;
  utterances: CombinedUtterance[];
  /** Flat list indices covered by this turn. */
  startIndex: number;
  endIndex: number;
}

/** First mapped seek time in a turn (block start), or null. */
export function turnSeekSec(turn: TranscriptTurn): number | null {
  for (const u of turn.utterances) {
    const seek = utteranceSeekSec(u);
    if (seek != null) {
      return seek;
    }
  }
  return null;
}

/**
 * Group consecutive same-speaker / same-track rows into turns for denser
 * transcript display. Does not change the saved combined transcript.
 */
export function groupConsecutiveSpeakerTurns(
  utterances: CombinedUtterance[],
): TranscriptTurn[] {
  const turns: TranscriptTurn[] = [];
  for (const [i, u] of utterances.entries()) {
    const prev = turns[turns.length - 1];
    if (prev && prev.speaker === u.speaker && prev.trackId === u.track_id) {
      prev.utterances.push(u);
      prev.endIndex = i;
      continue;
    }
    turns.push({
      speaker: u.speaker,
      trackId: u.track_id,
      utterances: [u],
      startIndex: i,
      endIndex: i,
    });
  }
  return turns;
}

/** Words to render for an utterance; one synthetic token when timings are missing. */
export function wordsForUtterance(u: CombinedUtterance): TranscriptWordView[] {
  if (u.words && u.words.length > 0) {
    return u.words;
  }
  // Fallback when ProjectView lacks word timings: one synthetic token.
  return [
    {
      text: u.text,
      start: u.start,
      end: u.end,
      timeline_start: u.timeline_start,
      timeline_end: u.timeline_end,
      mappable: u.mappable,
    },
  ];
}

/**
 * Stable identity for a turn (React key + virtualizer measurement key).
 * Filter-independent: does not use the flat `startIndex`, which shifts when
 * utterances are unmapped or **Show cut away** toggles.
 */
export function turnKey(turn: TranscriptTurn): string {
  const lead = turn.utterances[0];
  if (!lead) {
    return `${turn.trackId}:empty`;
  }
  return `${turn.trackId}:${lead.start}:${lead.words?.[0]?.word_index ?? lead.end}`;
}

/** Turn containing flat utterance index `i` (binary search on start/end), or -1. */
export function findTurnIndexForUtterance(
  turns: TranscriptTurn[],
  i: number,
): number {
  if (i < 0) {
    return -1;
  }
  let lo = 0;
  let hi = turns.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const turn = turns[mid]!;
    if (i < turn.startIndex) {
      hi = mid - 1;
    } else if (i > turn.endIndex) {
      lo = mid + 1;
    } else {
      return mid;
    }
  }
  return -1;
}

/** Presence anchor for a rendered transcript word (word id, else turn-local position). */
export function transcriptWordAnchor(
  turnIndex: number,
  trackId: string,
  sourceId: string | null,
  wordIndex: number | undefined,
  flatWordIndex: number,
): string {
  return wordIndex != null
    ? transcriptWordPresenceAnchor(trackId, sourceId, wordIndex)
    : presenceAnchor("transcript", "turn", turnIndex, "w", flatWordIndex);
}

const anchorTurnIndexOf = memoByRef(buildAnchorTurnIndex);

function buildAnchorTurnIndex(turns: TranscriptTurn[]): Map<string, number> {
  const index = new Map<string, number>();
  const add = (anchor: string, turnIndex: number) => {
    // Truncated (96-char) anchors can collide; first turn wins, like the DOM.
    if (!index.has(anchor)) {
      index.set(anchor, turnIndex);
    }
  };
  turns.forEach((turn, turnIndex) => {
    add(presenceAnchor("transcript", "turn", turnIndex), turnIndex);
    let flatWordIndex = 0;
    for (const u of turn.utterances) {
      for (const w of wordsForUtterance(u)) {
        add(
          transcriptWordAnchor(
            turnIndex,
            u.track_id,
            u.source_id ?? null,
            w.word_index,
            flatWordIndex,
          ),
          turnIndex,
        );
        flatWordIndex += 1;
      }
    }
  });
  return index;
}

/**
 * Turn that renders presence `anchor`, or -1. Matches whole anchor strings
 * built by the same helpers as the DOM (no parsing), cached per `turns` array.
 */
export function transcriptAnchorTurnIndex(
  turns: TranscriptTurn[],
  anchor: string,
): number {
  return anchorTurnIndexOf(turns).get(anchor) ?? -1;
}

/** Index of the utterance covering the playhead, or -1 if none. */
export function findActiveUtteranceIndex(
  utterances: CombinedUtterance[],
  playheadSec: number,
): number {
  for (const [i, u] of utterances.entries()) {
    if (isUtteranceActive(u, playheadSec)) {
      return i;
    }
  }
  return -1;
}

/**
 * Target scrollTop that places the child's vertical center at `anchorRatio` of
 * the viewport (0.5 = middle of the scrollable window).
 */
export function centeredScrollTop(
  rootClientHeight: number,
  rootScrollHeight: number,
  childOffsetTop: number,
  childOffsetHeight: number,
  anchorRatio = 0.5,
): number {
  const childCenter = childOffsetTop + childOffsetHeight / 2;
  const target =
    childCenter - rootClientHeight * Math.min(1, Math.max(0, anchorRatio));
  const maxScroll = Math.max(0, rootScrollHeight - rootClientHeight);
  return Math.min(maxScroll, Math.max(0, target));
}

/**
 * Keep `el` centered (by default) in `root`'s scrollport.
 * Always adjusts when off-center — not only when fully scrolled out of view.
 */
export function scrollChildIntoParent(
  root: HTMLElement,
  el: HTMLElement,
  anchorRatio = 0.5,
): void {
  const rootRect = root.getBoundingClientRect();
  const elRect = el.getBoundingClientRect();
  const childOffsetTop = elRect.top - rootRect.top + root.scrollTop;
  const next = centeredScrollTop(
    root.clientHeight,
    root.scrollHeight,
    childOffsetTop,
    elRect.height,
    anchorRatio,
  );
  if (Math.abs(next - root.scrollTop) >= 1) {
    root.scrollTop = next;
  }
  // Where the list sits in a scrolling panel (a short slot or large text), the word can
  // still be below the panel's fold; this is a no-op while it is already in view.
  el.scrollIntoView?.({ block: "nearest", inline: "nearest" });
}
