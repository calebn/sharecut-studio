import { useEffect } from "react";
import { updateSocialClip, updateSocialClipDetails } from "../../api";
import { useProjectMutation } from "../../hooks/useProjectMutation";
import { isShareProjectKey } from "../../shareMode";
import { useDaw } from "../../state/useDaw";
import { DotMeter } from "../../system/DotMeter";
import { InlineEdit } from "../../system/InlineEdit";
import type { InspectorSection } from "../../system/InspectorSheet";
import { MARKER_MIN_SPAN } from "../../system/MarkerLane";
import { ScrubField } from "../../system/ScrubField";
import { placesOf, roundTo } from "../../system/scrubMath";
import type { Selection } from "../../types/project";
import { BUSY_REASON, useDisabledReasonNote } from "../../ui/disabledReason";
import { shownTitle } from "../../utils/clipTitle";
import { note } from "./sheetNote";

function offsetByMinimumSpan(edge: number, direction: -1 | 1): number {
  const shifted = edge + direction * MARKER_MIN_SPAN;
  const decimals = Math.max(placesOf(edge), placesOf(MARKER_MIN_SPAN));
  return Math.abs(shifted * 10 ** decimals) <= Number.MAX_SAFE_INTEGER
    ? roundTo(shifted, decimals)
    : shifted;
}

export function useSocialSections(
  selection: Selection,
): readonly InspectorSection[] | null {
  const { project, projectPath } = useDaw((s) => ({
    project: s.project,
    projectPath: s.projectPath,
  }));
  const duration = project?.timeline_duration_sec ?? 0;
  const { busy, error, setError, run } = useProjectMutation();
  const editable = !isShareProjectKey(projectPath);
  const wait = useDisabledReasonNote(
    editable && busy ? BUSY_REASON : undefined,
    "sys-inspector-note social-save-wait",
    true,
  );
  const waitDescription = wait.describedBy["aria-describedby"];
  const id = selection?.kind === "social" ? selection.id : null;
  const clip = (project?.social_clips ?? []).find((c) => c.id === id);
  useEffect(() => {
    setError(null);
  }, [id, clip?.start, clip?.end, setError]);
  if (id === null) return null;
  if (!clip)
    return [
      {
        id: "gone",
        rows: [{ id: "gone", control: note("Social clip not found") }],
      },
    ];

  const minimumSpanRoundoff =
    Number.EPSILON *
    Math.max(MARKER_MIN_SPAN, Math.abs(clip.start), Math.abs(clip.end));
  const canShorten =
    clip.end - clip.start > MARKER_MIN_SPAN + minimumSpanRoundoff;
  const minEnd = canShorten ? offsetByMinimumSpan(clip.start, 1) : clip.end;
  const maxStart = Math.max(
    0,
    canShorten ? offsetByMinimumSpan(clip.end, -1) : clip.start,
  );
  const maxEnd = duration > 0 ? Math.max(duration, clip.end) : undefined;

  const save = async (start: number, end: number) => {
    if (start === clip.start && end === clip.end) return;
    await run(async () => {
      await updateSocialClip(projectPath, clip.id, start, end);
    });
  };

  const edge = (
    which: "start" | "end",
    min: number,
    max: number | undefined,
  ) => (
    <ScrubField
      label={which === "start" ? "Start" : "End"}
      value={clip[which]}
      unit="s"
      step={0.01}
      decimals={2}
      min={min}
      max={max}
      exactBounds
      skipUnchanged
      readOnly={!editable || busy}
      busy={busy}
      describedBy={waitDescription}
      onCommit={(next) =>
        void save(
          which === "start" ? next : clip.start,
          which === "end" ? next : clip.end,
        )
      }
    />
  );

  const retitle = (text: string) => {
    const next = text.trim();
    if (next === (clip.title_suggestion ?? "")) return;
    void run(() =>
      updateSocialClipDetails(projectPath, clip.id, { title: next }),
    );
  };

  return [
    {
      id: "social",
      rows: [
        {
          id: "title",
          label: "Title",
          control: editable ? (
            <InlineEdit
              key={JSON.stringify([projectPath, clip.id])}
              label="Title"
              draftConflict={{
                hint: "Title changed elsewhere. Press Enter to save your draft.",
                discardLabel: "Use saved title",
              }}
              value={clip.title_suggestion ?? ""}
              placeholder="Untitled clip"
              maxLength={200}
              onCommit={retitle}
              readOnly={busy}
              describedBy={waitDescription}
              trim
              className="inspector-text-field"
            />
          ) : (
            shownTitle(clip.title_suggestion)
          ),
        },
        {
          id: "start",
          label: "Start",
          control: edge("start", 0, maxStart),
        },
        {
          id: "end",
          label: "End",
          control: edge("end", minEnd, maxEnd),
        },
        ...(editable ? [{ id: "social-wait", control: wait.note }] : []),
        ...(clip.score > 0
          ? [
              {
                id: "quality",
                label: "Quality",
                control: (
                  <DotMeter
                    label="Quality"
                    value={clip.score}
                    showLabel={false}
                  />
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
