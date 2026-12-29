import type {
  FindHit,
  ScriptTurn,
  ScriptWord,
} from "../../system/scriptPieces";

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

type FindGroups = ReadonlyMap<
  string,
  readonly { index: number; key: string | null }[]
>;
const indexes = new WeakMap<readonly ScriptTurn[], Map<boolean, FindGroups>>();

/** Every findable word's comparison key, by transcript. Built once per turns array and case mode. */
function findIndexOf(
  turns: readonly ScriptTurn[],
  caseSensitive: boolean,
): FindGroups {
  let modes = indexes.get(turns);
  if (!modes) indexes.set(turns, (modes = new Map()));
  const known = modes.get(caseSensitive);
  if (known) return known;
  const byTranscript = new Map<
    string,
    { index: number; key: string | null }[]
  >();
  const seenKeys = new Set<string>();
  for (const word of turns.flatMap((turn) => turn.words)) {
    if (word.mark?.kind === "cut") continue;
    const canonical = canonicalWordKey(word.key);
    if (canonical !== null) {
      if (seenKeys.has(canonical)) continue;
      seenKeys.add(canonical);
    }
    const owner = transcriptOf(word);
    const key = isMuted(word) ? null : matchKey(word.text, caseSensitive);
    const group = byTranscript.get(owner) ?? [];
    group.push({ index: word.index, key });
    byTranscript.set(owner, group);
  }
  modes.set(caseSensitive, byTranscript);
  return byTranscript;
}

/**
 * Where `query` occurs in the turns, as the word indices of each hit. It must
 * find what the backend replaces (`transcript_replace.py`), which matches over
 * each transcript's live word list: a phrase can span another transcript's turn
 * (A, B, A) or an applied cut (archived out of `transcript.words`), never
 * crosses two transcripts (tracks or sources), breaks on muted words (even
 * when overlaid by a pending edit), and ignores duplicate renders of a word
 * straddling two utterances (`~2`). Hits do not overlap. The cost is the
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
  if (needle.length === 0 || needle.some((token) => token === "")) return [];
  const byTranscript = findIndexOf(turns, caseSensitive);
  const hits: FindHit[] = [];
  for (const group of byTranscript.values()) {
    let at = 0;
    while (at + needle.length <= group.length) {
      if (needle.every((token, offset) => group[at + offset]?.key === token)) {
        const slice = group
          .slice(at, at + needle.length)
          .map((word) => word.index);
        const first = slice[0];
        if (first !== undefined) {
          hits.push({ indices: [first, ...slice.slice(1)] });
        }
        at += needle.length;
      } else {
        at += 1;
      }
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
  if (!replacementOk(replacement)) return [];
  const next = replacement.split(/\s+/).filter((token) => token !== "");
  const words = new Map<number, ScriptWord>();
  for (const turn of turns) {
    for (const word of turn.words) words.set(word.index, word);
  }
  return hits.filter((hit) => {
    const old = hit.indices.map((index) => words.get(index)?.text ?? "");
    const parts = old.map(edges);
    const firstBefore = parts[0]?.[0] ?? "";
    const lastAfter = parts.at(-1)?.[2] ?? "";
    const made =
      old.length === next.length
        ? next.map((token, at) => {
            const [before, , after] = edges(token);
            const part = parts[at];
            return (
              (before ? "" : (part?.[0] ?? "")) +
              token +
              (after ? "" : (part?.[2] ?? ""))
            );
          })
        : next.map((token, at) => {
            const [before, , after] = edges(token);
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
