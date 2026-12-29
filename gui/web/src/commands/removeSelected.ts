import { deleteComment, deleteSocialClip } from "../api";
import { canManageProjects } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { samePick } from "../state/selection";
import type { HistoryEntryId } from "../types/project";
import { errorMessage } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import { editOverlay } from "../video/overlayEdits";
import { inProject } from "./envelopes";
import type { ExecuteResult } from "./types";

const OK: ExecuteResult = { status: "ok" };
const disabled = (reason: string): ExecuteResult => ({
  status: "disabled",
  reason,
});

async function removeRecord(
  id: string,
  noun: string,
  hostReason: string,
  remove: (path: string, id: string) => Promise<HistoryEntryId | null>,
): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (!canManageProjects(s.projectPath)) return disabled(hostReason);
  try {
    const undo = await remove(s.projectPath, id);
    if (!inProject(s)) return OK;
    const store = useDawStore.getState();
    if (samePick(store.selection, s.selection)) store.setSelection(null, null);
    store.announceStatus(toastCopy("edit.recordRemoved", noun), {
      undo,
      kind: "delete",
    });
    return OK;
  } catch (error) {
    return disabled(errorMessage(error));
  }
}

export const removeSocial = (id: string) =>
  removeRecord(
    id,
    "Social clip",
    "Only the host can remove a social clip",
    deleteSocialClip,
  );

export const removeComment = (id: string) =>
  removeRecord(
    id,
    "Comment",
    "Only the host can remove a comment",
    deleteComment,
  );

/** It says itself why the host refused. */
export async function removeOverlay(id: string): Promise<ExecuteResult> {
  const { projectPath } = useDawStore.getState();
  if (!canManageProjects(projectPath))
    return disabled("Only the host can remove an overlay");
  await editOverlay(projectPath, {
    kind: "remove",
    payload: { overlay_id: id },
  });
  return OK;
}
