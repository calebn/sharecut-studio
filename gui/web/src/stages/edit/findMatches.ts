import type {
  FindHit,
  ScriptTurn,
  ScriptWord,
} from "../../system/scriptPieces";
import { isUnspaced, lettersOnly } from "../../utils/wordSpacing";

/**
 * A word as the backend compares it (`transcript_replace.py`): edge
 * punctuation (and a space before it) stripped, a curly apostrophe read as a straight one, then case
 * folded unless the match is case sensitive.
 * Words are compared one by one, never as one joined string, so a fold that
 * changes a word's length cannot shift a hit onto its neighbour. `toUpperCase`
 * then `toLowerCase` approximates Python's `casefold` (ß is "ss", ς is "σ").
 */
function matchKey(text: string, caseSensitive: boolean): string {
  const bare = text
    .normalize("NFC")
    .replace(/^[\p{P}\s]+/u, "")
    .replace(/[\p{P}\s]+$/u, "")
    .replace(/[\u2018\u2019\u02bc]/g, "'");
  return caseSensitive ? bare : bare.toUpperCase().toLowerCase();
}

const edges = (text: string): [string, string, string] => {
  const before = /^[\p{P}\s]*/u.exec(text)?.[0] ?? "";
  const after =
    before.length === text.length ? "" : (/[\p{P}\s]*$/u.exec(text)?.[0] ?? "");
  return [before, text.slice(before.length, text.length - after.length), after];
};

/** A muted word (including one under a pending suggestion) is skipped by the backend and breaks phrases. */
const isMuted = (word: ScriptWord) =>
  word.mark?.kind === "muted" || word.muted === true;

/** The transcript a word belongs to ("trackId:sourceId" of its key). Words without a key share one. */
const transcriptOf = (word: ScriptWord) =>
  word.key === undefined ? "" : word.key.slice(0, word.key.lastIndexOf(":"));

/** Strip the `~N` repeat suffix scriptModel adds when one word straddles two utterances. */
function canonicalWordKey(key: string | undefined): string | null {
  if (key === undefined) return null;
  const lastColon = key.lastIndexOf(":");
  if (lastColon < 0) return key;
  const suffix = key.slice(lastColon + 1).replace(/~\d+$/, "");
  return `${key.slice(0, lastColon + 1)}${suffix}`;
}

type FoundWord = {
  index: number;
  key: string | null;
  /** The key without marks inside it, for a language without spaces. */
  letters: string;
};
type Found = readonly FoundWord[];
type FindGroups = ReadonlyMap<string, Found>;
type TurnEntry = {
  index: number;
  owner: string;
  canonical: string | null;
  key: string | null;
  letters: string;
};
type TurnMeta = {
  minIndex: number;
  maxIndex: number;
  strictlyIncreasing: boolean;
  sequential: boolean;
};
type TurnSpan = {
  turn: ScriptTurn;
  min: number;
  max: number;
  sequential: boolean;
};
type WordLookup =
  | { kind: "turns"; spans: readonly TurnSpan[] }
  | { kind: "map"; map: ReadonlyMap<number, ScriptWord> };

const indexes = new WeakMap<readonly ScriptTurn[], Map<boolean, FindGroups>>();
const insensitiveTurns = new WeakMap<ScriptTurn, readonly TurnEntry[]>();
const sensitiveTurns = new WeakMap<ScriptTurn, readonly TurnEntry[]>();
const turnMetas = new WeakMap<ScriptTurn, TurnMeta>();
const wordLookups = new WeakMap<readonly ScriptTurn[], WordLookup>();

function turnEntriesOf(
  turn: ScriptTurn,
  caseSensitive: boolean,
): readonly TurnEntry[] {
  const cache = caseSensitive ? sensitiveTurns : insensitiveTurns;
  const existing = cache.get(turn);
  if (existing) return existing;
  const entries: TurnEntry[] = [];
  for (const word of turn.words) {
    if (word.mark?.kind === "cut") continue;
    const key = isMuted(word) ? null : matchKey(word.text, caseSensitive);
    entries.push({
      index: word.index,
      owner: transcriptOf(word),
      canonical: canonicalWordKey(word.key),
      key,
      letters: key === null ? "" : lettersOnly(key),
    });
  }
  cache.set(turn, entries);
  return entries;
}

