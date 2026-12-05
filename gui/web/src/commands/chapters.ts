import { addChapter } from "../api";
import { useDawStore } from "../state/dawStore";
import { errorMessage } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import { registerCommand } from "./execute";
import { hostProjectGate } from "./host";
import type { ExecuteResult } from "./types";

/**
 * `edit.addChapter` is single-flight through the store's `chapterAddPending`
 * flag, not a module ref, so a control remounting mid-add still sees it
 * pending; a settled add whose project has since changed (hydrate bumps
 * `projectEpoch`) must not select, announce or clear the new project's flag.
 */
export function registerChapterCommands(): void {
  registerCommand(
    "edit.addChapter",
    async (args, ctx): Promise<ExecuteResult> => {
      const blocked = hostProjectGate(ctx);
      if (blocked) {
        return blocked;
      }
      if (
        "title" in args &&
        (typeof args.title !== "string" || args.title.trim() === "")
      ) {
        return { status: "disabled", reason: "Chapter name is required" };
      }
      const store = useDawStore.getState();
      if (store.chapterAddPending) {
        return { status: "disabled", reason: "Add already in progress" };
      }
      store.setChapterAddPending(true);
      const {
        playheadSec: playhead,
        projectEpoch,
        projectPath,
      } = useDawStore.getState();
      const at = Number(args.atTime);
      const atSec = args.atTime != null && Number.isFinite(at) ? at : playhead;
      const title =
        typeof args.title === "string"
          ? args.title.trim()
          : `Chapter ${atSec.toFixed(1)}s`;
      const sameProject = () =>
        useDawStore.getState().projectEpoch === projectEpoch;
      useDawStore
        .getState()
        .announceStatus(toastCopy("chapters.adding", atSec));
      try {
        const undo = await addChapter(projectPath, atSec, title);
        if (!sameProject()) {
          return { status: "ok" };
        }
        useDawStore.getState().setSelection({
          kind: "chapter",
          id: title,
          time: atSec,
        });
        useDawStore
          .getState()
          .announceStatus(toastCopy("chapters.added", atSec), { undo });
        return { status: "ok" };
      } catch (err) {
        const reason = errorMessage(err);
        if (sameProject()) {
          useDawStore
            .getState()
            .announceStatus(toastCopy("action.failed", "Add chapter", reason), {
              tone: "error",
            });
        }
        return { status: "disabled", reason, told: true };
      } finally {
        if (sameProject()) {
          useDawStore.getState().setChapterAddPending(false);
        }
      }
    },
  );
}
