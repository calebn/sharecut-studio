import { useEffect, useState } from "react";
import { useShallow } from "zustand/react/shallow";
import {
  EDITING_OFF_REASON,
  restoreTrackAutoEdit,
} from "../../commands/seamCommands";
import {
  trackAutoEditDetail,
  trackAutoEditRecords,
  trackAutoEditRestorePlan,
} from "../../edit/trackAutoEdits";
import { canApplyPass12 } from "../../shareMode";
import { useDaw } from "../../state/useDaw";
import type { InspectorSection } from "../../system/InspectorSheet";
import { Button, InlineError } from "../../ui";
import { BUSY_REASON } from "../../ui/disabledReason";
import { appliedEditTitle } from "../../utils/appliedRecords";

export function useTrackAutoEditSection(
  trackId: string | null,
): InspectorSection | null {
  const { project, projectPath, guestMode, shareCapabilities } = useDaw(
    useShallow((s) => ({
      project: s.project,
      projectPath: s.projectPath,
      guestMode: s.guestMode,
      shareCapabilities: s.shareCapabilities,
    })),
  );
  const [busyId, setBusyId] = useState<string | null>(null);
  const [failed, setFailed] = useState<{
    trackId: string;
    reason: string;
  } | null>(null);

  useEffect(() => {
    setFailed((was) => (was?.trackId === trackId ? was : null));
  }, [trackId]);

  if (!project || !trackId) return null;

  const records = trackAutoEditRecords(project.applied_edits.records, trackId);
  if (records.length === 0) return null;

  const editable = canApplyPass12(projectPath, guestMode, shareCapabilities);
  const actor = guestMode ? "guest" : "host";
  const trackLabelById = new Map(
    project.tracks.map((track) => [track.id, track.label || track.id]),
  );

  const onRestore = async (recordId: string) => {
    setFailed(null);
    setBusyId(recordId);
    try {
      const result = await restoreTrackAutoEdit(recordId);
      if (result.status === "disabled") {
        setFailed({ trackId, reason: result.reason });
      }
    } finally {
      setBusyId(null);
    }
  };

  return {
    id: "automaticEdits",
    title: "Automatic edits",
    rows: [
      ...records.map((record) => {
        const title = appliedEditTitle(record);
        const detail = trackAutoEditDetail(record, trackId, trackLabelById);
        const plan = trackAutoEditRestorePlan(record, actor);
        return {
          id: `auto-edit-${record.id}`,
          control: (
            <div data-auto-edit-id={record.id}>
              <p className="sys-inspector-note">{title}</p>
              {detail ? <p className="sys-inspector-note">{detail}</p> : null}
              {!editable ? (
                <p className="sys-inspector-note">{EDITING_OFF_REASON}</p>
              ) : plan.kind === "disabled" ? (
                <>
                  <p className="sys-inspector-note">{plan.reason}</p>
                  <Button
                    disabledReason={plan.reason}
                    aria-label={`Restore ${title}`}
                  >
                    Restore
                  </Button>
                </>
              ) : (
                <Button
                  disabledReason={busyId !== null ? BUSY_REASON : undefined}
                  aria-label={`Restore ${title}`}
                  onClick={() => void onRestore(record.id)}
                >
                  Restore
                </Button>
              )}
            </div>
          ),
        };
      }),
      ...(failed?.trackId === trackId
        ? [
            {
              id: "auto-edit-error",
              control: <InlineError message={failed.reason} />,
            },
          ]
        : []),
    ],
  };
}
