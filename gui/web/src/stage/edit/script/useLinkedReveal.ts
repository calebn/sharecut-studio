import { useEffect } from "react";
import { useDawStore } from "../../../state/dawStore";
import { linkedRevealRegistry } from "../../../state/linkedRevealRegistry";
import type { LinkedRevealRequest } from "../../../state/types";
import type { ScriptSelection } from "../../../system/scriptPieces";
import type { ScriptModel } from "./scriptModel";

type Span = readonly [number, number];

function markSpan(
  model: ScriptModel,
  kind: "cut" | "suggested",
  id: string,
): Span | null {
  let first: number | null = null;
  let last = 0;
  for (const turn of model.turns) {
    for (const word of turn.words) {
      if (word.mark?.kind !== kind || word.mark.id !== id) continue;
      first ??= word.index;
      last = word.index;
    }
  }
  return first === null ? null : [first, last];
}

function selectionSpan(
  model: ScriptModel,
  selection: ScriptSelection | null,
): Span | null {
  if (selection === null) return null;
  if (selection.kind === "words")
    return [
      Math.min(selection.anchor, selection.head),
      Math.max(selection.anchor, selection.head),
    ];
  return markSpan(
    model,
    selection.kind === "cut" ? "cut" : "suggested",
    selection.id,
  );
}

export function revealSpan(
  request: LinkedRevealRequest,
  model: ScriptModel,
  selection: ScriptSelection | null,
  playheadWord: number | undefined,
  wordAt: (sec: number) => number | undefined,
): Span | null {
  if (request.subject === "playhead")
    return playheadWord === undefined ? null : [playheadWord, playheadWord];
  const own = selectionSpan(model, selection);
  if (own !== null || request.seekSec === null) return own;
  const word = wordAt(request.seekSec);
  return word === undefined ? null : [word, word];
}

export function scriptRevealOwed(
  model: ScriptModel,
  selection: ScriptSelection | null,
  playheadWord: number | undefined,
  wordAt: (sec: number) => number | undefined,
): boolean {
  const state = useDawStore.getState();
  const request = state.linkedReveal;
  return (
    request !== null &&
    linkedRevealRegistry.owed("script", state, performance.now()) &&
    revealSpan(request, model, selection, playheadWord, wordAt) !== null
  );
}

export function useLinkedReveal(
  model: ScriptModel,
  selection: ScriptSelection | null,
  playheadWord: number | undefined,
  wordAt: (sec: number) => number | undefined,
  ready: boolean,
  reveal: (first: number, last: number) => boolean,
): void {
  const request = useDawStore((s) => s.linkedReveal);
  useEffect(() => {
    const taken = linkedRevealRegistry.take(
      "script",
      useDawStore.getState(),
      ready && request !== null,
      performance.now(),
    );
    if (!taken) return;
    const span = revealSpan(taken, model, selection, playheadWord, wordAt);
    if (span) reveal(span[0], span[1]);
  }, [request, ready, model, selection, playheadWord, wordAt, reveal]);
}
