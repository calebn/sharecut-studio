import { useCallback, useMemo } from "react";
import { seekTransport } from "../../../commands/seek";
import { useDawStore } from "../../../state/dawStore";
import {
  canonicalScriptWordTurns,
  type ScriptTurn,
} from "../../../system/scriptPieces";
import { useStableCallback } from "../../../utils/useStableCallback";
import type { ScriptModel } from "./scriptModel";

type Timed = { index: number; start: number; end: number };

/** The words the playhead can sit in, by start; `reach[i]` is the latest end among entries 0..i. */
export type PlayIndex = { entries: Timed[]; reach: number[] };

type TurnTimed = {
  entries: readonly Timed[];
  sorted: boolean;
  firstStart: number;
  firstIndex: number;
  lastStart: number;
  lastIndex: number;
};

const EMPTY_TURN_TIMED: TurnTimed = {
  entries: [],
  sorted: true,
  firstStart: 0,
  firstIndex: 0,
  lastStart: 0,
  lastIndex: 0,
};

const playIndexByTimeOf = new WeakMap<
  ScriptModel["timeOf"],
  WeakMap<ReadonlySet<number>, WeakMap<readonly ScriptTurn[], PlayIndex>>
>();

const turnTimedByTimeOf = new WeakMap<
  ScriptModel["timeOf"],
  WeakMap<ReadonlySet<number>, WeakMap<ScriptTurn, TurnTimed>>
>();

function getOrCreateCache<K extends object, V>(
  map: WeakMap<K, V>,
  key: K,
  create: () => V,
): V {
  const existing = map.get(key);
  if (existing !== undefined) return existing;
  const created = create();
  map.set(key, created);
  return created;
}

function buildTurnTimed(
  turn: ScriptTurn,
  model: Pick<ScriptModel, "timeOf">,
  silent: ReadonlySet<number>,
): TurnTimed {
  const entries: Timed[] = [];
  let sorted = true;
  let prevStart = 0;
  let prevIndex = 0;
  for (const word of turn.words) {
    if (silent.has(word.index) || word.mark?.kind === "muted") continue;
    const time = model.timeOf(word.index);
    if (!time) continue;
    if (
      sorted &&
      entries.length > 0 &&
      !(
        prevStart < time.start ||
        (prevStart === time.start && prevIndex <= word.index)
      )
    ) {
      sorted = false;
    }
    prevStart = time.start;
    prevIndex = word.index;
    entries.push({ index: word.index, start: time.start, end: time.end });
  }
  if (entries.length === 0) return EMPTY_TURN_TIMED;
  const first = entries[0]!;
  const last = entries[entries.length - 1]!;
  return {
    entries,
    sorted,
    firstStart: first.start,
    firstIndex: first.index,
    lastStart: last.start,
    lastIndex: last.index,
  };
}

/** Audible, timed words only: a cut, muted or bleed-row word never takes the highlight. */
export function playIndexOf(
  model: ScriptModel,
  silent: ReadonlySet<number>,
): PlayIndex {
  const keyTurns = canonicalScriptWordTurns(model.turns);
  const bySilent = getOrCreateCache(
    playIndexByTimeOf,
    model.timeOf,
    () => new WeakMap(),
  );
  const byTurns = getOrCreateCache(bySilent, silent, () => new WeakMap());
  const cached = byTurns.get(keyTurns);
  if (cached) return cached;

  const turnsBySilent = getOrCreateCache(
    turnTimedByTimeOf,
    model.timeOf,
    () => new WeakMap(),
  );
  const turnCache = getOrCreateCache(
    turnsBySilent,
    silent,
    () => new WeakMap(),
  );

  const turnSlices: TurnTimed[] = [];
  let total = 0;
  let sorted = true;
  let prevLastStart = 0;
  let prevLastIndex = 0;
  let hasPrev = false;

  for (let t = 0; t < keyTurns.length; t += 1) {
    const turn = keyTurns[t]!;
    let slice = turnCache.get(turn);
    if (!slice) {
      slice = buildTurnTimed(turn, model, silent);
      turnCache.set(turn, slice);
    }
    if (slice.entries.length === 0) continue;
    if (sorted) {
      if (!slice.sorted) {
        sorted = false;
      } else if (
        hasPrev &&
        !(
          prevLastStart < slice.firstStart ||
          (prevLastStart === slice.firstStart &&
            prevLastIndex <= slice.firstIndex)
        )
      ) {
        sorted = false;
      }
      prevLastStart = slice.lastStart;
      prevLastIndex = slice.lastIndex;
      hasPrev = true;
    }
    turnSlices.push(slice);
    total += slice.entries.length;
  }

  const entries = new Array<Timed>(total);
  const reach = new Array<number>(total);
  let writeAt = 0;
  for (let s = 0; s < turnSlices.length; s += 1) {
    const list = turnSlices[s]!.entries;
    for (let i = 0; i < list.length; i += 1) {
      entries[writeAt++] = list[i]!;
    }
  }
  if (!sorted) {
    entries.sort((a, b) => a.start - b.start || a.index - b.index);
  }
  let latest = Number.NEGATIVE_INFINITY;
  for (let i = 0; i < entries.length; i += 1) {
    latest = Math.max(latest, entries[i]!.end);
    reach[i] = latest;
  }
  const built = { entries, reach };
  byTurns.set(keyTurns, built);
  return built;
}

