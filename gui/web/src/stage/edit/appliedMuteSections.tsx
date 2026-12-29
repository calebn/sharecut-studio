import { useEffect, useState } from "react";
import { useShallow } from "zustand/react/shallow";
import {
  EDITING_OFF_REASON,
  restoreAppliedMute,
} from "../../commands/seamCommands";
import {
  appliedMuteRestorePlan,
  appliedMuteTimelineSpan,
} from "../../edit/appliedMute";
import { UNDO_IN_HISTORY } from "../../edit/seam";
import { canApplyPass12 } from "../../shareMode";
import { useDaw } from "../../state/useDaw";
import type { InspectorSection } from "../../system/InspectorSheet";
import type { Selection } from "../../types/project";
import { Button, InlineError } from "../../ui";
import { BUSY_REASON } from "../../ui/disabledReason";
import { appliedEditTitle, sourcePairFor } from "../../utils/appliedRecords";
import { relativeTime } from "../../utils/relativeTime";
import { formatRulerTime } from "../../utils/time";
import { note } from "./sheetNote";

function formatSpan(start: number, end: number): string {
  return `${formatRulerTime(start, 0.1)} – ${formatRulerTime(end, 0.1)}`;
}

export function useAppliedMuteSections(
  selection: Selection,
): readonly InspectorSection[] | null {
  const { project, projectPath, guestMode, shareCapabilities } = useDaw(
    useShallow((s) => ({
      project: s.project,
      projectPath: s.projectPath,
      guestMode: s.guestMode,
      shareCapabilities: s.shareCapabilities,
    })),
  );
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<{ id: string; reason: string } | null>(
    null,
  );
  const pickedId = selection?.kind === "appliedMute" ? selection.id : null;
  useEffect(() => {
    setFailed((was) => (was?.id === pickedId ? was : null));
  }, [pickedId]);

  if (selection?.kind !== "appliedMute") return null;

  const record = project?.applied_edits.records.find(
    (entry) => entry.id === selection.id,
  );
  if (!project || !record) {
    return [
      {
        id: "gone",
        rows: [
          {
            id: "gone",
            control: note("This automatic mute is no longer on the track."),
          },
        ],
      },
    ];
  }

  const canEdit = canApplyPass12(projectPath, guestMode, shareCapabilities);
  const plan = appliedMuteRestorePlan(record, guestMode ? "guest" : "host");
  const age = relativeTime(record.applied_at, new Date());
  const trackIds = record.track_ids.length
    ? record.track_ids
    : [selection.trackId];
  const trackNames = trackIds
    .map((id) => project.tracks.find((track) => track.id === id)?.label || id)
    .join(", ");
  const timelineSpan = appliedMuteTimelineSpan(
    record,
    selection.trackId,
    project.clips.tracks[selection.trackId] ?? [],
  );
  const srcPair =
    sourcePairFor(record, selection.trackId) ??
    (record.source_start != null && record.source_end != null
      ? ([record.source_start, record.source_end] as const)
      : null);
  const reasonText = record.reason?.trim() || null;
  const loweredDb =
    typeof record.params?.lowered_db === "number"
      ? record.params.lowered_db
      : null;
  const offSpeaker = record.params?.mute_ownership === "off_speaker";

  const onRestore = async () => {
    setFailed(null);
    setBusy(true);
    try {
      const result = await restoreAppliedMute(record.id);
      if (result.status === "disabled") {
        setFailed({ id: record.id, reason: result.reason });
      }
    } finally {
      setBusy(false);
    }
  };

  const restoreStateRows: Array<InspectorSection["rows"][number]> = [];
  if (!canEdit) {
    restoreStateRows.push({
      id: "access",
      control: note(EDITING_OFF_REASON),
    });
  } else if (record.restore?.state === "blocked") {
    restoreStateRows.push(
      { id: "blocked", control: note(record.restore.message) },
      {
        id: "restore",
        control: (
          <Button disabledReason={record.restore.message}>Restore</Button>
        ),
      },
    );
  } else if (record.restore?.state === "history_only") {
    const historyNote =
      plan.kind === "disabled" ? plan.reason : UNDO_IN_HISTORY;
    restoreStateRows.push(
      { id: "historyOnly", control: note(historyNote) },
      {
        id: "restore",
        control: <Button disabledReason={historyNote}>Restore</Button>,
      },
    );
  } else {
    restoreStateRows.push({
      id: "restore",
      control: (
        <Button
          variant="primary"
          disabledReason={busy ? BUSY_REASON : undefined}
          onClick={() => void onRestore()}
        >
          Restore
        </Button>
      ),
    });
  }

  return [
    {
      id: "appliedMute",
      rows: [
        { id: "title", control: note(appliedEditTitle(record), "status") },
        ...(age
          ? [{ id: "appliedAt", label: "Applied", control: <span>{age}</span> }]
          : []),
        {
          id: "tracks",
          label: trackIds.length > 1 ? "Tracks" : "Track",
          control: <span>{trackNames}</span>,
        },
        ...(timelineSpan
          ? [
              {
                id: "timeline",
                label: "Timeline",
                control: (
                  <span>
                    {formatSpan(timelineSpan.start, timelineSpan.end)}
                  </span>
                ),
              },
            ]
          : []),
        ...(srcPair
          ? [
              {
                id: "source",
                label: "Source",
                control: <span>{formatSpan(srcPair[0], srcPair[1])}</span>,
              },
            ]
          : []),
        ...(reasonText
          ? [
              {
                id: "reason",
                label: "Reason",
                control: <span>{reasonText}</span>,
              },
            ]
          : []),
        ...(offSpeaker
          ? [
              {
                id: "origin",
                label: "Origin",
                control: <span>Off-speaker automatic mute</span>,
              },
            ]
          : []),
        ...(loweredDb !== null
          ? [
              {
                id: "attenuation",
                label: "Level",
                control: <span>{`${loweredDb} dB`}</span>,
              },
            ]
          : []),
        ...restoreStateRows,
        ...(failed?.id === record.id
          ? [{ id: "error", control: <InlineError message={failed.reason} /> }]
          : []),
      ],
    },
  ];
}
