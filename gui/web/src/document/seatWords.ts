/**
 * Transcript words arrive once, as facts per recording; this seats them on their rows.
 * The server side is `gui/transcript_words.py`. A position in `facts` is its `word_index`
 * and null is a hole. Anything unexpected throws: never guess a transcript.
 */
import type { CombinedUtterance, TranscriptWordView } from "../types/project";

/** Full fact: text, start, end, confidence, flag bits. */
export type WordFact = [string, number, number, number | null, number];
export type ReadingFact = [string, number, number];
/** timelineStart, sourceStart, sourceEnd, scale. Sorted by sourceStart. */
export type Span = [number, number, number, number];
export type Clock =
  | { kind: "clips"; played: Span[] | null; main: Span[] | null }
  | { kind: "fixed"; times: ([number, number] | null)[] };
type RecordingMeta = {
  track_id: string;
  source_id: string | null;
  rev: string;
  clock: Clock;
};
export type Recording<F> = RecordingMeta & { facts: (F | null)[] };
/** recording, first word_index, count. */
export type Run = [number, number, number];
export type TranscriptWords = { runs: Run[][] } & (
  | { detail: "full"; recordings: Recording<WordFact>[] }
  | { detail: "reading"; recordings: Recording<ReadingFact>[] }
);
export type WireRow = Omit<CombinedUtterance, "words">;
export type WordsSplice = {
  index: number;
  delete: number;
  insert: (WordFact | null)[];
};
export type WordsOp = {
  type: "words";
  section: "words";
  parent: null;
  runs: Run[][];
  recordings: (RecordingMeta &
    (
      | { facts: (WordFact | null)[] }
      | { base_rev: string; splices: WordsSplice[] }
    ))[];
};
export type HeldFacts = ReadonlyMap<string, readonly (WordFact | null)[]>;

const UNSURE = 1;
const SUPPRESSED = 2;
const IGNORED = 4;
const SUSPECT_HALLUCINATION = 8;
const AUDIBILITY_LOCKED = 16;
const ZERO_LENGTH_PAD = 0.001;
const EPS = 1e-9;

function fail(what: string): never {
  throw new Error(`Invalid transcript words: ${what}`);
}

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value))
    return fail("not an object");
  return value as Record<string, unknown>;
}

function list(value: unknown, length?: number): unknown[] {
  if (!Array.isArray(value)) return fail("not a list");
  if (length !== undefined && value.length !== length) fail("list length");
  return value;
}

function num(value: unknown): number {
  if (typeof value !== "number" || !Number.isFinite(value))
    return fail("not a number");
  return value;
}

function count(value: unknown): number {
  const n = num(value);
  if (!Number.isSafeInteger(n) || n < 0) fail("not a count");
  return n;
}

function text(value: unknown): string {
  if (typeof value !== "string") return fail("not a string");
  return value;
}

function spans(value: unknown): Span[] | null {
  if (value === null) return null;
  return list(value).map((item) => list(item, 4).map(num) as Span);
}

function clock(value: unknown, length: number): Clock {
  const raw = record(value);
  if (raw.kind === "clips")
    return { kind: "clips", played: spans(raw.played), main: spans(raw.main) };
  if (raw.kind !== "fixed") return fail("clock kind");
  return {
    kind: "fixed",
    times: list(raw.times, length).map((time) =>
      time === null ? null : (list(time, 2).map(num) as [number, number]),
    ),
  };
}

function wordFact(value: unknown): WordFact {
  const [word, start, end, confidence, flags] = list(value, 5);
  return [
    text(word),
    num(start),
    num(end),
    confidence === null ? null : num(confidence),
    count(flags),
  ];
}

function readingFact(value: unknown): ReadingFact {
  const [word, start, end] = list(value, 3);
  return [text(word), num(start), num(end)];
}

function recording<F>(
  value: unknown,
  fact: (value: unknown) => F,
): Recording<F> {
  const raw = record(value);
  const facts = list(raw.facts).map((item) =>
    item === null ? null : fact(item),
  );
  return {
    track_id: text(raw.track_id),
    source_id: raw.source_id === null ? null : text(raw.source_id),
    rev: text(raw.rev),
    clock: clock(raw.clock, facts.length),
    facts,
  };
}

/** The `words` of a wire transcript. A row that already holds words throws. */
export function parseTranscriptWords(transcript: unknown): TranscriptWords {
  const wire = record(transcript);
  for (const row of list(wire.utterances))
    if ("words" in record(row)) fail("a wire row holds words");
  const words = record(wire.words);
  const runs = list(words.runs).map((row) =>
    list(row).map((run) => list(run, 3).map(count) as Run),
  );
  if (words.detail === "full")
    return {
      detail: "full",
      runs,
      recordings: list(words.recordings).map((r) => recording(r, wordFact)),
    };
  if (words.detail !== "reading") return fail("detail");
  return {
    detail: "reading",
    runs,
    recordings: list(words.recordings).map((r) => recording(r, readingFact)),
  };
}

function spliced(
  base: readonly (WordFact | null)[],
  splices: WordsSplice[],
): (WordFact | null)[] {
  const out: (WordFact | null)[] = [];
  let cursor = 0;
  for (const edit of splices) {
    if (edit.index < cursor || edit.index + edit.delete > base.length)
      fail("splice range");
    for (let i = cursor; i < edit.index; i++) out.push(base[i] ?? null);
    for (const fact of edit.insert) out.push(fact);
    cursor = edit.index + edit.delete;
  }
  for (let i = cursor; i < base.length; i++) out.push(base[i] ?? null);
  return out;
}

