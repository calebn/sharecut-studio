import { useCallback, useEffect, useRef, useState } from "react";
import {
  loadTranscriptVocabulary,
  saveTranscriptVocabulary,
  type TranscriptVocabulary,
} from "../../api";
import { useDawStore } from "../../state/dawStore";
import { CHIP_INPUT_CHARS } from "../../system/chipInputBudget";
import { ApiError, errorMessage } from "../../utils/apiError";
import { toastCopy } from "../../utils/toastCatalog";
import { useStableCallback } from "../../utils/useStableCallback";
import {
  type VocabularyLists,
  vocabularyChips,
  vocabularyFromChips,
} from "./prepareSettings";

export const VOCABULARY_CONFLICT =
  "Names and terms changed in another window. The latest list is shown.";

/**
 * What the show title, or a shorter prompt than usual, leaves less of for names and terms. Without
 * it the field takes words that the save then refuses, and the whole paste is gone.
 */
function reservedChars(saved: TranscriptVocabulary | null): number {
  if (!saved || saved.prompt_limit === null) return 0;
  const room = saved.prompt_limit - saved.prompt_primer.length - 1;
  return (
    (saved.show_title?.trim().length ?? 0) +
    Math.max(0, CHIP_INPUT_CHARS - room)
  );
}

/**
 * The names and terms that help the transcriber. Every change is saved at
 * once, in order, so a quick run of edits is one write after another against
 * the revision the last write returned. A refused save (another window got
 * there first, or the list is over the prompt budget) says so and shows the
 * saved list again.
 */
export function useVocabulary(projectPath: string, refreshKey: string) {
  const [saved, setSaved] = useState<TranscriptVocabulary | null>(null);
  const [draft, setDraft] = useState<VocabularyLists | null>(null);
  const [reload, setReload] = useState(0);
  const currentProject = useStableCallback(() => projectPath);
  const pending = useRef<VocabularyLists | null>(null);
  const revision = useRef<string | null>(null);
  const flushing = useRef(false);
  const sequence = useRef(0);
  const head = useDawStore((s) => s.project?.history.head_id);

  // The refresh key moves when a run ends and the head when History does; a save
  // in flight, or a list not yet saved, wins over the load.
  useEffect(() => {
    const seq = ++sequence.current;
    let live = true;
    void loadTranscriptVocabulary(projectPath)
      .then((value) => {
        if (!live || seq !== sequence.current) return;
        if (flushing.current || pending.current) return;
        revision.current = value.revision;
        setSaved(value);
        setDraft(null);
      })
      .catch((error: unknown) => {
        if (live && seq === sequence.current) {
          useDawStore
            .getState()
            .announceStatus(
              toastCopy("prepare.loadVocabularyFailed", errorMessage(error)),
              { tone: "error" },
            );
        }
      });
    return () => {
      live = false;
    };
  }, [projectPath, refreshKey, reload, head]);

  const flush = useCallback(async () => {
    if (flushing.current) return;
    flushing.current = true;
    try {
      while (pending.current) {
        const next = pending.current;
        pending.current = null;
        try {
          const result = await saveTranscriptVocabulary(currentProject(), {
            ...next,
            base_revision: revision.current,
          });
          sequence.current += 1;
          revision.current = result.revision;
          if (!pending.current) {
            setSaved(result);
            setDraft(null);
          }
        } catch (error) {
          pending.current = null;
          const conflict = error instanceof ApiError && error.status === 409;
          useDawStore
            .getState()
            .announceStatus(
              conflict ? VOCABULARY_CONFLICT : errorMessage(error),
              { tone: "error" },
            );
          setDraft(null);
          setReload((tick) => tick + 1);
        }
      }
    } finally {
      flushing.current = false;
    }
  }, [currentProject]);

  const lists: VocabularyLists | null = draft ?? saved;
  const onTermsChange = useStableCallback((chips: string[]) => {
    const base = draft ?? saved;
    if (!base) return;
    const next = vocabularyFromChips(base, chips);
    setDraft(next);
    pending.current = next;
    void flush();
  });

  return {
    terms: lists ? vocabularyChips(lists) : [],
    ready: saved !== null,
    reservedChars: reservedChars(saved),
    needsRetranscribe: saved?.needs_retranscription ?? false,
    onTermsChange,
  };
}
