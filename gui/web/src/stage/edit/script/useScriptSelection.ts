import { useEffect, useMemo, useRef, useState } from "react";
import { execute } from "../../../commands/execute";
import { runAndAnnounceRefusal } from "../../../commands/refusal";
import { makeRangeTarget } from "../../../edit/rangeSelection";
import { useDawStore } from "../../../state/dawStore";
import { clearScriptSelection } from "../../../state/selectionSlice";
import type {
  ScriptCaret,
  ScriptSelection,
  WordsSelection,
} from "../../../system/scriptPieces";
import { toastCopy } from "../../../utils/toastCatalog";
import { useStableCallback } from "../../../utils/useStableCallback";
import {
  type ScriptModel,
  type ScriptWordRef,
  scriptReviewSelectionOf,
  wordBefore,
  wordsTargetOf,
} from "./scriptModel";

const NO_CARETS: readonly ScriptCaret[] = [];

type HostCaret = { ref: ScriptWordRef; start?: number } | { index: number };

const START_TOLERANCE_SEC = 1e-6;

const REFRESH_WAIT_MS = 10_000;

function transcriptSettled(): Promise<void> {
  const settled = () =>
    useDawStore.getState().project?.meta?.hydration?.transcript_words !== false;
  if (settled()) return Promise.resolve();
  return new Promise((resolve) => {
    const stop = () => {
      clearTimeout(timer);
      unsubscribe();
      resolve();
    };
    const timer = setTimeout(stop, REFRESH_WAIT_MS);
    const unsubscribe = useDawStore.subscribe(() => {
      if (settled()) stop();
    });
  });
}

function wordKey(ref: ScriptWordRef): string {
  return `${ref.trackId}\u0000${ref.sourceId}\u0000${ref.wordIndex}`;
}

function hostCaretAt(model: ScriptModel, index: number): HostCaret {
  const ref = model.refs[index];
  const start = model.starts[index];
  return ref && ref.wordIndex !== null
    ? {
        ref,
        ...(typeof start === "number" && Number.isFinite(start)
          ? { start }
          : {}),
      }
    : { index };
}

function resolveHostCaret(
  model: ScriptModel,
  caret: HostCaret,
): number | undefined {
  if ("index" in caret) return caret.index;
  const byRef = model.indexOf(caret.ref);
  if (
    byRef !== undefined &&
    !model.isCut(byRef) &&
    (caret.start === undefined ||
      Math.abs((model.starts[byRef] ?? caret.start) - caret.start) <
        START_TOLERANCE_SEC)
  ) {
    return byRef;
  }
  // An applied cut can renumber word_index on remaining words, whereas source start stays fixed.
  if (caret.start !== undefined) {
    for (let i = 0; i < model.refs.length; i++) {
      const ref = model.refs[i];
      const start = model.starts[i];
      if (
        !model.isCut(i) &&
        ref &&
        ref.trackId === caret.ref.trackId &&
        ref.sourceId === caret.ref.sourceId &&
        start !== undefined &&
        Math.abs(start - caret.start) < START_TOLERANCE_SEC
      ) {
        return i;
      }
    }
  }
  return byRef;
}

export type ScriptSelectionProps = {
  selection: ScriptSelection | null;
  carets: readonly ScriptCaret[];
  /** Left out when the viewer may not select: the pane then reads only. */
  onSelect: ((selection: WordsSelection) => void) | undefined;
  onCaret: (before: number, from: "tap" | "key") => void;
  onClearSelection: () => void;
  onDeleteBefore: ((before: number) => boolean) | undefined;
  /** Left out with `onSelect`: a seam is picked by someone who may select. */
  onSeamSelect: ((id: string) => void) | undefined;
  onSuggestionSelect: ((id: string) => void) | undefined;
};

/**
 * The pane's selection and caret against the store. The store is written only
 * from these handlers, never from an effect, except the guest host's follow
 * effect, which re-keys a selection after an edit (no gesture), and the cleanup
 * that drops the tapped word once Select can no longer be offered. Words on one track become a
 * `transcriptRange`; words across tracks become a `range` over that time on
 * every track they touch, which the pane draws back as its first to last word.
 */
