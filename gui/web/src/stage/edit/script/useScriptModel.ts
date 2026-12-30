import { useMemo } from "react";
import {
  useWaitingWords,
  type WaitingMark,
} from "../../../commands/waitingRangeEdits";
import { useDawStore } from "../../../state/dawStore";
import type { ScriptTurn } from "../../../system/scriptPieces";
import {
  NO_BOUNDARIES,
  NO_PENDING,
  NO_TRACKS,
  NO_UTTERANCES,
  type ScriptHostModel,
  scriptModelForInputs,
} from "./scriptHostModel";
import {
  getTurnsWordIndex,
  inheritTurnMarks,
  inheritTurnsWordIndex,
  WORD_SLOT_STRIDE,
} from "./scriptModelIndex";
import { mutedTrackKey, withTrackMute } from "./scriptTrackMute";

function addTouchedSlot(
  touched: Map<number, Map<number, WaitingMark>>,
  slot: number,
  mark: WaitingMark,
): void {
  const wordAt = slot % WORD_SLOT_STRIDE;
  const turnAt = (slot - wordAt) / WORD_SLOT_STRIDE;
  let byWord = touched.get(turnAt);
  if (!byWord) {
    byWord = new Map();
    touched.set(turnAt, byWord);
  }
  byWord.set(wordAt, mark);
}

/** Attach pending-send waiting marks to the matching words in `O(|waiting|)`. */
export function applyWaitingMarks(
  host: ScriptHostModel,
  waiting: ReadonlyMap<string, WaitingMark>,
): ScriptHostModel {
  if (waiting.size === 0) return host;
  const baseTurns = host.model.turns;
  const slotsByKey = getTurnsWordIndex(baseTurns);
  if (!slotsByKey) {
    const turns = baseTurns.map((turn) =>
      turn.words.some((word) => word.key && waiting.has(word.key))
        ? {
            ...turn,
            words: turn.words.map((word) => {
              const mark = word.key ? waiting.get(word.key) : undefined;
              return mark
                ? {
                    ...word,
                    waiting: mark.verb,
                    ...(mark.suggestion ? { waitingSuggestion: true } : {}),
                  }
                : word;
            }),
          }
        : turn,
    );
    inheritTurnMarks(baseTurns, turns);
    return { ...host, model: { ...host.model, turns } };
  }
  const touched = new Map<number, Map<number, WaitingMark>>();
  for (const [key, mark] of waiting) {
    const entry = slotsByKey.get(key);
    if (entry === undefined) continue;
    if (typeof entry === "number") {
      addTouchedSlot(touched, entry, mark);
    } else {
      for (const slot of entry) addTouchedSlot(touched, slot, mark);
    }
  }
  if (touched.size === 0) return host;
  const turns = [...baseTurns];
  for (const [turnAt, wordMarks] of touched) {
    const turn = turns[turnAt]!;
    const words = [...turn.words];
    for (const [wordAt, mark] of wordMarks) {
      const word = words[wordAt]!;
      words[wordAt] = mark.suggestion
        ? { ...word, waiting: mark.verb, waitingSuggestion: true }
        : { ...word, waiting: mark.verb };
    }
    turns[turnAt] = { ...turn, words };
  }
  inheritTurnMarks(baseTurns, turns);
  inheritTurnsWordIndex(baseTurns, turns);
  return { ...host, model: { ...host.model, turns } };
}

/** Collect non-muted word indices matching `struck` in ascending `(turnAt, wordAt)` order. */
export function struckWordIndices(
  turns: readonly ScriptTurn[],
  struck: ReadonlySet<string> | undefined,
): readonly number[] | undefined {
  if (!struck) return undefined;
  if (struck.size === 0) return [];
  const slotsByKey = getTurnsWordIndex(turns);
  if (!slotsByKey) {
    return turns.flatMap((turn) =>
      turn.words.flatMap((word) =>
        word.key !== undefined &&
        word.mark?.kind !== "muted" &&
        struck.has(word.key)
          ? [word.index]
          : [],
      ),
    );
  }
  const slots: number[] = [];
  for (const key of struck) {
    const entry = slotsByKey.get(key);
    if (entry === undefined) continue;
    if (typeof entry === "number") slots.push(entry);
    else for (const slot of entry) slots.push(slot);
  }
  if (slots.length === 0) return [];
  if (slots.length > 1) slots.sort((a, b) => a - b);
  const out: number[] = [];
  for (const slot of slots) {
    const wordAt = slot % WORD_SLOT_STRIDE;
    const turnAt = (slot - wordAt) / WORD_SLOT_STRIDE;
    const word = turns[turnAt]!.words[wordAt]!;
    if (word.mark?.kind !== "muted") out.push(word.index);
  }
  return out;
}

/**
 * The project's transcript as the Script pane's model. One field per store
 * read, and the model is rebuilt only when the utterances, cuts, suggestions
 * or tracks change, never on a playhead tick.
 */
export function useScriptModel(): ScriptHostModel {
  const utterances =
    useDawStore((s) => s.project?.transcript?.utterances) ?? NO_UTTERANCES;
  const boundaries =
    useDawStore((s) => s.project?.edit_boundaries) ?? NO_BOUNDARIES;
  const pending = useDawStore((s) => s.project?.pending_edits) ?? NO_PENDING;
  const tracks = useDawStore((s) => s.project?.tracks) ?? NO_TRACKS;

  const mutedKey = useDawStore((s) =>
    mutedTrackKey(s.project?.tracks ?? NO_TRACKS, s.viewerMute, s.soloTracks),
  );

  const projectPath = useDawStore((s) => s.projectPath);
  const projectEpoch = useDawStore((s) => s.projectEpoch);
  const waiting = useWaitingWords(projectPath, projectEpoch);

  const host = useMemo(
    () => scriptModelForInputs({ utterances, boundaries, pending, tracks }),
    [utterances, boundaries, pending, tracks],
  );

  const withWaiting = useMemo(
    () => applyWaitingMarks(host, waiting),
    [host, waiting],
  );

  return useMemo(
    () => withTrackMute(withWaiting, mutedKey),
    [withWaiting, mutedKey],
  );
}

/** The drawn words of a landed cut, by index. */
export function useStruckWords(
  turns: readonly ScriptTurn[],
): readonly number[] | undefined {
  const struck = useDawStore((s) =>
    s.landedCut?.utterances === s.project?.transcript?.utterances
      ? s.landedCut?.keys
      : undefined,
  );
  return useMemo(() => struckWordIndices(turns, struck), [turns, struck]);
}