function turnMetaOf(turn: ScriptTurn): TurnMeta {
  const cached = turnMetas.get(turn);
  if (cached) return cached;
  const { words } = turn;
  let meta: TurnMeta;
  if (words.length === 0) {
    meta = {
      minIndex: 0,
      maxIndex: -1,
      strictlyIncreasing: true,
      sequential: true,
    };
  } else {
    const first = words[0]!.index;
    let prev = first;
    let strictlyIncreasing = true;
    let sequential = true;
    for (let i = 1; i < words.length; i++) {
      const idx = words[i]!.index;
      if (!(idx > prev)) {
        strictlyIncreasing = false;
        sequential = false;
        break;
      }
      if (idx !== first + i) sequential = false;
      prev = idx;
    }
    meta = {
      minIndex: first,
      maxIndex: words[words.length - 1]!.index,
      strictlyIncreasing,
      sequential,
    };
  }
  turnMetas.set(turn, meta);
  return meta;
}

function wordLookupOf(turns: readonly ScriptTurn[]): WordLookup {
  const cached = wordLookups.get(turns);
  if (cached) return cached;
  const spans: TurnSpan[] = [];
  let prevMax = Number.NEGATIVE_INFINITY;
  let monotonic = true;
  for (const turn of turns) {
    if (turn.words.length === 0) continue;
    const meta = turnMetaOf(turn);
    if (!meta.strictlyIncreasing || !(meta.minIndex > prevMax)) {
      monotonic = false;
      break;
    }
    prevMax = meta.maxIndex;
    spans.push({
      turn,
      min: meta.minIndex,
      max: meta.maxIndex,
      sequential: meta.sequential,
    });
  }
  if (monotonic) {
    const lookup: WordLookup = { kind: "turns", spans };
    wordLookups.set(turns, lookup);
    return lookup;
  }
  const map = new Map<number, ScriptWord>();
  for (const turn of turns) {
    for (const word of turn.words) map.set(word.index, word);
  }
  const lookup: WordLookup = { kind: "map", map };
  wordLookups.set(turns, lookup);
  return lookup;
}

function findWordInLookup(
  lookup: WordLookup,
  index: number,
): ScriptWord | undefined {
  if (lookup.kind === "map") return lookup.map.get(index);
  const { spans } = lookup;
  let lo = 0;
  let hi = spans.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const span = spans[mid]!;
    if (index < span.min) hi = mid - 1;
    else if (index > span.max) lo = mid + 1;
    else if (span.sequential) return span.turn.words[index - span.min];
    else {
      const { words } = span.turn;
      let wLo = 0;
      let wHi = words.length - 1;
      while (wLo <= wHi) {
        const wMid = (wLo + wHi) >> 1;
        const word = words[wMid]!;
        if (word.index < index) wLo = wMid + 1;
        else if (word.index > index) wHi = wMid - 1;
        else return word;
      }
      return undefined;
    }
  }
  return undefined;
}

/** Every findable word's comparison key, by transcript. Built once per turns array and case mode. */
function findIndexOf(
  turns: readonly ScriptTurn[],
  caseSensitive: boolean,
): FindGroups {
  let modes = indexes.get(turns);
  if (!modes) indexes.set(turns, (modes = new Map()));
  const known = modes.get(caseSensitive);
  if (known) return known;
  const byTranscript = new Map<string, FoundWord[]>();
  const seenKeys = new Set<string>();
  for (const turn of turns) {
    for (const entry of turnEntriesOf(turn, caseSensitive)) {
      if (entry.canonical !== null) {
        if (seenKeys.has(entry.canonical)) continue;
        seenKeys.add(entry.canonical);
      }
      let group = byTranscript.get(entry.owner);
      if (!group) {
        group = [];
        byTranscript.set(entry.owner, group);
      }
      group.push(entry);
    }
  }
  modes.set(caseSensitive, byTranscript);
  return byTranscript;
}

/** How many words from `at` on read as the words of `tokens`, one each, or 0. */
const spacedRun = (group: Found, at: number, tokens: readonly string[]) =>
  tokens.every((token, offset) => group[at + offset]?.key === token)
    ? tokens.length
    : 0;

/**
 * How many whole words from `at` on read as `letters` when joined, or 0. Each
 * word that fits takes letters away, so a start costs no more than the query.
 */
function unspacedRun(group: Found, at: number, letters: string): number {
  let read = 0;
  for (let end = at; end < group.length; end++) {
    const word = group[end];
    if (word?.key == null || !letters.startsWith(word.letters, read)) return 0;
    // A mark on its own has no letters, so no hit starts there.
    if (word.letters === "" && read === 0) return 0;
    read += word.letters.length;
    if (read === letters.length) return end - at + 1;
  }
  return 0;
}

