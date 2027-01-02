/**
 * Transcript words arrive once, as facts per recording; this seats them on their rows.
 * The server side is `services/collaboration/transcript_words.py`.
 * A position in `facts` is its `word_index` and null is a hole. Anything unexpected throws: never guess a transcript.
 */
import type { CombinedUtterance, TranscriptWordView } from "../types/project";
import { sameRow, sameRowHeader } from "./transcriptRowHeader";

/** Full fact: text, start, end, confidence, flag bits. A guest reads null for a host path. */
export type WordFact = [string | null, number, number, number | null, number];
export type ReadingFact = [string | null, number, number];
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
type Fact = WordFact | ReadingFact;
export type WordsSplice = {
  index: number;
  delete: number;
  insert: (Fact | null)[];
};
export type WordsOp = {
  type: "words";
  section: "words";
  parent: null;
  detail: "full" | "reading";
  runs: Run[][];
  recordings: (RecordingMeta &
    (
      | { facts: (Fact | null)[] }
      | { base_rev: string; splices: WordsSplice[] }
    ))[];
};
/** By `rev`, which hashes the facts, so one rev never names both shapes. */
export type HeldFacts = ReadonlyMap<string, readonly (Fact | null)[]>;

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

function wordText(value: unknown): string | null {
  return value === null ? null : text(value);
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
    wordText(word),
    num(start),
    num(end),
    confidence === null ? null : num(confidence),
    count(flags),
  ];
}

function readingFact(value: unknown): ReadingFact {
  const [word, start, end] = list(value, 3);
  return [wordText(word), num(start), num(end)];
}

function factList<F>(
  value: unknown,
  fact: (value: unknown) => F,
): (F | null)[] {
  return list(value).map((item) => (item === null ? null : fact(item)));
}

function recording<F>(
  raw: Record<string, unknown>,
  facts: F[],
): RecordingMeta & { facts: F[] } {
  return {
    track_id: text(raw.track_id),
    source_id: raw.source_id === null ? null : text(raw.source_id),
    rev: text(raw.rev),
    clock: clock(raw.clock, facts.length),
    facts,
  };
}

function recordingList<F>(
  value: unknown,
  fact: (value: unknown) => F,
): Recording<F>[] {
  return list(value).map((item) => {
    const raw = record(item);
    return recording(raw, factList(raw.facts, fact));
  });
}

function runLists(value: unknown): Run[][] {
  return list(value).map((row) =>
    list(row).map((run) => list(run, 3).map(count) as Run),
  );
}

/** The `words` of a wire transcript. A row that already holds words throws. */
export function parseTranscriptWords(transcript: unknown): TranscriptWords {
  const wire = record(transcript);
  for (const row of list(wire.utterances))
    if ("words" in record(row)) fail("a wire row holds words");
  const words = record(wire.words);
  const runs = runLists(words.runs);
  if (words.detail === "full")
    return {
      detail: "full",
      runs,
      recordings: recordingList(words.recordings, wordFact),
    };
  if (words.detail !== "reading") return fail("detail");
  return {
    detail: "reading",
    runs,
    recordings: recordingList(words.recordings, readingFact),
  };
}

function spliced<F>(
  base: readonly (F | null)[],
  splices: unknown,
  fact: (value: unknown) => F,
): (F | null)[] {
  const edits = list(splices);
  if (edits.length === 0) return base as (F | null)[];
  const out: (F | null)[] = [];
  let cursor = 0;
  for (const item of edits) {
    const edit = record(item);
    const index = count(edit.index);
    const end = index + count(edit.delete);
    if (index < cursor || end > base.length) fail("splice range");
    for (let i = cursor; i < index; i++) out.push(base[i] ?? null);
    for (const added of factList(edit.insert, fact)) out.push(added);
    cursor = end;
  }
  for (let i = cursor; i < base.length; i++) out.push(base[i] ?? null);
  return out;
}

function appliedRecordings<F extends Fact>(
  held: HeldFacts,
  value: unknown,
  fact: (value: unknown) => F,
): Recording<F>[] {
  return list(value).map((item) => {
    const raw = record(item);
    if ("facts" in raw) return recording(raw, factList(raw.facts, fact));
    const base = held.get(text(raw.base_rev)) ?? fail("unknown base_rev");
    return recording(raw, spliced(base as (F | null)[], raw.splices, fact));
  });
}

/** The words after `op`, from the facts held by `rev`. A malformed op throws. */
export function applyWordsOp(held: HeldFacts, op: WordsOp): TranscriptWords {
  const wire = record(op);
  const runs = runLists(wire.runs);
  if (wire.detail === "full")
    return {
      detail: "full",
      runs,
      recordings: appliedRecordings(held, wire.recordings, wordFact),
    };
  if (wire.detail !== "reading") return fail("detail");
  return {
    detail: "reading",
    runs,
    recordings: appliedRecordings(held, wire.recordings, readingFact),
  };
}

type SpanIndex = { spans: Span[]; reach: number[] } | null;

