import { useEffect, useRef, useState } from "react";
import { useSavedCopyDate } from "../../state/savedCopy";
import type { SaveIndicatorProps } from "../../system/SaveIndicator";
import type { SaveState } from "./saveState";
import { type SaveAttention, useSaveState } from "./useSaveState";

/** How long the check stays after a save finishes. */
const JUST_SAVED_MS = 2000;

/** The header's Save indicator for a save state; Retry goes to the Needs attention group. */
export function saveIndicatorOf(
  state: SaveState,
  attention: SaveAttention,
  justSaved = false,
  retriesInPlace = false,
): SaveIndicatorProps {
  switch (state.kind) {
    case "saving":
      return { state: "saving" };
    case "saved":
      return { state: "saved", justSaved };
    case "waiting":
      return {
        state: state.guest ? "waiting" : "offline",
        waiting: state.count,
      };
    case "unreachable":
      return { state: "unreachable", waiting: state.count };
    case "unkept":
      return { state: "unkept", storageCause: state.cause };
    case "away":
      return { state: "away", cause: state.cause, waiting: state.count };
    case "unknown":
    case "failed":
      return {
        ...(state.kind === "unknown" && retriesInPlace ? { kept: true } : {}),
        state: "failed",
        onRetry: attention.kind === "button" ? attention.activate : undefined,
      };
  }
}

/** Null when there is nothing to say: a queue not read yet. */
export function useSaveIndicator(): SaveIndicatorProps | null {
  const { state, attention, retriesInPlace } = useSaveState();
  const savedAt = useSavedCopyDate();
  const [justSaved, setJustSaved] = useState(false);
  const previous = useRef<SaveState["kind"] | null>(null);
  const kind = state?.kind ?? null;
  useEffect(() => {
    const before = previous.current;
    previous.current = kind;
    if (kind !== "saved") {
      setJustSaved(false);
      return;
    }
    if (before !== "saving") return;
    setJustSaved(true);
    const timer = window.setTimeout(() => setJustSaved(false), JUST_SAVED_MS);
    return () => window.clearTimeout(timer);
  }, [kind]);
  if (!state) return null;
  const indicator = saveIndicatorOf(
    state,
    attention,
    justSaved,
    retriesInPlace,
  );
  return state.kind === "unreachable" && savedAt !== null
    ? { ...indicator, savedAt }
    : indicator;
}
