import { readNow } from "../document/timesHead";
import {
  type CopiedLevels,
  DocumentCommand,
} from "../types/documentCommands.generated";
import type { HistoryEntryId } from "../types/project";
import {
  type RippleDeleteClipsOutcome,
  replyHistoryHead,
  rippleDeleteClipsOutcome,
} from "./documentEditOutcomes";
import { submitDocumentCommand } from "./documentEdits";

export async function addSocialClip(
  projectPath: string,
  trackId: string,
  start: number,
  end: number,
  title?: string | null,
): Promise<void> {
  await submitDocumentCommand(projectPath, DocumentCommand.AddSocialClip, {
    track_id: trackId,
    start,
    end,
    title: title ?? null,
    ...readNow(),
  });
}

export async function updateSocialClip(
  projectPath: string,
  id: string,
  start: number,
  end: number,
): Promise<void> {
  await submitDocumentCommand(projectPath, DocumentCommand.UpdateSocialClip, {
    id,
    start,
    end,
    ...readNow(),
  });
}

/** Host only. Keeps approved and manual clips and replaces the rest of the candidates. */
export async function proposeSocialClips(
  projectPath: string,
  opts: { platform?: string; maxClips?: number } = {},
): Promise<void> {
  await submitDocumentCommand(projectPath, DocumentCommand.ProposeSocialClips, {
    ...(opts.platform !== undefined && { platform: opts.platform }),
    ...(opts.maxClips !== undefined && { max_clips: opts.maxClips }),
  });
}

/** Host only. An empty title clears it; a field left out stays as it is. */
export async function updateSocialClipDetails(
  projectPath: string,
  id: string,
  details: { title?: string; approved?: boolean },
): Promise<void> {
  await submitDocumentCommand(
    projectPath,
    DocumentCommand.UpdateSocialClipDetails,
    { id, ...details },
  );
}

export async function deleteSocialClip(
  projectPath: string,
  id: string,
): Promise<HistoryEntryId | null> {
  const reply = await submitDocumentCommand(
    projectPath,
    DocumentCommand.DeleteSocialClip,
    { id },
  );
  return reply ? replyHistoryHead(reply) : null;
}

export async function deleteClips(
  projectPath: string,
  clipIds: string[],
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(projectPath, DocumentCommand.DeleteClip, {
      clip_ids: clipIds,
      mode: "gap",
    }),
  );
}

export async function rippleDeleteClips(
  projectPath: string,
  clipIds: string[],
): Promise<RippleDeleteClipsOutcome> {
  const reply = await submitDocumentCommand(
    projectPath,
    DocumentCommand.DeleteClip,
    {
      clip_ids: clipIds,
      mode: "ripple",
    },
  );
  return rippleDeleteClipsOutcome(reply);
}

export async function duplicateSegment(
  projectPath: string,
  sourceStart: number,
  sourceEnd: number,
  insertAt: number,
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(projectPath, DocumentCommand.DuplicateSegment, {
      source_start: sourceStart,
      source_end: sourceEnd,
      insert_at: insertAt,
      ...readNow(),
    }),
  );
}

export async function moveSegment(
  projectPath: string,
  sourceStart: number,
  sourceEnd: number,
  insertAt: number,
): Promise<void> {
  await submitDocumentCommand(projectPath, DocumentCommand.MoveSegment, {
    source_start: sourceStart,
    source_end: sourceEnd,
    insert_at: insertAt,
    ...readNow(),
  });
}

export async function pasteSegment(
  projectPath: string,
  insertAt: number,
  duration: number,
  extracts: Array<Record<string, unknown>>,
  mode: "ripple" | "gap",
  levels?: CopiedLevels,
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(projectPath, DocumentCommand.PasteSegment, {
      insert_at: insertAt,
      duration,
      extracts,
      mode,
      ...(levels ? { levels } : {}),
      ...readNow(),
    }),
  );
}
