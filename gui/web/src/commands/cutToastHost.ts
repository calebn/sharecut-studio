import type { ToastAction } from "../state/types";
import type {
  ExactRangeTarget,
  ProjectView,
  Selection,
} from "../types/project";

export type CutToast = {
  message: string;
  action?: ToastAction;
  follow?: { words: string; cutNames: readonly string[] };
};

type TranscriptRange = Extract<Selection, { kind: "transcriptRange" }>;

type CutToastBuilder = (
  project: ProjectView,
  selection: TranscriptRange,
  target: ExactRangeTarget,
  epoch: number,
) => CutToast | null;

let builder: CutToastBuilder | null = null;

export function registerCutToastBuilder(next: CutToastBuilder): void {
  builder = next;
}

export function cutToastOf(
  project: ProjectView,
  selection: TranscriptRange,
  target: ExactRangeTarget,
  epoch: number,
): CutToast | null {
  try {
    return builder?.(project, selection, target, epoch) ?? null;
  } catch {
    return null;
  }
}

type SelectedWordsReader = (
  project: ProjectView,
  selection: TranscriptRange,
) => { text: string; keys: string[] } | null;

let wordsReader: SelectedWordsReader | null = null;

export function registerSelectedWords(next: SelectedWordsReader): void {
  wordsReader = next;
}

export function selectedWordsOf(
  project: ProjectView,
  selection: TranscriptRange,
): { text: string; keys: string[] } | null {
  try {
    return wordsReader?.(project, selection) ?? null;
  } catch {
    return null;
  }
}
