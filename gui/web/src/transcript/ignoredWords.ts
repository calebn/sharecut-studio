import type {
  ProjectView,
  Selection,
  TranscriptWordView,
} from "../types/project";

export interface IgnoredWordRun {
  trackId: string;
  sourceId: string | null;
  startWordIndex: number;
  endWordIndex: number;
}

/**
 * Runs of consecutive `word_index` values among `words` that are ignored
 * (#633). Gaps in `word_index` (a suppressed/dropped word) break a run.
 */
export function ignoredRuns(
  trackId: string,
  words: readonly TranscriptWordView[],
  sourceId: string | null = null,
): IgnoredWordRun[] {
  const runs: IgnoredWordRun[] = [];
  let start: number | null = null;
  let prev: number | null = null;
  for (const word of words) {
    const index = word.word_index;
    if (index == null) {
      continue;
    }
    if (word.ignored) {
      if (start === null || prev === null || index !== prev + 1) {
        start = index;
      }
      prev = index;
      continue;
    }
    if (start !== null && prev !== null) {
      runs.push({
        trackId,
        sourceId,
        startWordIndex: start,
        endWordIndex: prev,
      });
    }
    start = null;
    prev = null;
  }
  if (start !== null && prev !== null) {
    runs.push({
      trackId,
      sourceId,
      startWordIndex: start,
      endWordIndex: prev,
    });
  }
  return runs;
}

export interface IgnoreTargetArgs {
  trackId?: string;
  sourceId?: string | null;
  startWordIndex?: number;
  endWordIndex?: number;
  ignored?: boolean;
}

export interface IgnoreTarget {
  trackId: string;
  sourceId: string | null;
  startWordIndex: number;
  endWordIndex: number;
  ignored: boolean;
}

/** Whether every word in `[startWordIndex, endWordIndex]` on `trackId` is ignored. */
export function selectionAllIgnored(
  project: ProjectView | null,
  trackId: string,
  startWordIndex: number,
  endWordIndex: number,
  sourceId: string | null = null,
): boolean {
  const utterances = project?.transcript?.utterances ?? [];
  const lo = Math.min(startWordIndex, endWordIndex);
  const hi = Math.max(startWordIndex, endWordIndex);
  const targetSource = sourceId ?? null;
  const intBounds = Number.isInteger(lo) && Number.isInteger(hi);
  const expectedCount = intBounds ? hi - lo + 1 : Infinity;
  const seen = new Set<number>();
  let sawWord = false;
  for (const utterance of utterances) {
    if (
      utterance.track_id !== trackId ||
      (utterance.source_id ?? null) !== targetSource
    ) {
      continue;
    }
    for (const word of utterance.words ?? []) {
      const index = word.word_index;
      if (
        index == null ||
        index < lo ||
        index > hi ||
        (!intBounds && !Number.isInteger(index - lo)) ||
        seen.has(index)
      ) {
        continue;
      }
      seen.add(index);
      sawWord = true;
      if (!word.ignored) {
        return false;
      }
      if (seen.size >= expectedCount) {
        return true;
      }
    }
  }
  return sawWord;
}

/**
 * Resolve the range and desired `ignored` state for `transcript.ignoreWords`.
 * Explicit `args` win; otherwise a `transcriptRange` selection is used and
 * toggled (restore only when every word in it is
 * already ignored).
 */
export function ignoreTarget(
  project: ProjectView | null,
  selection: Selection,
  args: IgnoreTargetArgs,
): IgnoreTarget | null {
  const trackId = args.trackId ?? selectionTrackId(selection);
  if (!trackId) {
    return null;
  }
  const [startWordIndex, endWordIndex] = resolveRange(selection, args);
  const sourceId =
    args.sourceId !== undefined
      ? args.sourceId
      : selection?.kind === "transcriptRange"
        ? (selection.sourceId ?? null)
        : null;
  if (
    startWordIndex == null ||
    endWordIndex == null ||
    endWordIndex < startWordIndex
  ) {
    return null;
  }
  const ignored =
    args.ignored ??
    !selectionAllIgnored(
      project,
      trackId,
      startWordIndex,
      endWordIndex,
      sourceId,
    );
  return {
    trackId,
    sourceId,
    startWordIndex,
    endWordIndex,
    ignored,
  };
}

function selectionTrackId(selection: Selection): string | undefined {
  return selection?.kind === "transcriptRange" ? selection.trackId : undefined;
}

function resolveRange(
  selection: Selection,
  args: IgnoreTargetArgs,
): [number | undefined, number | undefined] {
  if (args.startWordIndex != null || args.endWordIndex != null) {
    return [
      args.startWordIndex ?? args.endWordIndex,
      args.endWordIndex ?? args.startWordIndex,
    ];
  }
  if (selection?.kind === "transcriptRange") {
    return [
      Math.min(selection.startWordIndex, selection.endWordIndex),
      Math.max(selection.startWordIndex, selection.endWordIndex),
    ];
  }
  return [undefined, undefined];
}
