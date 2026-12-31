import { type ShownRow, settlingBarsOf } from "../../document/shownTranscript";
import type { GuestEmpty } from "../../stages/guest/guestLogic";
import type { ScriptTurn, ScriptWord } from "../../system/scriptPieces";
import type {
  CombinedUtterance,
  TranscriptWordView,
} from "../../types/project";
import { formatTimeShort } from "../../utils/time";
import {
  INSTANT_WORD_SEC,
  isWordActive,
  wordSeekSec,
} from "../../utils/transcript";
import type { ScriptModel, ScriptWordRef } from "../edit/script/scriptModel";
import { wordKey } from "../edit/script/scriptModel";

export type TurnSpan = {
  trackId: string;
  sourceId: string | null;
  start: number;
  end: number;
};

export type GuestScriptModel = {
  turns: ScriptTurn[];
  /** Where each turn sits in its recording, in source seconds; a cut does not move it. */
  spans: TurnSpan[];
  /** Where a tap seeks; null for a held word, whose time is not known yet. */
  wordStarts: (number | null)[];
  words: TranscriptWordView[];
  refs: ScriptWordRef[];
  times: ({ start: number; end: number } | null)[];
  empty: GuestEmpty;
};

type Heard = {
  start: number | null;
  word: TranscriptWordView;
  at: number;
};

function heardWords(utterance: CombinedUtterance): Heard[] {
  const words = utterance.words;
  if (!words?.length) return [];
  const out: Heard[] = [];
  for (let at = 0; at < words.length; at += 1) {
    const word = words[at]!;
    const start = wordSeekSec(word);
    if (word.suppressed || word.ignored || start === null) continue;
    out.push({ start, word, at });
  }
  out.sort((a, b) => (a.start ?? 0) - (b.start ?? 0));
  return out;
}

type Entry = {
  utterance: CombinedUtterance;
  heard: Heard[];
  /** Characters of each word a waiting row will show; its words are not known yet. */
  settling?: number[];
  /** Where the row sits in reading order, and what its time label says. */
  first: number;
  /** When the row stops being heard, for the pause before the next turn. */
  until: number;
};

function entryOf(row: ShownRow): Entry | null {
  const { utterance } = row;
  const rowStart = utterance.timeline_start ?? 0;
  const rowEnd = utterance.timeline_end ?? rowStart;
  if (row.kind === "live") {
    const heard = heardWords(utterance);
    const first = heard[0];
    if (!first) return null;
    let until = first.word.timeline_end ?? first.word.timeline_start ?? 0;
    for (let i = 1; i < heard.length; i += 1) {
      const { word } = heard[i]!;
      const t = word.timeline_end ?? word.timeline_start ?? 0;
      if (t > until) until = t;
    }
    return {
      utterance,
      heard,
      first: first.start ?? 0,
      until,
    };
  }
  if (row.kind === "held") {
    const heard = (utterance.words ?? []).map((word, at) => ({
      start: null,
      word,
      at,
    }));
    return {
      utterance,
      heard,
      first: rowStart + row.lead,
      until: rowEnd,
    };
  }
  // The struck words are not drawn, so they are not counted.
  const settling = settlingBarsOf(utterance);
  return settling.length === 0
    ? null
    : { utterance, heard: [], settling, first: rowStart, until: rowEnd };
}

export function guestScriptOf(rows: readonly ShownRow[]): GuestScriptModel {
  let unplaced = false;
  let anyCut = false;
  const spoken: Entry[] = [];
  for (const row of rows) {
    if (row.kind === "live") {
      for (const word of row.utterance.words ?? []) {
        const isCut =
          word.suppressed || word.ignored || word.mappable === false;
        if (isCut) {
          anyCut = true;
        } else if (!unplaced && wordSeekSec(word) === null) {
          unplaced = true;
        }
      }
    }
    const entry = entryOf(row);
    if (entry) spoken.push(entry);
  }
  spoken.sort((a, b) => a.first - b.first);
  const colors = new Map<string, number>();
  const turns: ScriptTurn[] = [];
  const spans: TurnSpan[] = [];
  const turnIds = new Set<string>();
  const wordKeys = new Map<string, number>();
  const wordStarts: (number | null)[] = [];
  const words: TranscriptWordView[] = [];
  const refs: ScriptWordRef[] = [];
  const times: GuestScriptModel["times"] = [];
  let heardUntil: number | null = null;
  for (const { utterance, heard, settling, first, until } of spoken) {
    const speaker = utterance.speaker;
    let colorIndex = colors.get(speaker);
    if (colorIndex === undefined) {
      colorIndex = colors.size;
      colors.set(speaker, colorIndex);
    }
    const lane = `${utterance.track_id}:${utterance.source_id ?? ""}`;
    const scriptWords: ScriptWord[] = heard.map((item) => {
      const index = wordStarts.length;
      wordStarts.push(item.start);
      words.push(item.word);
      refs.push({
        trackId: utterance.track_id,
        sourceId: utterance.source_id ?? null,
        wordIndex: item.word.word_index ?? null,
      });
      times.push(
        item.start === null || item.word.timeline_end == null
          ? null
          : { start: item.start, end: item.word.timeline_end },
      );
      const base = `${lane}:${item.word.word_index ?? `@${item.at}`}`;
      const repeat = wordKeys.get(base) ?? 0;
      wordKeys.set(base, repeat + 1);
      return {
        index,
        key: repeat === 0 ? base : `${base}#${repeat + 1}`,
        text: item.word.text,
      };
    });
    const base = `${lane}:${utterance.start}`;
    let id = base;
    for (let n = 2; turnIds.has(id); n += 1) id = `${base}#${n}`;
    turnIds.add(id);
    spans.push({
      trackId: utterance.track_id,
      sourceId: utterance.source_id ?? null,
      start: utterance.start,
      end: utterance.end,
    });
    turns.push({
      id,
      speakerId: speaker,
      speaker: { name: speaker, colorIndex },
      time: formatTimeShort(first),
      pauseBefore:
        heardUntil === null ? undefined : Math.max(0, first - heardUntil),
      words: scriptWords,
      ...(settling ? { settling } : {}),
    });
    heardUntil = Math.max(heardUntil ?? 0, until);
  }
  const empty: GuestEmpty =
    rows.length === 0
      ? "none"
      : unplaced
        ? "unplaced"
        : anyCut
          ? "cut"
          : "untimed";
  return { turns, spans, wordStarts, words, refs, times, empty };
}

