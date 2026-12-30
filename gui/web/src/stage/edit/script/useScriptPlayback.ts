import { useCallback, useMemo } from "react";
import { seekTransport } from "../../../commands/seek";
import { useDawStore } from "../../../state/dawStore";
import { useStableCallback } from "../../../utils/useStableCallback";
import type { ScriptModel } from "./scriptModel";

type Timed = { index: number; start: number; end: number };

/** The words the playhead can sit in, by start; `reach[i]` is the latest end among entries 0..i. */
export type PlayIndex = { entries: Timed[]; reach: number[] };

/** Audible, timed words only: a cut, muted or bleed-row word never takes the highlight. */
export function playIndexOf(
  model: ScriptModel,
  silent: ReadonlySet<number>,
): PlayIndex {
  const entries: Timed[] = [];
  const reach: number[] = [];
  let sorted = true;
  let latest = Number.NEGATIVE_INFINITY;
  for (const turn of model.turns) {
    for (const word of turn.words) {
      if (silent.has(word.index) || word.mark?.kind === "muted") continue;
      const time = model.timeOf(word.index);
      if (!time) continue;
      const prev = entries[entries.length - 1];
      if (
        sorted &&
        prev !== undefined &&
        !(
          prev.start < time.start ||
          (prev.start === time.start && prev.index <= word.index)
        )
      ) {
        sorted = false;
      }
      entries.push({ index: word.index, start: time.start, end: time.end });
      if (sorted) {
        latest = Math.max(latest, time.end);
        reach.push(latest);
      }
    }
  }
  if (!sorted) {
    entries.sort((a, b) => a.start - b.start || a.index - b.index);
    latest = Number.NEGATIVE_INFINITY;
    for (let i = 0; i < entries.length; i++) {
      latest = Math.max(latest, entries[i]!.end);
      reach[i] = latest;
    }
  }
  return { entries, reach };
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
