import { DocumentCommand } from "../types/documentCommands.generated";
import type { HistoryEntryId } from "../types/project";
import { ApiError } from "../utils/apiError";
import { replyHistoryHead } from "./documentEditOutcomes";
import { refreshProjectPhase, submitDocumentCommand } from "./documentEdits";
import { apiFetch, HOST_KEY } from "./http";

/** Wire shape for a guarded transcript command's optional stale-text guard. */
function withExpectedText(expectedText?: string | null): {
  expected_text?: string;
} {
  return expectedText == null ? {} : { expected_text: expectedText };
}

export async function waiveTranscriptRefine(
  projectPath: string,
  reason: string,
): Promise<{ updated_at: string | null; history_head_id?: string | null }> {
  const response = await apiFetch(
    HOST_KEY,
    { host: "/api/transcript/refine/waive" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: projectPath, reason }),
    },
  );
  return (await response.json()) as {
    updated_at: string | null;
    history_head_id?: string | null;
  };
}

/**
 * Send a transcript correction. On a 409 (the words changed since the caller
 * captured `expected_text`), load the host's current transcript words (the
 * `detail` phase) into the store before rethrowing, as `setEnvelope` does for
 * envelopes. The word Inspector then re-captures its baseline from them,
 * so Apply again retries against the current text (#746).
 */
async function submitTranscriptCorrection(
  projectPath: string,
  type:
    | typeof DocumentCommand.CorrectTranscriptWord
    | typeof DocumentCommand.CorrectTranscriptPhrase,
  payload: Record<string, unknown>,
): Promise<HistoryEntryId | null> {
  let result: Record<string, unknown>;
  try {
    result = await submitDocumentCommand(projectPath, type, payload);
  } catch (error) {
    if (error instanceof ApiError && error.status === 409) {
      await refreshProjectPhase(projectPath, "detail").catch(() => undefined);
    }
    throw error;
  }
  return replyHistoryHead(result);
}

export async function correctTranscriptWord(
  projectPath: string,
  trackId: string,
  wordIndex: number,
  text: string,
  expectedText?: string | null,
  sourceId?: string | null,
): Promise<HistoryEntryId | null> {
  return submitTranscriptCorrection(
    projectPath,
    DocumentCommand.CorrectTranscriptWord,
    {
      track_id: trackId,
      ...(sourceId != null ? { source_id: sourceId } : {}),
      word_index: wordIndex,
      text,
      ...withExpectedText(expectedText),
    },
  );
}

export async function correctTranscriptPhrase(
  projectPath: string,
  trackId: string,
  startWordIndex: number,
  endWordIndex: number,
  text: string,
  expectedText?: string | null,
  sourceId?: string | null,
): Promise<HistoryEntryId | null> {
  return submitTranscriptCorrection(
    projectPath,
    DocumentCommand.CorrectTranscriptPhrase,
    {
      track_id: trackId,
      ...(sourceId != null ? { source_id: sourceId } : {}),
      start_word_index: startWordIndex,
      end_word_index: endWordIndex,
      text,
      ...withExpectedText(expectedText),
    },
  );
}

export async function setTranscriptWordSuppressed(
  projectPath: string,
  trackId: string,
  wordIndex: number,
  suppressed: boolean,
  expectedText?: string | null,
  sourceId?: string | null,
): Promise<HistoryEntryId | null> {
  const result = await submitDocumentCommand(
    projectPath,
    DocumentCommand.SetTranscriptWordSuppressed,
    {
      track_id: trackId,
      ...(sourceId != null ? { source_id: sourceId } : {}),
      word_index: wordIndex,
      suppressed,
      ...withExpectedText(expectedText),
    },
  );
  return replyHistoryHead(result);
}

export async function setTranscriptWordAutomatic(
  projectPath: string,
  trackId: string,
  wordIndex: number,
  expectedText?: string | null,
  sourceId?: string | null,
): Promise<HistoryEntryId | null> {
  const result = await submitDocumentCommand(
    projectPath,
    DocumentCommand.SetTranscriptWordAutomatic,
    {
      track_id: trackId,
      ...(sourceId != null ? { source_id: sourceId } : {}),
      word_index: wordIndex,
      ...withExpectedText(expectedText),
    },
  );
  return replyHistoryHead(result);
}

export async function setTranscriptWordsIgnored(
  projectPath: string,
  trackId: string,
  startWordIndex: number,
  endWordIndex: number,
  ignored: boolean,
  expectedText?: string | null,
  sourceId?: string | null,
): Promise<HistoryEntryId | null> {
  const result = await submitDocumentCommand(
    projectPath,
    DocumentCommand.SetTranscriptWordsIgnored,
    {
      track_id: trackId,
      ...(sourceId != null ? { source_id: sourceId } : {}),
      start_word_index: startWordIndex,
      end_word_index: endWordIndex,
      ignored,
      ...withExpectedText(expectedText),
    },
  );
  return replyHistoryHead(result);
}