function indexed(found: Span[] | null): SpanIndex {
  if (!found) return null;
  let most = -Infinity;
  return {
    spans: found,
    reach: found.map((s) => (most = Math.max(most, s[2]))),
  };
}

function countAtOrBelow(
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
    countAtOrBelow(all.length, (i) => reach[i] as number, low - EPS),
    countAtOrBelow(all.length, (i) => (all[i] as Span)[1], high + EPS),
  );
}

type Times = [number, number] | null;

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
  return (_, start, end) =>
    (main === undefined ? null : wordTimes(main, start, end)) ??
    wordTimes(played, start, end);
}

/** The facts by `rev`, which the next words op splices. */
export function factsByRev(words: TranscriptWords): HeldFacts {
  const recordings: Recording<Fact>[] = words.recordings;
  return new Map(recordings.map((r) => [r.rev, r.facts]));
}

/**
 * A wire transcript as the store holds it: rows with their words and no `words`
 * key. Without one (a shell, or a link that reads no words) the rows stay as sent.
 */
export function seatTranscript(transcript: unknown): {
  transcript: unknown;
  facts: HeldFacts | null;
} {
  if (!transcript || typeof transcript !== "object")
    return { transcript, facts: null };
  const { words: sent, ...rest } = transcript as Record<string, unknown>;
  if (sent === undefined) {
    if (Array.isArray(rest.utterances))
      for (const row of rest.utterances)
        if ("words" in record(row)) fail("a wire row holds words");
    return { transcript, facts: null };
  }
  const words = parseTranscriptWords(transcript);
  return {
    transcript: {
      ...rest,
      utterances: seatWords(rest.utterances as WireRow[], words),
    },
    facts: factsByRev(words),
  };
}

type TimerFn = (index: number, start: number, end: number) => Times;

type SeatedMeta = {
  detail: "full" | "reading";
  runs: readonly Run[];
  recordings: readonly Recording<Fact>[];
};

const seatedMeta = new WeakMap<CombinedUtterance, SeatedMeta>();

export type SeatWordsReuse = {
  previous: readonly CombinedUtterance[];
  keyOf: (utterance: CombinedUtterance) => string;
  headerOrigin?: WeakMap<WireRow, CombinedUtterance>;
};

function sameRunList(a: readonly Run[], b: readonly Run[]): boolean {
  if (a === b) return true;
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    const ar = a[i]!;
    const br = b[i]!;
    if (ar[0] !== br[0] || ar[1] !== br[1] || ar[2] !== br[2]) return false;
  }
  return true;
}

