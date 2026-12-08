import { executePointerCommand } from "../../commands/pointer";
import { seekTransport } from "../../commands/seek";
import { useDawStore } from "../../state/dawStore";

export async function selectReviewWord(word: {
  trackId: string;
  sourceId: string | null;
  wordIndex: number;
  at: number | null;
}): Promise<void> {
  useDawStore.getState().setSelection(
    {
      kind: "transcriptRange",
      trackId: word.trackId,
      sourceId: word.sourceId,
      startWordIndex: word.wordIndex,
      endWordIndex: word.wordIndex,
    },
    null,
  );
  if (word.at !== null) await seekTransport(word.at, null);
}

export function selectHandoffClips(handoff: {
  primary: { id: string; trackId: string };
  clipIds: string[];
}): void {
  useDawStore.getState().setSelection(
    {
      kind: "clip",
      id: handoff.primary.id,
      trackId: handoff.primary.trackId,
      ids: handoff.clipIds,
    },
    null,
  );
}

export async function openEditAt(at: number | null) {
  const opened = await executePointerCommand("stage.edit");
  if (opened.status === "ok" && at !== null)
    await seekTransport(at, { shownOn: [] });
  return opened;
}

export async function openEditOnPending(id: string, trackId: string) {
  useDawStore.getState().setSelection({ kind: "pending", id, trackId }, null);
  const opened = await executePointerCommand("stage.edit");
  if (opened.status === "ok")
    useDawStore.getState().requestSelectionReveal({ shownOn: [] });
  return opened;
}
