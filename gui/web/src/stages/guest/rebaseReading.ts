import {
  findSelectionEnd,
  type SelectionEnd,
  selectionEndOf,
} from "../../edit/selectionFollow";
import type { GuestScriptModel } from "../../stage/hosts/guestScript";
import type { ScriptTurn } from "../../system/scriptPieces";
import type { ScriptPaneReadingPosition } from "../../system/scriptReading";

export type GuestBookmark = {
  position: ScriptPaneReadingPosition;
  end: SelectionEnd | null;
  alternates?: readonly { end: SelectionEnd; offset: number }[];
};

export function captureReading(
  position: ScriptPaneReadingPosition,
  model: GuestScriptModel,
): GuestBookmark {
  const end =
    position.kind === "word" &&
    position.turns === model.turns &&
    model.wordStarts[position.index] != null
      ? selectionEndOf(model, position.index)
      : null;
  const alternates =
    end && position.kind === "word"
      ? position.visibleAlternates?.flatMap(({ index, offset }) => {
          const alternate = selectionEndOf(model, index);
          return alternate ? [{ end: alternate, offset }] : [];
        })
      : undefined;
  return { position, end, alternates };
}

export function rebaseReading(
  { position, end, alternates }: GuestBookmark,
  model: GuestScriptModel,
) {
  if (position.kind === "scroll" || position.turns === model.turns)
    return position;
  // With the top word cut off, holding it still would let a reflow above the
  // lines they read move them: hold the first word shown whole.
  const whole = position.offset < 0 ? drawnAlternate(alternates, model) : null;
  if (whole) return { ...position, ...whole, turns: model.turns };
  if (end) {
    const found = findSelectionEnd(model, end);
    if (found.kind === "wait") {
      const visible = drawnAlternate(alternates, model);
      return visible
        ? { ...position, ...visible, turns: model.turns }
        : found;
    }
    if (found.kind === "at" && found.unique)
      return { ...position, index: found.index, turns: model.turns };
  }
  return replacementPosition(position, model.turns);
}

/** The first of the other words in view that the new transcript draws. */
function drawnAlternate(
  alternates: GuestBookmark["alternates"],
  model: GuestScriptModel,
): { index: number; offset: number } | null {
  for (const alternate of alternates ?? []) {
    const found = findSelectionEnd(model, alternate.end, "layout");
    if (found.kind === "at" && found.unique)
      return { index: found.index, offset: alternate.offset };
  }
  return null;
}

function replacementPosition(
  position: Extract<ScriptPaneReadingPosition, { kind: "word" }>,
  turns: readonly ScriptTurn[],
): ScriptPaneReadingPosition {
  const before = position.turns;
  if (!before || before === turns) return position;
  const from = before.findIndex((turn) =>
    turn.words.some((word) => word.index === position.index),
  );
  if (from < 0) return position;
  const byId = new Map(turns.map((turn) => [turn.id, turn]));
  const word = before[from]!.words.find((w) => w.index === position.index)!;
  const ordinal = before[from]!.words.indexOf(word);
  for (let at = from; at < before.length; at++) {
    const turn = byId.get(before[at]!.id);
    // The reader's own line is still there but not drawn with words yet: stay.
    if (at === from && turn && turn.words.length === 0) return position;
    if (!turn || turn.words.length === 0) continue;
    const found =
      at === from
        ? (turn.words.find((w) => w.key === word.key && w.text === word.text) ??
          turn.words[Math.min(ordinal, turn.words.length - 1)]!)
        : turn.words[0]!;
    return { ...position, index: found.index, turns };
  }
  return position;
}
