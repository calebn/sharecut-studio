import {
  canonicalScriptWordTurns,
  type FindHit,
  type ScriptTurn,
  type ScriptWord,
} from "../../system/scriptPieces";
import { isUnspaced, lettersOnly } from "../../utils/wordSpacing";

const LEADING_EDGE = /^[\p{P}\s]+/u;
const TRAILING_EDGE = /[\p{P}\s]+$/u;
const LEADING_EDGE_STAR = /^[\p{P}\s]*/u;
const TRAILING_EDGE_STAR = /[\p{P}\s]*$/u;
const APOSTROPHES = /[\u2018\u2019\u02bc]/g;
const POSSESSIVE_END = /.['\u2018\u2019\u02bc]s$/i;

const isAsciiAlnum = (code: number) =>
  (code >= 48 && code <= 57) ||
  (code >= 65 && code <= 90) ||
  (code >= 97 && code <= 122);

function isAsciiString(text: string): boolean {
  for (let i = 0; i < text.length; i++) {
    if (text.charCodeAt(i) >= 128) return false;
  }
  return true;
}

/**
 * Bare (punctuation-stripped, apostrophe-normalized, NFC) and case-folded
 * comparison keys for a word, computed in one pass.
 */
function bareAndFoldedKeys(text: string): [string, string] {
  const len = text.length;
  if (len === 0) return ["", ""];
  if (isAsciiString(text)) {
    const bare =
      isAsciiAlnum(text.charCodeAt(0)) && isAsciiAlnum(text.charCodeAt(len - 1))
        ? text
        : text.replace(LEADING_EDGE, "").replace(TRAILING_EDGE, "");
    return [bare, bare.toLowerCase()];
  }
  const bare = text
    .normalize("NFC")
    .replace(LEADING_EDGE, "")
    .replace(TRAILING_EDGE, "")
    .replace(APOSTROPHES, "'");
  return [bare, bare.toUpperCase().toLowerCase()];
}

/**
 * A word as the backend compares it (`transcript_replace.py`): edge
 * punctuation (and a space before it) stripped, a curly apostrophe read as a straight one, then case
 * folded unless the match is case sensitive.
 * Words are compared one by one, never as one joined string, so a fold that
 * changes a word's length cannot shift a hit onto its neighbour. `toUpperCase`
 * then `toLowerCase` approximates Python's `casefold` (ß is "ss", ς is "σ").
 */
function matchKey(text: string, caseSensitive: boolean): string {
  const [bare, folded] = bareAndFoldedKeys(text);
  return caseSensitive ? bare : folded;
}

const edges = (text: string): [string, string, string] => {
  const len = text.length;
  if (
    len > 0 &&
    isAsciiAlnum(text.charCodeAt(0)) &&
    isAsciiAlnum(text.charCodeAt(len - 1))
  ) {
    return ["", text, ""];
  }
  const before = LEADING_EDGE_STAR.exec(text)?.[0] ?? "";
  const after =
    before.length === len ? "" : (TRAILING_EDGE_STAR.exec(text)?.[0] ?? "");
  return [before, text.slice(before.length, len - after.length), after];
};

/** After these an `'s` is short for "is", "has" or "us", as in `util/text.py`. */
const NOT_OWNERS = new Set(
  "it he she that this there here let what who where when why how".split(" "),
);

/** The `'s` that a word without its edges ends with, or nothing. */
const possessiveEnd = (core: string): string =>
  POSSESSIVE_END.test(core) &&
  !NOT_OWNERS.has(core.slice(0, -2).toLocaleLowerCase())
    ? core.slice(-2)
    : "";

const ENDS_IN_APOSTROPHE = /['\u2018\u2019\u02bc]$/;

/** Whether the last word of a match reads as `asked`, or as that with an `'s` ("Jonn's"). */
const readsAsLast = (key: string | null | undefined, asked: string): boolean =>
  key === asked ||
  (key != null &&
    key.length === asked.length + 2 &&
    key.startsWith(asked) &&
    possessiveEnd(key) !== "" &&
    possessiveEnd(asked) === "");

/** A muted word (including one under a pending suggestion) is skipped by the backend and breaks phrases. */
const isMuted = (word: ScriptWord) =>
  word.mark?.kind === "muted" || word.muted === true;

/** Extract transcript owner ("trackId:sourceId") and canonical key (without `~N` repeat suffix) in one scan. */
function ownerAndCanonical(key: string | undefined): [string, string | null] {
  if (key === undefined) return ["", null];
  const lastColon = key.lastIndexOf(":");
  if (lastColon < 0) return ["", key];
  const owner = key.slice(0, lastColon);
  if (key.indexOf("~", lastColon + 1) < 0) return [owner, key];
  const suffix = key.slice(lastColon + 1).replace(/~\d+$/, "");
  return [owner, `${key.slice(0, lastColon + 1)}${suffix}`];
}

type CachedTurn = {
  length: number;
  indices: number[];
  owners: string[];
  canonicals: (string | null)[];
  bareKeys: (string | null)[];
  foldedKeys: (string | null)[];
};
type TranscriptIndex = {
  indices: number[];
  bareKeys: (string | null)[];
  foldedKeys: (string | null)[];
  barePostings: Map<string, number[]> | null;
  foldedPostings: Map<string, number[]> | null;
  bareLetters: string[] | null;
  foldedLetters: string[] | null;
};
type TurnsIndex = {
  transcripts: TranscriptIndex[];
  lastSearch?: {
    query: string;
    caseSensitive: boolean;
    hits: FindHit[];
  };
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

const turnsIndexCache = new WeakMap<readonly ScriptTurn[], TurnsIndex>();
const turnCache = new WeakMap<ScriptTurn, CachedTurn>();
const turnMetas = new WeakMap<ScriptTurn, TurnMeta>();
const wordLookups = new WeakMap<readonly ScriptTurn[], WordLookup>();

function cachedTurnOf(turn: ScriptTurn): CachedTurn {
  const existing = turnCache.get(turn);
  if (existing) return existing;
  const { words } = turn;
  const indices: number[] = [];
  const owners: string[] = [];
  const canonicals: (string | null)[] = [];
  const bareKeys: (string | null)[] = [];
  const foldedKeys: (string | null)[] = [];
  for (let i = 0; i < words.length; i++) {
    const word = words[i]!;
    if (word.mark?.kind === "cut") continue;
    const [owner, canonical] = ownerAndCanonical(word.key);
    indices.push(word.index);
    owners.push(owner);
    canonicals.push(canonical);
    if (isMuted(word)) {
      bareKeys.push(null);
      foldedKeys.push(null);
    } else {
      const [bare, folded] = bareAndFoldedKeys(word.text);
      bareKeys.push(bare);
      foldedKeys.push(folded);
    }
  }
  const cached: CachedTurn = {
    length: indices.length,
    indices,
    owners,
    canonicals,
    bareKeys,
    foldedKeys,
  };
  turnCache.set(turn, cached);
  return cached;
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

/** Every findable word's bare and folded comparison keys, grouped by transcript. Built once per turns array. */
function turnsIndexOf(turns: readonly ScriptTurn[]): TurnsIndex {
  const keyTurns = canonicalScriptWordTurns(turns);
  const known = turnsIndexCache.get(keyTurns);
  if (known) return known;
  const byOwner = new Map<string, TranscriptIndex>();
  const transcripts: TranscriptIndex[] = [];
  const seenKeys = new Set<string>();
  let lastOwner = "\0";
  let lastTx: TranscriptIndex | null = null;

  for (let t = 0; t < keyTurns.length; t++) {
    const ct = cachedTurnOf(keyTurns[t]!);
    for (let i = 0; i < ct.length; i++) {
      const canonical = ct.canonicals[i]!;
      if (canonical !== null) {
        if (seenKeys.has(canonical)) continue;
        seenKeys.add(canonical);
      }
      const owner = ct.owners[i]!;
      let tx: TranscriptIndex;
      if (owner === lastOwner && lastTx !== null) {
        tx = lastTx;
      } else {
        const existing = byOwner.get(owner);
        if (existing) {
          tx = existing;
        } else {
          tx = {
            indices: [],
            bareKeys: [],
            foldedKeys: [],
            barePostings: null,
            foldedPostings: null,
            bareLetters: null,
            foldedLetters: null,
          };
          byOwner.set(owner, tx);
          transcripts.push(tx);
        }
        lastOwner = owner;
        lastTx = tx;
      }
      tx.indices.push(ct.indices[i]!);
      tx.bareKeys.push(ct.bareKeys[i]!);
      tx.foldedKeys.push(ct.foldedKeys[i]!);
    }
  }
  const index: TurnsIndex = { transcripts };
  turnsIndexCache.set(keyTurns, index);
  return index;
}

function getPostings(
  tx: TranscriptIndex,
  caseSensitive: boolean,
): Map<string, number[]> {
  const existing = caseSensitive ? tx.barePostings : tx.foldedPostings;
  if (existing) return existing;
  const keys = caseSensitive ? tx.bareKeys : tx.foldedKeys;
  const postings = new Map<string, number[]>();
  for (let pos = 0; pos < keys.length; pos++) {
    const key = keys[pos];
    if (key == null || key === "") continue;
    const list = postings.get(key);
    if (list === undefined) postings.set(key, [pos]);
    else list.push(pos);
  }
  if (caseSensitive) tx.barePostings = postings;
  else tx.foldedPostings = postings;
  return postings;
}

function getWordLetters(tx: TranscriptIndex, caseSensitive: boolean): string[] {
  const existing = caseSensitive ? tx.bareLetters : tx.foldedLetters;
  if (existing) return existing;
  const keys = caseSensitive ? tx.bareKeys : tx.foldedKeys;
  const out = new Array<string>(keys.length);
  for (let i = 0; i < keys.length; i++) {
    const key = keys[i];
    out[i] = key == null ? "" : lettersOnly(key);
  }
  if (caseSensitive) tx.bareLetters = out;
  else tx.foldedLetters = out;
  return out;
}

/** Where a word reads as `asked`, in order, with an `'s` or without. */
function positionsOf(
  postings: ReadonlyMap<string, number[]>,
  asked: string,
): readonly number[] {
  const plain = postings.get(asked) ?? [];
  if (possessiveEnd(asked) !== "" || possessiveEnd(`${asked}'s`) === "")
    return plain;
  const owned = ["'s", "'S"].flatMap((end) => postings.get(asked + end) ?? []);
  return owned.length === 0
    ? plain
    : [...plain, ...owned].sort((a, b) => a - b);
}

/**
 * How many whole words from `at` on read as `letters` when joined, or 0. Each
 * word that fits takes letters away, so a start costs no more than the query.
 */
function unspacedRun(
  keys: readonly (string | null)[],
  wordLetters: readonly string[],
  at: number,
  letters: string,
): number {
  let read = 0;
  for (let end = at; end < keys.length; end++) {
    if (keys[end] == null) return 0;
    const wl = wordLetters[end]!;
    if (!letters.startsWith(wl, read)) return 0;
    // A mark on its own has no letters, so no hit starts there.
    if (wl === "" && read === 0) return 0;
    read += wl.length;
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
 * that reads the same, whatever its spaces. The last word of any other query may
 * have an `'s` more. Hits do not overlap.
 */
export function findMatches(
  turns: readonly ScriptTurn[],
  query: string,
  caseSensitive: boolean,
): FindHit[] {
  if (query.trim() === "") return [];
  const index = turnsIndexOf(turns);
  const cachedSearch = index.lastSearch;
  if (
    cachedSearch &&
    cachedSearch.query === query &&
    cachedSearch.caseSensitive === caseSensitive
  ) {
    return cachedSearch.hits.slice();
  }
  const needle = query
    .split(/\s+/)
    .filter((token) => token !== "")
    .map((token) => matchKey(token, caseSensitive));
  const letters = lettersOnly(needle.join(""));
  const unspaced = isUnspaced(letters);
  if (letters === "" || (!unspaced && needle.includes(""))) return [];
  const hits: FindHit[] = [];
  let prevFirstIndex = Number.NEGATIVE_INFINITY;
  let alreadySorted = true;

  if (unspaced) {
    for (const tx of index.transcripts) {
      const keys = caseSensitive ? tx.bareKeys : tx.foldedKeys;
      const wordLetters = getWordLetters(tx, caseSensitive);
      const { indices } = tx;
      let at = 0;
      while (at < keys.length) {
        const length = unspacedRun(keys, wordLetters, at, letters);
        if (length > 0) {
          const matchIndices = new Array<number>(length);
          for (let j = 0; j < length; j++) {
            matchIndices[j] = indices[at + j]!;
          }
          const firstWordIdx = matchIndices[0]!;
          if (firstWordIdx < prevFirstIndex) alreadySorted = false;
          prevFirstIndex = firstWordIdx;
          hits.push({ indices: matchIndices as [number, ...number[]] });
          at += length;
        } else {
          at += 1;
        }
      }
    }
    const result = alreadySorted
      ? hits
      : hits.sort((a, b) => a.indices[0] - b.indices[0]);
    index.lastSearch = { query, caseSensitive, hits: result };
    return result.slice();
  }

  const firstToken = needle[0]!;
  const needleLen = needle.length;
  for (const tx of index.transcripts) {
    const postings = getPostings(tx, caseSensitive);
    const positions =
      needleLen === 1
        ? positionsOf(postings, firstToken)
        : (postings.get(firstToken) ?? []);
    const keys = caseSensitive ? tx.bareKeys : tx.foldedKeys;
    const { indices } = tx;
    const len = keys.length;
    if (needleLen === 1) {
      for (let p = 0; p < positions.length; p++) {
        const wordIdx = indices[positions[p]!]!;
        if (wordIdx < prevFirstIndex) alreadySorted = false;
        prevFirstIndex = wordIdx;
        hits.push({ indices: [wordIdx] });
      }
    } else {
      let nextAllowedPos = 0;
      for (let p = 0; p < positions.length; p++) {
        const pos = positions[p]!;
        if (pos < nextAllowedPos) continue;
        if (pos + needleLen > len) break;
        let matched = true;
        for (let j = 1; j < needleLen; j++) {
          const asked = needle[j]!;
          const key = keys[pos + j];
          if (j === needleLen - 1 ? !readsAsLast(key, asked) : key !== asked) {
            matched = false;
            break;
          }
        }
        if (!matched) continue;
        const matchIndices = new Array<number>(needleLen);
        for (let j = 0; j < needleLen; j++) {
          matchIndices[j] = indices[pos + j]!;
        }
        const firstWordIdx = matchIndices[0]!;
        if (firstWordIdx < prevFirstIndex) alreadySorted = false;
        prevFirstIndex = firstWordIdx;
        hits.push({ indices: matchIndices as [number, ...number[]] });
        nextAllowedPos = pos + needleLen;
      }
    }
  }
  const result = alreadySorted
    ? hits
    : hits.sort((a, b) => a.indices[0] - b.indices[0]);
  index.lastSearch = { query, caseSensitive, hits: result };
  return result.slice();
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
 * A replacement the backend refuses (`replacementOk`) changes nothing.
 */
export function replacementChanges(
  turns: readonly ScriptTurn[],
  hits: readonly FindHit[],
  query: string,
  replacement: string,
): FindHit[] {
  if (hits.length === 0 || !replacementOk(replacement)) return [];
  const tokens = (text: string) =>
    text.split(/\s+/).filter((token) => token !== "");
  const next = tokens(replacement);
  const asked = tokens(query).map(edges);
  const lookup = wordLookupOf(turns);
  return hits.filter((hit) => {
    const old = hit.indices.map(
      (index) => findWordInLookup(lookup, index)?.text ?? "",
    );
    const made = newTexts(old, asked, next);
    return (
      made.length !== old.length || made.some((text, at) => text !== old[at])
    );
  });
}

/** `edge` of an old word, without the mark that the search has there itself. */
function edgeOutside(edge: string, owned: string, lead: boolean): string {
  if (owned === "") return edge;
  if (lead) return edge.endsWith(owned) ? edge.slice(0, -owned.length) : edge;
  return edge.startsWith(owned) ? edge.slice(owned.length) : edge;
}

/**
 * `next` with the marks, and the `'s`, of the words it replaces, as the backend
 * writes them (`_new_texts` in `transcript_replace.py`). A mark that the search
 * has itself, as "Dr." and "50%" do, is replaced with the word. A new word with
 * marks of its own takes no others.
 */
function newTexts(
  old: readonly string[],
  asked: readonly [string, string, string][],
  next: readonly string[],
): string[] {
  const parts = old.map(edges);
  const last = parts.length - 1;
  const aligned = asked.length === parts.length;
  const leadOf = (at: number) => {
    const owned = aligned || at === 0 ? asked[at]?.[0] : "";
    return edgeOutside(parts[at]?.[0] ?? "", owned ?? "", true);
  };
  const trailOf = (at: number) => {
    const owned = aligned ? asked[at] : at === last ? asked.at(-1) : undefined;
    return edgeOutside(parts[at]?.[2] ?? "", owned?.[2] ?? "", false);
  };
  const same = parts.length === next.length;
  const end =
    possessiveEnd(asked.at(-1)?.[1] ?? "") === ""
      ? possessiveEnd(parts[last]?.[1] ?? "")
      : "";
  return next.map((token, at) => {
    const isLast = at === next.length - 1;
    const hasOne =
      possessiveEnd(token) !== "" || ENDS_IN_APOSTROPHE.test(token);
    const text = isLast && !hasOne ? token + end : token;
    const [before, , after] = edges(text);
    const lead = same ? leadOf(at) : at === 0 ? leadOf(0) : "";
    const trail = same ? trailOf(at) : isLast ? trailOf(last) : "";
    return (before ? "" : lead) + text + (after ? "" : trail);
  });
}
