import { useEffect, useId } from "react";
import { updateChapter } from "../../api";
import { useProjectMutation } from "../../hooks/useProjectMutation";
import { isShareProjectKey } from "../../shareMode";
import { useDaw } from "../../state/useDaw";
import { InlineEdit } from "../../system/InlineEdit";
import type { InspectorSection } from "../../system/InspectorSheet";
import { ScrubField } from "../../system/ScrubField";
import { formatClock } from "../../system/seconds";
import type { Selection } from "../../types/project";
import { chapterEditRefusal, timedChapters } from "../../utils/chapterRules";
import { toastCopy } from "../../utils/toastCatalog";
import { note } from "./sheetNote";

export function useChapterSections(
  selection: Selection,
): readonly InspectorSection[] | null {
  const { projectPath, duration, followChapter, markers } = useDaw((s) => ({
    projectPath: s.projectPath,
    duration: s.project?.timeline_duration_sec ?? 0,
    followChapter: s.followChapter,
    markers: s.project?.chapters,
  }));
  const chapter = selection?.kind === "chapter" ? selection : null;
  const savingId = useId();
  const { busy, error, setError, run } = useProjectMutation(
    chapter ? `${chapter.time}:${chapter.id}` : undefined,
  );
  useEffect(() => {
    setError(null);
  }, [chapter?.id, chapter?.time, setError]);
  if (!chapter) return null;

  const { id: title, time } = chapter;
  const editable = !isShareProjectKey(projectPath);
  const savingDescription = editable && busy ? savingId : undefined;

  const save = async (nextTime: number, nextTitle: string) => {
    if (nextTime === time && nextTitle === title) return;
    const chapters = timedChapters(markers ?? []);
    const index = chapters.findIndex(
      (c) => c.title === title && Math.abs(c.at - time) < 1e-6,
    );
    const refusal =
      index >= 0
        ? chapterEditRefusal(chapters, {
            id: String(index),
            at: nextTime,
            title: nextTitle,
          })
        : undefined;
    if (refusal) {
      setError(refusal.message);
      return;
    }
    await run(async () => {
      await updateChapter(projectPath, time, title, nextTime, nextTitle);
      followChapter(chapter, {
        kind: "chapter",
        id: nextTitle,
        time: nextTime,
      });
    });
  };

  const commitTitle = (text: string): void | false => {
    const next = text.trim();
    if (next === title) return;
    if (!next) {
      setError(toastCopy("chapters.needsTitle", title.trim()));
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
              label="Title"
              value={title}
              onCommit={commitTitle}
              readOnly={busy}
              describedBy={savingDescription}
              trim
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
              label="Time"
              value={time}
              format={formatClock}
              unit="s"
              step={0.1}
              decimals={3}
              min={0}
              max={duration > 0 ? duration : undefined}
              skipUnchanged
              readOnly={!editable || busy}
              busy={busy}
              describedBy={savingDescription}
              onCommit={(next) => void save(next, title)}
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
        ...(error
          ? [
              {
                id: "error",
                control: note(error, "alert"),
              },
            ]
          : []),
      ],
    },
  ];
}
