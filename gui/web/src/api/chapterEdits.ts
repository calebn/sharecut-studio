import { readNow } from "../document/timesHead";
import { DocumentCommand } from "../types/documentCommands.generated";
import type { HistoryEntryId } from "../types/project";
import {
  CHAPTER_TIME_TAKEN_CODE,
  CHAPTER_TITLE_REQUIRED_CODE,
  INVALID_CHAPTER_CODE,
} from "../utils/apiError";
import { replyHistoryHead, submitDocumentCommand } from "./documentEdits";

const ANSWERED_INLINE = {
  refusalInline: [
    CHAPTER_TITLE_REQUIRED_CODE,
    CHAPTER_TIME_TAKEN_CODE,
    INVALID_CHAPTER_CODE,
  ],
} as const;

export async function addChapter(
  projectPath: string,
  time: number,
  title: string,
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(
      projectPath,
      DocumentCommand.AddChapter,
      { time, title, ...readNow() },
      ANSWERED_INLINE,
    ),
  );
}

export async function updateChapter(
  projectPath: string,
  oldTime: number,
  oldTitle: string,
  time: number,
  title: string,
): Promise<void> {
  await submitDocumentCommand(
    projectPath,
    DocumentCommand.UpdateChapter,
    {
      old_time: oldTime,
      old_title: oldTitle,
      time,
      title,
      ...readNow(),
    },
    ANSWERED_INLINE,
  );
}

export async function deleteChapter(
  projectPath: string,
  time: number,
  title: string,
): Promise<void> {
  await submitDocumentCommand(projectPath, DocumentCommand.DeleteChapter, {
    time,
    title,
    ...readNow(),
  });
}