function sameFact(
  a: Fact | null | undefined,
  b: Fact | null | undefined,
): boolean {
  if (a === b) return true;
  if (!a || !b || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

function sameSpanList(a: Span[] | null, b: Span[] | null): boolean {
  if (a === b) return true;
  if (!a || !b || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    const sa = a[i]!;
    const sb = b[i]!;
    if (
      sa[0] !== sb[0] ||
      sa[1] !== sb[1] ||
      sa[2] !== sb[2] ||
      sa[3] !== sb[3]
    ) {
      return false;
    }
  }
  return true;
}

function sameClock(a: Clock, b: Clock): boolean {
  if (a === b) return true;
  if (a.kind !== b.kind) return false;
  if (a.kind === "fixed" && b.kind === "fixed") {
    if (a.times.length !== b.times.length) return false;
    for (let i = 0; i < a.times.length; i += 1) {
      const ta = a.times[i];
      const tb = b.times[i];
      if (ta === tb) continue;
      if (!ta || !tb || ta[0] !== tb[0] || ta[1] !== tb[1]) return false;
    }
    return true;
  }
  if (a.kind === "clips" && b.kind === "clips") {
    return sameSpanList(a.played, b.played) && sameSpanList(a.main, b.main);
  }
  return false;
}

function canReuseSeatedRow(
  prevUtt: CombinedUtterance,
  row: WireRow,
  rowRuns: readonly Run[],
  detail: "full" | "reading",
  recordings: readonly Recording<Fact>[],
  headerOrigin: WeakMap<WireRow, CombinedUtterance> | undefined,
  recClockSame: (prevRec: Recording<Fact>, nextRec: Recording<Fact>) => boolean,
  getTimer: (slot: number) => TimerFn,
): boolean {
  const meta = seatedMeta.get(prevUtt);
  if (
    !meta ||
    meta.detail !== detail ||
    !sameRunList(meta.runs, rowRuns) ||
    (headerOrigin?.get(row) !== prevUtt &&
      !sameRowHeader(prevUtt, row as CombinedUtterance))
  ) {
    return false;
  }
  const prevWords = prevUtt.words;
  if (!prevWords) return false;
  let wordCursor = 0;
  for (let r = 0; r < rowRuns.length; r += 1) {
    const [slot, first, length] = rowRuns[r]!;
    const held = recordings[slot] ?? fail("unknown recording");
    const prevRec = meta.recordings[r];
    if (
      !prevRec ||
      prevRec.track_id !== held.track_id ||
      prevRec.source_id !== held.source_id
    ) {
      return false;
    }
    const factsSame = prevRec.facts === held.facts;
    if (!factsSame) {
      if (first + length > held.facts.length) return false;
      for (let idx = first; idx < first + length; idx += 1) {
        const nextFact = held.facts[idx];
        if (nextFact == null || !sameFact(prevRec.facts[idx], nextFact)) {
          return false;
        }
      }
    }
    if (!recClockSame(prevRec, held)) {
      const time = getTimer(slot);
      for (let offset = 0; offset < length; offset += 1) {
        const idx = first + offset;
        const fact = held.facts[idx];
        const prevWord = prevWords[wordCursor + offset];
        if (fact == null || !prevWord) return false;
        const at = time(idx, fact[1], fact[2]);
        if (
          at === null
            ? prevWord.mappable !== false ||
              prevWord.timeline_start !== null ||
              prevWord.timeline_end !== null
            : prevWord.mappable !== true ||
              prevWord.timeline_start !== at[0] ||
              prevWord.timeline_end !== at[1]
        ) {
          return false;
        }
      }
    }
    wordCursor += length;
  }
  return prevWords.length === wordCursor;
}

function seatRowWords(
  row: WireRow,
  rowRuns: readonly Run[],
  detail: "full" | "reading",
  recordings: readonly Recording<Fact>[],
  getTimer: (slot: number) => TimerFn,
): CombinedUtterance {
  const listed: TranscriptWordView[] = [];
  const rowRecs: Recording<Fact>[] = [];
  for (const [slot, first, length] of rowRuns) {
    const held = recordings[slot] ?? fail("unknown recording");
    const time = getTimer(slot);
    rowRecs.push(held);
    for (let index = first; index < first + length; index++) {
      const fact = held.facts[index] ?? fail("a run names a hole");
      const [word, start, end] = fact;
      const at = time(index, start, end);
      const shown = {
        text: word as string,
        start,
        end,
        timeline_start: at ? at[0] : null,
        timeline_end: at ? at[1] : null,
        mappable: at !== null,
        word_index: index,
      };
      if (detail === "reading") {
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
  const built = { ...row, words: listed } as CombinedUtterance;
  seatedMeta.set(built, { detail, runs: rowRuns, recordings: rowRecs });
  return built;
}

/** Rows with their `words`, as the host's own view lists them. */
export function seatWords(
  rows: WireRow[],
  words: TranscriptWords,
  reuse?: SeatWordsReuse,
): CombinedUtterance[] {
  if (words.runs.length !== rows.length) fail("runs length");
  const recordings: Recording<Fact>[] = words.recordings;
  const timers = new Array<TimerFn | undefined>(recordings.length);
  const getTimer = (slot: number): TimerFn => {
    let fn = timers[slot];
    if (!fn) {
      const held = recordings[slot] ?? fail("unknown recording");
      fn = timer(held.clock);
      timers[slot] = fn;
    }
    return fn;
  };

  let prevByKey: Map<string, CombinedUtterance> | null = null;
  if (reuse && reuse.previous.length > 0) {
    prevByKey = new Map();
    for (let i = 0; i < reuse.previous.length; i += 1) {
      const u = reuse.previous[i]!;
      prevByKey.set(reuse.keyOf(u), u);
    }
  }

  const clockEqCache = new WeakMap<
    Recording<Fact>,
    WeakMap<Recording<Fact>, boolean>
  >();
  const recClockSame = (
    prevRec: Recording<Fact>,
    nextRec: Recording<Fact>,
  ): boolean => {
    if (prevRec === nextRec) return true;
    let inner = clockEqCache.get(prevRec);
    if (!inner) {
      inner = new WeakMap();
      clockEqCache.set(prevRec, inner);
    }
    const known = inner.get(nextRec);
    if (known !== undefined) return known;
    const eq = sameClock(prevRec.clock, nextRec.clock);
    inner.set(nextRec, eq);
    return eq;
  };

  let allReused = reuse !== undefined && reuse.previous.length === rows.length;
  const out = new Array<CombinedUtterance>(rows.length);
  for (let position = 0; position < rows.length; position += 1) {
    const row = rows[position]!;
    const rowRuns = words.runs[position] ?? [];
    const prevUtt =
      prevByKey && reuse
        ? prevByKey.get(reuse.keyOf(row as CombinedUtterance))
        : undefined;
    if (
      prevUtt &&
      canReuseSeatedRow(
        prevUtt,
        row,
        rowRuns,
        words.detail,
        recordings,
        reuse?.headerOrigin,
        recClockSame,
        getTimer,
      )
    ) {
      out[position] = prevUtt;
      if (reuse!.previous[position] !== prevUtt) allReused = false;
      continue;
    }
    const built = seatRowWords(
      row,
      rowRuns,
      words.detail,
      recordings,
      getTimer,
    );
    if (prevUtt && sameRow(prevUtt, built)) {
      out[position] = prevUtt;
      if (reuse!.previous[position] !== prevUtt) allReused = false;
      continue;
    }
    allReused = false;
    out[position] = built;
  }
  return allReused && reuse ? (reuse.previous as CombinedUtterance[]) : out;
}
