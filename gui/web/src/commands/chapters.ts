import { addChapter } from "../api";
import { queuedCommandCount } from "../services/offlineQueue/offlineAttention";
import { useDawStore } from "../state/dawStore";
import { documentActivityBusy } from "../state/documentSendOrder";
import { errorMessage, isChapterRefusal } from "../utils/apiError";
import {
  chapterClock,
  chapterEditRefusal,
  chapterInSecond,
  chapterTitle,
  nextChapterTitle,
  type TimedChapter,
  timedChapters,
} from "../utils/chapterRules";
import { toastCopy } from "../utils/toastCatalog";
import { evaluateWhen } from "./context";
import { deliverChapterAdd } from "./deliverChapterAdd";
import { registerCommand } from "./execute";
import type { ExecuteResult } from "./types";

export function chapterListSettled(projectPath: string): boolean {
  return (
    !documentActivityBusy(projectPath) && queuedCommandCount(projectPath) === 0
  );
}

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
      const gate = evaluateWhen("canEditChapters", ctx);
      if (!gate.ok) {
        return { status: "disabled", reason: gate.reason };
      }
      const store = useDawStore.getState();
      const adder = deliverChapterAdd();
      if (
        store.stage === "deliver" &&
        args.atTime == null &&
        args.title === undefined &&
        adder
      ) {
        adder();
        return { status: "ok" };
      }
      if (store.chapterAddPending) {
        return { status: "disabled", reason: "Add already in progress" };
      }
      const {
        playheadSec: playhead,
        projectEpoch,
        projectPath,
        project,
      } = store;
      const at = Number(args.atTime);
      const atSec = args.atTime != null && Number.isFinite(at) ? at : playhead;
      const chapters = timedChapters(project?.chapters ?? []);
      const title =
        args.title !== undefined
          ? typeof args.title === "string"
            ? chapterTitle(args.title)
            : ""
          : nextChapterTitle(chapters);
      const selectHolder = (holder: TimedChapter | null | undefined) => {
        if (holder)
          useDawStore.getState().setSelection(
            {
              kind: "chapter",
              id: holder.title,
              time: holder.at,
            },
            { shownOn: [] },
          );
      };
      const held = chapterEditRefusal(
        chapterListSettled(projectPath) ? chapters : [],
        {
          at: atSec,
          title,
        },
      );
      if (held) {
        store.announceStatus(held.message);
        selectHolder(held.holder);
        return { status: "disabled", reason: held.message, told: true };
      }
      store.setChapterAddPending(true);
      const sameProject = () =>
        useDawStore.getState().projectEpoch === projectEpoch;
      try {
        const undo = await addChapter(projectPath, atSec, title);
        if (!sameProject()) {
          return { status: "ok" };
        }
        useDawStore.getState().setSelection(
          {
            kind: "chapter",
            id: title,
            time: atSec,
          },
          { shownOn: [] },
        );
        useDawStore
          .getState()
          .announceStatus(
            toastCopy("chapters.addedAt", title, chapterClock(atSec)),
            { undo },
          );
        return { status: "ok" };
      } catch (err) {
        const reason = errorMessage(err);
        if (sameProject()) {
          const current = useDawStore.getState();
          if (isChapterRefusal(err)) {
            current.announceStatus(err.message);
            selectHolder(
              chapterInSecond(
                timedChapters(current.project?.chapters ?? []),
                atSec,
              ),
            );
          } else {
            current.announceStatus(
              toastCopy("action.failed", "Add chapter", reason),
              { tone: "error" },
            );
          }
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