export function useScriptSelection(
  model: ScriptModel,
  mayRange: boolean,
  /** The window edge hook: told where a settled selection or caret lands. */
  reached: (index: number) => void,
  /** The action dock is there to offer Select on a tapped word. */
  offerSelect = false,
): ScriptSelectionProps {
  const stored = useDawStore((s) => s.selection);
  const [caret, setCaret] = useState<HostCaret | null>(null);
  const [cutting, setCutting] = useState(0);
  const stateSelection = useMemo(
    () => scriptReviewSelectionOf(model, stored),
    [model, stored],
  );
  const selection = cutting > 0 ? null : stateSelection;
  const carets = useMemo(() => {
    if (caret === null || selection) return NO_CARETS;
    const before = resolveHostCaret(model, caret);
    return before === undefined ? NO_CARETS : [{ before }];
  }, [caret, model, selection]);

  const onSelect = useStableCallback((next: WordsSelection) => {
    reached(next.head);
    const target = wordsTargetOf(model, next);
    if (!target) return;
    const { setSelection, project } = useDawStore.getState();
    if (target.kind === "track") {
      setSelection(
        {
          kind: "transcriptRange",
          trackId: target.trackId,
          sourceId: target.sourceId,
          startWordIndex: target.startWordIndex,
          endWordIndex: target.endWordIndex,
        },
        { shownOn: ["script"] },
      );
      return;
    }
    const range = project
      ? makeRangeTarget(
          project,
          [{ start: target.start, end: target.end }],
          target.trackIds,
        )
      : null;
    if (range)
      setSelection({ kind: "range", target: range }, { shownOn: ["script"] });
  });
  useEffect(() => {
    if (!offerSelect) return;
    return () => useDawStore.getState().setTappedWord(null);
  }, [offerSelect]);
  const onCaret = useStableCallback((before: number, from: "tap" | "key") => {
    reached(before);
    setCaret(hostCaretAt(model, before));
    clearScriptSelection(useDawStore.getState());
    const ref = model.refs[before];
    const start = model.starts[before];
    if (
      from !== "tap" ||
      !offerSelect ||
      model.isCut(before) ||
      !ref ||
      ref.wordIndex === null ||
      start === undefined ||
      !Number.isFinite(start)
    )
      return;
    useDawStore.getState().setTappedWord({
      trackId: ref.trackId,
      sourceId: ref.sourceId,
      wordIndex: ref.wordIndex,
      start,
    });
  });
  const onClearSelection = useStableCallback(() => {
    if (selection?.kind === "words")
      setCaret(hostCaretAt(model, Math.min(selection.anchor, selection.head)));
    clearScriptSelection(useDawStore.getState());
  });
  const cutChain = useRef<Promise<unknown>>(Promise.resolve());
  const queued = useRef(new Set<string>());
  const onDeleteBefore = useStableCallback((before: number) => {
    const store = useDawStore.getState();
    if (store.isPlaying) return false;
    let at = wordBefore(model, before);
    let ref = at === null ? undefined : model.refs[at];
    while (at !== null && ref && queued.current.has(wordKey(ref))) {
      at = wordBefore(model, at);
      ref = at === null ? undefined : model.refs[at];
    }
    if (!ref || ref.wordIndex === null) {
      store.announceStatus(toastCopy("edit.nothingBeforeCaret"));
      return true;
    }
    const key = wordKey(ref);
    const word = {
      trackId: ref.trackId,
      sourceId: ref.sourceId,
      wordIndex: ref.wordIndex,
    };
    queued.current.add(key);
    setCutting((n) => n + 1);
    cutChain.current = cutChain.current.then(async () => {
      try {
        await transcriptSettled();
        useDawStore.getState().setAfterCut(null);
        await runAndAnnounceRefusal(() => execute("edit.delete", { word }));
      } finally {
        queued.current.delete(key);
        setCutting((n) => n - 1);
      }
    });
    return true;
  });
  const onSeamSelect = useStableCallback((id: string) => {
    const { project, setSelection } = useDawStore.getState();
    const boundary = project?.edit_boundaries?.find((b) => b.id === id);
    if (!boundary) return;
    setSelection(
      { kind: "seam", id, trackId: boundary.track_id },
      { shownOn: ["script"] },
    );
  });
  const onSuggestionSelect = useStableCallback((id: string) => {
    const { project, setSelection } = useDawStore.getState();
    const edit = project?.pending_edits.find((e) => e.id === id);
    if (!edit) return;
    setSelection(
      { kind: "pending", id, trackId: edit.track_id },
      { shownOn: ["script"] },
    );
  });

  return {
    selection,
    carets,
    onSelect: mayRange ? onSelect : undefined,
    onCaret,
    onClearSelection,
    onDeleteBefore: mayRange ? onDeleteBefore : undefined,
    onSeamSelect: mayRange ? onSeamSelect : undefined,
    onSuggestionSelect: mayRange ? onSuggestionSelect : undefined,
  };
}
