import { useEffect, useId, useState } from "react";
import { flushSync } from "react-dom";
import { updateChapter } from "../../api";
import { chapterListSettled } from "../../commands/chapters";
import { runPointerCommand } from "../../commands/pointer";
import { useProjectMutation } from "../../hooks/useProjectMutation";
import { isShareProjectKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { chapterTargetId } from "../../state/deliverLinks";
import { stageRoleOf, stagesForRole } from "../../state/stageRoutes";
import { useDaw } from "../../state/useDaw";
import { InlineEdit } from "../../system/InlineEdit";
import type { InspectorSection } from "../../system/InspectorSheet";
import { ScrubField } from "../../system/ScrubField";
import { formatClock } from "../../system/seconds";
import type { Selection } from "../../types/project";
import { Button } from "../../ui";
import { isChapterRefusal } from "../../utils/apiError";
import {
  chapterEditRefusal,
  chapterTitle,
  MAX_CHAPTER_SEC,
  snapChapterGrid,
  timedChapters,
} from "../../utils/chapterRules";
import { toastCopy } from "../../utils/toastCatalog";
import { note } from "./sheetNote";

const chapterKeyOf = (time: number, title: string) => `${time}:${title}`;

export function useChapterSections(
  selection: Selection,
): readonly InspectorSection[] | null {
  const { projectPath, duration, followChapter, markers, guestMode } = useDaw(
    (s) => ({
      projectPath: s.projectPath,
      duration: s.project?.timeline_duration_sec ?? 0,
      followChapter: s.followChapter,
      markers: s.project?.chapters,
      guestMode: s.guestMode,
    }),
  );
  const chapter = selection?.kind === "chapter" ? selection : null;
  const savingId = useId();
  const chapterKey = chapter
    ? chapterKeyOf(chapter.time, chapter.id)
    : undefined;
  const { busy, error, setError, run } = useProjectMutation(chapterKey);
  // A chapter is known by its time and title, so its own save gives it another key. What is typed
  // in its other field stays with it.
  const [renamed, setRenamed] = useState<Readonly<Record<string, string>>>({});
  const [refused, setRefused] = useState<string | null>(null);
  useEffect(() => {
    setError(null);
    setRefused(null);
  }, [chapter?.id, chapter?.time, setError]);
  if (!chapter) return null;

  const { id: title, time } = chapter;
  const key = chapterKeyOf(time, title);
  const subject = renamed[key] ?? key;
  const editable = !isShareProjectKey(projectPath);
  const canOpenInDeliver = stagesForRole(stageRoleOf(guestMode)).includes(
    "deliver",
  );
  const savingDescription = editable && busy ? savingId : undefined;

  const refuse = (message: string) => {
    const { selection: now, ...state } = useDawStore.getState();
    if (state.projectPath !== projectPath) return;
    const shown =
      now?.kind === "chapter" && now.id === title && now.time === time;
    if (shown) setRefused(message);
    // With another chapter picked meanwhile, only a toast can say it.
    state.announceStatus(message, shown ? { toast: false } : { tone: "error" });
  };

  const save = async (nextTime: number, nextTitle: string) => {
    if (nextTime === time && nextTitle === title) return;
    const chapters = timedChapters(markers ?? []);
    const index = chapters.findIndex(
      (c) => c.title === title && Math.abs(c.at - time) < 1e-6,
    );
    const refusal =
      index >= 0 && chapterListSettled(projectPath)
        ? chapterEditRefusal(chapters, {
            id: String(index),
            at: nextTime,
            title: nextTitle,
          })
        : undefined;
    if (refusal) {
      refuse(refusal.message);
      return;
    }
    setRefused(null);
    await run(async () => {
      try {
        await updateChapter(projectPath, time, title, nextTime, nextTitle);
      } catch (err) {
        if (!isChapterRefusal(err)) throw err;
        refuse(err.message);
        return;
      }
      flushSync(() =>
        setRenamed((all) => ({
          ...all,
          [chapterKeyOf(nextTime, nextTitle)]: subject,
        })),
      );
      followChapter(chapter, {
        kind: "chapter",
        id: nextTitle,
        time: nextTime,
      });
    });
  };

  const commitTitle = (text: string): void | false => {
    const next = chapterTitle(text);
    if (next === title) return;
    if (!next) {
      refuse(toastCopy("chapters.needsTitle", chapterTitle(title)));
      return false;
    }
    void save(time, next);
  };

  return [
    {
      id: "chapter",
      rows: [
        {
          id: "title",
          label: "Title",
          control: editable ? (
            <InlineEdit
              subject={subject}
              label="Title"
              value={title}
              onCommit={commitTitle}
              readOnly={busy}
              describedBy={savingDescription}
              trim={chapterTitle}
              className="inspector-text-field"
            />
          ) : (
            title
          ),
        },
        {
          id: "time",
          label: "Time",
          control: (
            <ScrubField
              subject={subject}
              label="Time"
              value={time}
              format={formatClock}
              unit="s"
              step={0.1}
              decimals={3}
              min={0}
              max={duration > 0 ? duration : undefined}
              readOnly={!editable || busy}
              busy={busy}
              describedBy={savingDescription}
              onCommit={(next) =>
                void save(
                  snapChapterGrid(
                    next,
                    duration > 0 ? duration : MAX_CHAPTER_SEC,
                  ),
                  title,
                )
              }
            />
          ),
        },
        ...(savingDescription
          ? [
              {
                id: "saving",
                control: note(
                  "Saving chapter. Try again when it finishes.",
                  undefined,
                  savingDescription,
                ),
              },
            ]
          : []),
        ...(refused
          ? [{ id: "refused", control: note(refused) }]
          : error
            ? [{ id: "error", control: note(error, "alert") }]
            : []),
        ...(canOpenInDeliver
          ? [
              {
                id: "openInDeliver",
                control: (
                  <Button
                    onClick={() =>
                      runPointerCommand("stage.deliver", {
                        output: "chapters",
                        item: chapterTargetId(time, title),
                        from: "edit",
                      })
                    }
                  >
                    Open in Deliver
                  </Button>
                ),
              },
            ]
          : []),
      ],
    },
  ];
}