/**
 * A held word keeps the word_index it had before the edit, and a cut renumbers
 * the words after it, so a selection touching one would name other words once
 * the detail lands. Such a gesture is dropped.
 */
export function touchesHeld(
  g: GuestScriptModel,
  { anchor, head }: { anchor: number; head: number },
): boolean {
  const lo = Math.min(anchor, head);
  const hi = Math.max(anchor, head);
  for (let at = lo; at <= hi; at++) {
    if (g.refs[at] && g.wordStarts[at] === null) return true;
  }
  return false;
}

type ActiveWordEntry = {
  index: number;
  start: number;
  end: number;
  word: TranscriptWordView;
};

type ActiveWordIndex = {
  entries: ActiveWordEntry[];
  reach: number[];
};

const activeWordIndexes = new WeakMap<
  readonly TranscriptWordView[],
  ActiveWordIndex
>();

function activeWordIndexOf(
  words: readonly TranscriptWordView[],
): ActiveWordIndex {
  const cached = activeWordIndexes.get(words);
  if (cached) return cached;
  const entries: ActiveWordEntry[] = [];
  let sorted = true;
  for (let index = 0; index < words.length; index++) {
    const word = words[index]!;
    if (word.mappable === false || word.timeline_start == null) continue;
    const rawStart = word.timeline_start;
    const rawEnd = word.timeline_end ?? rawStart;
    if (Number.isNaN(rawStart) || Number.isNaN(rawEnd)) continue;
    // Pad zero-length word bounds slightly so floating-point subtraction cannot skip
    // a boundary word; isWordActive verifies the exact threshold on candidates.
    const start =
      rawEnd <= rawStart ? rawStart - INSTANT_WORD_SEC - 1e-9 : rawStart;
    const end =
      rawEnd <= rawStart ? rawStart + INSTANT_WORD_SEC + 1e-9 : rawEnd;
    const prev = entries[entries.length - 1];
    if (
      sorted &&
      prev !== undefined &&
      !(prev.start < start || (prev.start === start && prev.index <= index))
    ) {
      sorted = false;
    }
    entries.push({ index, start, end, word });
  }
  if (!sorted) {
    entries.sort((a, b) => a.start - b.start || a.index - b.index);
  }
  const reach = new Array<number>(entries.length);
  let latest = Number.NEGATIVE_INFINITY;
  for (let i = 0; i < entries.length; i++) {
    latest = Math.max(latest, entries[i]!.end);
    reach[i] = latest;
  }
  const built = { entries, reach };
  activeWordIndexes.set(words, built);
  return built;
}

export function playingWordsAt(
  words: readonly TranscriptWordView[],
  seconds: number,
): number[] {
  if (Number.isNaN(seconds) || words.length === 0) return [];
  const { entries, reach } = activeWordIndexOf(words);
  let lo = 0;
  let hi = entries.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (entries[mid]!.start <= seconds) lo = mid + 1;
    else hi = mid;
  }
  const playing: number[] = [];
  for (
    let at = lo - 1;
    at >= 0 && (reach[at] ?? Number.NEGATIVE_INFINITY) > seconds;
    at--
  ) {
    const entry = entries[at]!;
    if (isWordActive(entry.word, seconds)) playing.push(entry.index);
  }
  playing.sort((a, b) => a - b);
  return playing;
}

/** The pane's selection model over the guest's heard words: nothing is cut here. */
export function guestScriptModelOf(g: GuestScriptModel): ScriptModel {
  const first = new Map<string, number>();
  const last = new Map<string, number>();
  g.refs.forEach((ref, index) => {
    if (ref.wordIndex === null) return;
    const key = wordKey(ref);
    if (!first.has(key)) first.set(key, index);
    last.set(key, index);
  });
  return {
    turns: g.turns,
    refs: g.refs,
    indexOf: (ref, side = "first") =>
      ref.wordIndex === null
        ? undefined
        : (side === "first" ? first : last).get(wordKey(ref)),
    seekSecOf: (index) => g.wordStarts[index] ?? null,
    timeOf: (index) => g.times[index] ?? null,
    isCut: () => false,
    starts: g.words.map((word) => word.start),
  };
}