function lastStarted(entries: readonly Timed[], sec: number): number {
  let lo = 0;
  let hi = entries.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    const entry = entries[mid];
    if (entry && entry.start <= sec) lo = mid + 1;
    else hi = mid;
  }
  return lo - 1;
}

export function wordAt(index: PlayIndex, sec: number): number | undefined {
  return index.entries[lastStarted(index.entries, sec)]?.index;
}

/** The playing words and the last started word at `sec`, as one string: equal strings mean an equal highlight. */
export function playKeyAt(index: PlayIndex, sec: number): string {
  const { entries, reach } = index;
  const last = lastStarted(entries, sec);
  const playing: number[] = [];
  for (
    let at = last;
    at >= 0 && (reach[at] ?? Number.NEGATIVE_INFINITY) > sec;
    at--
  ) {
    const entry = entries[at];
    if (entry && entry.end > sec) playing.push(entry.index);
  }
  playing.sort((a, b) => a - b);
  const lastEntry = last >= 0 ? entries[last] : undefined;
  return `${playing.join(",")}|${lastEntry ? lastEntry.index : ""}`;
}

export type ScriptPlaybackProps = {
  playing: readonly number[];
  playheadWord: number | undefined;
  wordAt: (sec: number) => number | undefined;
  /** Changes only when the highlight does. */
  playKey: string;
  following: boolean;
  onFollowChange: (follow: boolean) => void;
  onUserScroll: () => void;
  onSeek: (index: number) => void;
  onSeekTurn: (turnId: string) => void;
};

/**
 * Where the playhead is in the Script, and the clicks that move it. The
 * playhead is read through a selector that returns a string key, so a tick
 * re-renders the host only when a word starts or stops playing.
 */
export function useScriptPlayback(
  model: ScriptModel,
  silent: ReadonlySet<number>,
): ScriptPlaybackProps {
  const index = useMemo(() => playIndexOf(model, silent), [model, silent]);
  const playKey = useDawStore(
    useCallback(
      (s: { playheadSec: number }) => playKeyAt(index, s.playheadSec),
      [index],
    ),
  );
  const following = useDawStore((s) => s.transcriptFollowPlayhead);
  const { playing, playheadWord } = useMemo(() => {
    const [now = "", last = ""] = playKey.split("|");
    return {
      playing: now === "" ? [] : now.split(",").map(Number),
      playheadWord: last === "" ? undefined : Number(last),
    };
  }, [playKey]);

  const wordAtSec = useCallback((sec: number) => wordAt(index, sec), [index]);

  const onFollowChange = useStableCallback((follow: boolean) =>
    useDawStore.getState().setTranscriptFollowPlayhead(follow),
  );
  const onUserScroll = useStableCallback(() => {
    if (useDawStore.getState().transcriptFollowPlayhead) onFollowChange(false);
  });
  const onSeek = useStableCallback((at: number) => {
    const sec = model.seekSecOf(at);
    if (sec !== null) void seekTransport(sec, { shownOn: ["script"] });
  });
  const onSeekTurn = useStableCallback((turnId: string) => {
    const turn = model.turns.find((candidate) => candidate.id === turnId);
    for (const word of turn?.words ?? []) {
      const sec = model.seekSecOf(word.index);
      if (sec !== null) {
        void seekTransport(sec, { shownOn: ["script"] });
        return;
      }
    }
  });

  return {
    playing,
    playheadWord,
    wordAt: wordAtSec,
    playKey,
    following,
    onFollowChange,
    onUserScroll,
    onSeek,
    onSeekTurn,
  };
}