/** The words after `op`, from the facts held by `rev`. */
export function applyWordsOp(held: HeldFacts, op: WordsOp): TranscriptWords {
  return {
    detail: "full",
    runs: op.runs,
    recordings: op.recordings.map((delta) => {
      const { track_id, source_id, rev, clock: next } = delta;
      let facts: (WordFact | null)[];
      if ("facts" in delta) facts = delta.facts;
      else {
        const base = held.get(delta.base_rev) ?? fail("unknown base_rev");
        facts = spliced(base, delta.splices);
      }
      return { track_id, source_id, rev, clock: next, facts };
    }),
  };
}

/** Spans by source start with the running maximum of their ends, so overlaps are safe. */
type SpanIndex = { spans: Span[]; reach: number[] } | null;

function indexed(found: Span[] | null): SpanIndex {
  if (!found) return null;
  let most = -Infinity;
  return {
    spans: found,
    reach: found.map((s) => (most = Math.max(most, s[2]))),
  };
}

/** How many leading items are at or below `limit`, for a rising list. */
function upTo(
  length: number,
  at: (i: number) => number,
  limit: number,
): number {
  let low = 0;
  let high = length;
  while (low < high) {
    const mid = (low + high) >> 1;
    if (at(mid) <= limit) low = mid + 1;
    else high = mid;
  }
  return low;
}

function candidates(
  index: Exclude<SpanIndex, null>,
  low: number,
  high: number,
): Span[] {
  const { spans: all, reach } = index;
  return all.slice(
    upTo(all.length, (i) => reach[i] as number, low - EPS),
    upTo(all.length, (i) => (all[i] as Span)[1], high + EPS),
  );
}

type Times = [number, number] | null;

/** First start and last end of the timeline pieces that play `[start, end)`. */
function spanTimes(index: SpanIndex, start: number, end: number): Times {
  if (end <= start) return null;
  if (!index) return [start, end];
  let first = Infinity;
  let last = -Infinity;
  for (const [at, from, to, scale] of candidates(index, start, end)) {
    const low = start >= from ? start : from;
    const high = end <= to ? end : to;
    if (high > low + EPS) {
      const placed = at + (low - from) * scale;
      first = Math.min(first, placed);
      last = Math.max(last, placed + (high - low) * scale);
    }
  }
  return first === Infinity ? null : [first, last];
}

function plays(index: SpanIndex, second: number): boolean {
  if (!index) return true;
  return candidates(index, second, second).some(
    ([, from, to]) => from - EPS <= second && second < to + EPS,
  );
}

/** Port of `SessionTimeline._map_word_spans`. */
function wordTimes(index: SpanIndex, start: number, end: number): Times {
  const to = end > start ? end : start + ZERO_LENGTH_PAD;
  const times = spanTimes(index, start, to);
  if (!times && end <= start && plays(index, start))
    return spanTimes(index, start - ZERO_LENGTH_PAD, start);
  return times;
}

function timer(
  held: Clock,
): (index: number, start: number, end: number) => Times {
  if (held.kind === "fixed") return (index) => held.times[index] ?? null;
  const played = indexed(held.played);
  const main = held.main ? indexed(held.main) : undefined;
  // The main line first (`LaneRecording.map_words`), else every place that plays.
  return (_, start, end) =>
    (main === undefined ? null : wordTimes(main, start, end)) ??
    wordTimes(played, start, end);
}

/** Rows with their `words`, as the host's own view lists them. */
export function seatWords(
  rows: WireRow[],
  words: TranscriptWords,
): CombinedUtterance[] {
  if (words.runs.length !== rows.length) fail("runs length");
  const recordings: (Recording<WordFact> | Recording<ReadingFact>)[] =
    words.recordings;
  const timers = recordings.map((r) => timer(r.clock));
  return rows.map((row, position) => {
    const listed: TranscriptWordView[] = [];
    for (const [slot, first, length] of words.runs[position] ?? []) {
      const held = recordings[slot] ?? fail("unknown recording");
      const time = timers[slot] ?? fail("unknown recording");
      for (let index = first; index < first + length; index++) {
        const fact = held.facts[index] ?? fail("a run names a hole");
        const [word, start, end] = fact;
        const at = time(index, start, end);
        const shown = {
          text: word,
          start,
          end,
          timeline_start: at ? at[0] : null,
          timeline_end: at ? at[1] : null,
          mappable: at !== null,
          word_index: index,
        };
        if (words.detail === "reading") {
          listed.push({ ...shown, ignored: false });
          continue;
        }
        const [, , , confidence, flags] = fact as WordFact;
        listed.push({
          ...shown,
          timing_target: {
            track_id: held.track_id,
            source_id: held.source_id,
            word_index: index,
          },
          confidence,
          unsure: (flags & UNSURE) !== 0,
          suppressed: (flags & SUPPRESSED) !== 0,
          ignored: (flags & IGNORED) !== 0,
          suspect_hallucination: (flags & SUSPECT_HALLUCINATION) !== 0,
          audibility_locked: (flags & AUDIBILITY_LOCKED) !== 0,
        });
      }
    }
    return { ...row, words: listed };
  });
}
