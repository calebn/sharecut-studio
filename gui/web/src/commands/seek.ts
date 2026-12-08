import { selectionRevealSpan, selectionStartSec } from "../edit/editSelection";
import { linkedRevealRegistry } from "../state/linkedRevealRegistry";
import type { DawStore, SeekMerge } from "../state/types";
import type { LinkedReveal, ProjectView, Selection } from "../types/project";
import { executePointerCommand } from "./pointer";
import type { ExecuteResult } from "./types";

export function seekTransport(
  sec: number,
  reveal: LinkedReveal | null,
): Promise<ExecuteResult> {
  return executePointerCommand("transport.seek", { sec, reveal });
}

export function seekToSelectionStart(
  selection: Selection,
  project: ProjectView,
): Promise<ExecuteResult> | null {
  const at = selectionStartSec(selection, project);
  return at === null ? null : seekTransport(at, null);
}

const FRAME_SEC = 1 / 30;

export function seekReveal(
  state: Pick<
    DawStore,
    "linkedReveal" | "selection" | "project" | "projectEpoch"
  >,
  sec: number,
  reveal: LinkedReveal | null,
): LinkedReveal | SeekMerge | null {
  const held = state.linkedReveal;
  if (
    !reveal ||
    !held ||
    held.subject !== "selection" ||
    held.selection !== state.selection ||
    !state.project ||
    held.shownOn.length !== reveal.shownOn.length ||
    !held.shownOn.every((surface) => reveal.shownOn.includes(surface)) ||
    linkedRevealRegistry.consumed(held, state.projectEpoch)
  )
    return reveal;
  const span = selectionRevealSpan(held.selection, state.project);
  return span && sec >= span.start - FRAME_SEC && sec <= span.end + FRAME_SEC
    ? { mergeSeek: true }
    : reveal;
}
