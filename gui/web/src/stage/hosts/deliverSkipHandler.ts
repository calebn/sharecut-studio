import { setDeliverSkip, undoHistory } from "../../api";
import { documentScope } from "../../document/authorityState";
import type { OptionalOutputId } from "../../stages/deliver/outputLogic";

/** Shared host/Editor Skip/Include command sender returning a one-step Undo callback. */
export function makeSkipOutputHandler(projectPath: string | null | undefined) {
  if (!projectPath) return undefined;
  return async (id: OptionalOutputId, skip: boolean) => {
    const scope = documentScope();
    const head = await setDeliverSkip(projectPath, id, skip);
    if (!head) return undefined;
    return async () => {
      await undoHistory(projectPath, { expectedHeadId: head, scope });
    };
  };
}
