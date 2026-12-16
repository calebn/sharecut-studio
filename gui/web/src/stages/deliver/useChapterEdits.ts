import { useCallback, useState } from "react";
import { formatClock } from "../../system/seconds";
import {
  chapterInSecond,
  chapterName,
  chapterTitle,
  finiteAt,
  retimeBlocker,
} from "../../utils/chapterRules";
import { toastCopy } from "../../utils/toastCatalog";
import type { ChapterFocus } from "./ChaptersList";
import {
  addChapterAt,
  type Chapter,
  removeChapter,
  restoreChapter,
  retimeChapter,
  retitleChapter,
} from "./deliverLogic";
import type { DeliverNotices } from "./useDeliverNotices";
import { useWriteBack } from "./useWriteBack";

let nextChapter = 0;

const noteClock = (at: number) => formatClock(at, true);

export function useChapterEdits({
  initialChapters,
  onChapters,
  total,
  getPlayheadSec,
  notices,
}: {
  initialChapters: readonly Chapter[];
  onChapters?: (chapters: readonly Chapter[]) => void;
  total: number;
  getPlayheadSec: () => number;
  notices: DeliverNotices;
}) {
  const [chapters, setChapters] = useState<readonly Chapter[]>(initialChapters);
  const liveChaptersRef = useWriteBack(chapters, onChapters);
  const [chapterFocus, setChapterFocus] = useState<ChapterFocus | null>(null);
  const chapterFocused = useCallback(() => setChapterFocus(null), []);
  const { announce, notify, refuse, report, carrying } = notices;

  const focusChapter = useCallback(
    (id: string, part: "title" | "time", select = false) =>
      setChapterFocus({ id, part, select }),
    [],
  );
  const focusUntitledTitleAt = (at: number): boolean => {
    if (!Number.isFinite(at)) return false;
    const matches = liveChaptersRef.current.filter(
      (chapter) => chapter.at === at,
    );
    const match = matches[0];
    if (matches.length !== 1 || !match || chapterTitle(match.title) !== "")
      return false;
    focusChapter(match.id, "title", true);
    return true;
  };
  const setLiveChapters = (next: readonly Chapter[]) => {
    liveChaptersRef.current = next;
    setChapters(next);
  };
  const remove = (id: string) => {
    const gone = liveChaptersRef.current.find((c) => c.id === id);
    if (!gone) return;
    setLiveChapters(removeChapter(liveChaptersRef.current, id));
    notify(`Removed ${chapterName(gone)}`, () => {
      const holder = chapterInSecond(liveChaptersRef.current, gone.at, gone.id);
      if (holder) {
        focusChapter(holder.id, "time");
        return toastCopy(
          "chapters.notRestored",
          chapterName(gone),
          chapterName(holder),
          noteClock(holder.at),
        );
      }
      setLiveChapters(restoreChapter(liveChaptersRef.current, gone));
      focusChapter(gone.id, "time");
      const restored = toastCopy("chapters.restored", chapterName(gone));
      if (carrying()) return restored;
      announce(restored);
      return undefined;
    });
  };
  const add = () => {
    const at = Math.min(finiteAt(getPlayheadSec()), total);
    const holder = chapterInSecond(liveChaptersRef.current, at);
    if (holder) {
      refuse(
        toastCopy(
          "chapters.timeTaken",
          chapterName(holder),
          noteClock(holder.at),
        ),
      );
      focusChapter(holder.id, "time");
      return;
    }
    const id = `new-${nextChapter++}`;
    const next = addChapterAt(liveChaptersRef.current, at, id);
    setLiveChapters(next);
    const added = next.find((c) => c.id === id);
    if (added)
      report(toastCopy("chapters.addedAt", added.title, noteClock(added.at)));
    focusChapter(id, "title", true);
  };
  const retitle = (id: string, title: string): undefined | false => {
    const clean = chapterTitle(title);
    if (!clean) {
      const kept = chapterTitle(
        liveChaptersRef.current.find((c) => c.id === id)?.title ?? "",
      );
      refuse(toastCopy("chapters.needsTitle", kept));
      return false;
    }
    setLiveChapters(retitleChapter(liveChaptersRef.current, id, clean));
    return undefined;
  };
  const retime = (id: string, raw: number) => {
    const at = finiteAt(raw);
    const taken = retimeBlocker(liveChaptersRef.current, id, at);
    if (taken) {
      refuse(
        toastCopy(
          "chapters.timeTaken",
          chapterName(taken),
          noteClock(taken.at),
        ),
      );
      return;
    }
    const before = liveChaptersRef.current.findIndex((c) => c.id === id);
    const next = retimeChapter(liveChaptersRef.current, id, at);
    setLiveChapters(next);
    const focused = document.activeElement;
    const row =
      focused instanceof HTMLElement
        ? focused.closest<HTMLElement>(".dv-chapter")
        : null;
    const heldTime =
      row?.dataset.chapterId === id && focused?.closest(".sys-scrub") !== null;
    if (heldTime && next.findIndex((c) => c.id === id) !== before)
      focusChapter(id, "time");
  };
  return {
    chapters,
    chapterFocus,
    chapterFocused,
    focusChapter,
    focusUntitledTitleAt,
    add,
    remove,
    retitle,
    retime,
  };
}