/**
 * Where `query` occurs in the turns, as the word indices of each hit. It must
 * find what the backend replaces (`transcript_replace.py`), which matches over
 * each transcript's live word list: a phrase can span another transcript's turn
 * (A, B, A) or an applied cut (archived out of `transcript.words`), never
 * crosses two transcripts (tracks or sources), breaks on muted words (even
 * when overlaid by a pending edit), and ignores duplicate renders of a word
 * straddling two utterances (`~2`). A query with letters of a language that has
 * no spaces between words (Chinese, Thai) is found in any run of whole words
 * that reads the same, whatever its spaces. Hits do not overlap. The cost is the
 * transcript's words (a query of k tokens costs at most k comparisons per word).
 */
export function findMatches(
  turns: readonly ScriptTurn[],
  query: string,
  caseSensitive: boolean,
): FindHit[] {
  const needle = query
    .split(/\s+/)
    .filter((token) => token !== "")
    .map((token) => matchKey(token, caseSensitive));
  const letters = lettersOnly(needle.join(""));
  const unspaced = isUnspaced(letters);
  if (letters === "" || (!unspaced && needle.includes(""))) return [];
  const runAt = unspaced
    ? (group: Found, at: number) => unspacedRun(group, at, letters)
    : (group: Found, at: number) => spacedRun(group, at, needle);
  const byTranscript = findIndexOf(turns, caseSensitive);
  const hits: FindHit[] = [];
  for (const group of byTranscript.values()) {
    let at = 0;
    while (at < group.length) {
      const length = runAt(group, at);
      const first = length > 0 ? group[at]?.index : undefined;
      if (first !== undefined) {
        const rest = group.slice(at + 1, at + length).map((word) => word.index);
        hits.push({ indices: [first, ...rest] });
      }
      at += Math.max(1, length);
    }
  }
  return hits.sort((a, b) => a.indices[0] - b.indices[0]);
}

/**
 * The count the Find bar shows. Nothing for an empty query. When no hit is
 * current (-1) it says how many there are instead of "0 of N".
 */
export function findCountText(
  query: string,
  count: number,
  current: number,
): string {
  if (query.trim() === "") return "";
  if (count === 0) return "No matches";
  if (current < 0 || current >= count) {
    return `${count} ${count === 1 ? "match" : "matches"}`;
  }
  return `${current + 1} of ${count}`;
}

/** Whether the backend accepts this replacement: at least one token, each with a letter or a number. */
export function replacementOk(text: string): boolean {
  const tokens = text.split(/\s+/).filter((token) => token !== "");
  return (
    tokens.length > 0 && tokens.every((token) => /[\p{L}\p{N}]/u.test(token))
  );
}

/**
 * The hits a Replace all would change. The backend drops a hit whose new words
 * are the words already there, so "Room" replaced by "room" with Match case on
 * is no change, and the host should count and replace only what this returns.
 * New words keep the old edge punctuation unless they bring their own, as the
 * backend does. A replacement the backend refuses (`replacementOk`) changes
 * nothing.
 */
export function replacementChanges(
  turns: readonly ScriptTurn[],
  hits: readonly FindHit[],
  replacement: string,
): FindHit[] {
  if (hits.length === 0 || !replacementOk(replacement)) return [];
  const next = replacement.split(/\s+/).filter((token) => token !== "");
  const nextEdges = next.map((token) => edges(token));
  const lookup = wordLookupOf(turns);
  return hits.filter((hit) => {
    const old = hit.indices.map(
      (index) => findWordInLookup(lookup, index)?.text ?? "",
    );
    const parts = old.map(edges);
    const firstBefore = parts[0]?.[0] ?? "";
    const lastAfter = parts.at(-1)?.[2] ?? "";
    const made =
      old.length === next.length
        ? next.map((token, at) => {
            const [before, , after] = nextEdges[at]!;
            const part = parts[at];
            return (
              (before ? "" : (part?.[0] ?? "")) +
              token +
              (after ? "" : (part?.[2] ?? ""))
            );
          })
        : next.map((token, at) => {
            const [before, , after] = nextEdges[at]!;
            return (
              (at === 0 && !before ? firstBefore : "") +
              token +
              (at === next.length - 1 && !after ? lastAfter : "")
            );
          });
    return (
      made.length !== old.length || made.some((text, at) => text !== old[at])
    );
  });
}
