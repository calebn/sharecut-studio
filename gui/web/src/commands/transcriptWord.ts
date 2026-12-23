import { isShareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { oneWordOf, wordSelection } from "../utils/rangeSelect";
import { findTranscriptWord, wordSeekSec } from "../utils/transcript";
import { registerCommand } from "./execute";
import { fixTextAvailability } from "./fixTextAvailability";
import type { ExecuteResult } from "./types";

export function registerTranscriptWordCommands(): void {
  registerCommand("transcript.adjustTiming", (args) => {
    const s = useDawStore.getState();
    if (
      !s.project ||
      isShareProjectKey(s.projectPath) ||
      s.project.meta.hydration?.transcript_words === false
    )
      return { status: "disabled", reason: "Hydrated host project required" };
    const word = oneWordOf(s.selection);
    const trackId =
      typeof args.trackId === "string" ? args.trackId : (word?.trackId ?? null);
    const wordIndex =
      typeof args.wordIndex === "number"
        ? args.wordIndex
        : (word?.wordIndex ?? null);
    const sourceId =
      typeof args.sourceId === "string" || args.sourceId === null
        ? args.sourceId
        : (word?.sourceId ?? null);
    if (
      trackId == null ||
      wordIndex == null ||
      !findTranscriptWord(s.project, trackId, wordIndex, sourceId)
        ?.timing_target
    )
      return { status: "disabled", reason: "Select a source transcript word" };
    // The word Inspector carries the timing fields and the waveform handles.
    s.setSelection(wordSelection({ trackId, sourceId, wordIndex }), null);
    s.setInspectorOpen(true);
    return { status: "ok" };
  });
  registerCommand("transcript.editWordInline", () => {
    const available = fixTextAvailability(useDawStore.getState());
    if (!available.ok) return { status: "disabled", reason: available.reason };
    const s = useDawStore.getState();
    const sel = s.selection;
    if (sel?.kind !== "transcriptRange")
      return { status: "disabled", reason: "Select words to fix" };
    return requestInlineEdit(
      sel.trackId,
      sel.sourceId ?? null,
      sel.startWordIndex,
      sel.endWordIndex,
    );
  });
}

export function requestInlineEdit(
  trackId: string,
  sourceId: string | null,
  wordIndex: number,
  endWordIndex: number = wordIndex,
): ExecuteResult {
  const s = useDawStore.getState();
  const available = fixTextAvailability(s);
  if (!available.ok) return { status: "disabled", reason: available.reason };
  if (!trackId || !Number.isInteger(wordIndex) || wordIndex < 0) {
    return { status: "disabled", reason: "Word correction unavailable" };
  }
  const word = findTranscriptWord(s.project!, trackId, wordIndex, sourceId);
  if (!word || wordSeekSec(word) == null)
    return { status: "disabled", reason: "Word is not timed" };
  // The field opens inside the Script.
  s.showScript();
  s.setTranscriptInlineEditRequest({
    projectPath: s.projectPath,
    trackId,
    sourceId,
    wordIndex,
    ...(endWordIndex !== wordIndex ? { endWordIndex } : {}),
  });
  return { status: "ok" };
}
