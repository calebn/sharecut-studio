import {
  addChapter,
  deleteChapter,
  deleteSocialClip,
  updateChapter,
  updateSocialClip,
  updateSocialClipDetails,
} from "../../api";
import { runPointerCommand } from "../../commands/pointer";
import { seekTransport } from "../../commands/seek";
import { primaryAutoEditSelection } from "../../edit/trackAutoEdits";
import { useDawStore } from "../../state/dawStore";
import type { HistoryEntryId } from "../../types/project";
import type { ChapterOp, ClipOp, FixRoute } from "./deliverModel";

export async function saveChapterOp(path: string, op: ChapterOp) {
  if (op.kind === "add") await addChapter(path, op.at, op.title);
  else if (op.kind === "delete") await deleteChapter(path, op.at, op.title);
  else await updateChapter(path, op.from.at, op.from.title, op.at, op.title);
}

export async function saveClipOp(
  path: string,
  op: ClipOp,
  onRemoved: (id: string, head: HistoryEntryId | null) => void,
) {
  if (op.kind === "delete")
    onRemoved(op.id, await deleteSocialClip(path, op.id));
  else if (op.kind === "details")
    await updateSocialClipDetails(path, op.id, {
      ...(op.title !== undefined && { title: op.title }),
      ...(op.approved !== undefined && { approved: op.approved }),
    });
  else await updateSocialClip(path, op.id, op.start, op.end);
}

export function runFix(route: FixRoute) {
  if (route.kind === "refreshMix") runPointerCommand("render.refreshMix");
  else {
    if (route.comment) {
      const state = useDawStore.getState();
      const first = state.project?.comments
        ?.filter((c) => !c.resolved)
        .sort((a, b) => a.timeline_start - b.timeline_start)[0];
      if (first) state.setSelection({ kind: "comment", id: first.id }, null);
    } else if (route.inspectRestore) {
      const state = useDawStore.getState();
      const target = primaryAutoEditSelection(state.project);
      if (target) {
        state.setSelection(target, null);
        state.setInspectorOpen(true);
      }
    }
    runPointerCommand("stage." + route.stage, {
      ...(route.section ? { section: route.section } : {}),
      ...(route.target ? { target: route.target } : {}),
    });
  }
}

export function playFrom(seconds: number) {
  void seekTransport(seconds, null);
}

export function exportVisitPending(
  wanted: number | null,
  served: number,
  initialLoading: boolean,
): boolean {
  return wanted === null || served < wanted || initialLoading;
}
