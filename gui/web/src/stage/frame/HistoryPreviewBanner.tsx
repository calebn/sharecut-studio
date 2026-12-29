import { useState } from "react";
import {
  GOING_BACK_REASON,
  goBack,
  goBackReason,
  returnToNow,
} from "../../commands/historyRestore";
import { useDawStore } from "../../state/dawStore";
import { HISTORY_PREVIEW_PLAY_REASON } from "../../state/historyPreviewSlice";
import { useDaw } from "../../state/useDaw";
import { Button, InlineError } from "../../ui";
import { relativeTime } from "../../utils/relativeTime";
import { historyPreviewWarnings } from "./historyPreviewWarnings";

export function HistoryPreviewBanner() {
  const { preview, projectPath, live } = useDaw((s) => ({
    preview: s.historyPreview,
    projectPath: s.projectPath,
    live: s.historyPreviewLive ?? s.project,
  }));
  const [busy, setBusy] = useState(false);
  if (preview === null) return null;
  const age = preview.at ? relativeTime(preview.at, new Date()) : "";
  const data = preview.data;
  const warnings = data
    ? historyPreviewWarnings(
        data.cleared_undone,
        data.comments_removed,
        data.recordings_removed,
        data.camera_places_kept,
      )
    : [];
  const reason = busy
    ? GOING_BACK_REASON
    : goBackReason(preview, live?.history.head_id ?? null);
  const press = () => {
    setBusy(true);
    void goBack(projectPath)
      .catch((error: unknown) =>
        useDawStore
          .getState()
          .announceStatus(
            error instanceof Error ? error.message : String(error),
            { tone: "error" },
          ),
      )
      .finally(() => setBusy(false));
  };
  return (
    <section
      className="history-preview-banner"
      aria-label="Viewing an earlier point"
    >
      <p className="history-preview-title">
        <strong>Viewing: {preview.label}</strong>
        {age ? <span className="history-preview-age"> · {age}</span> : null}
      </p>
      {data && data.summary.length > 0 ? (
        <details className="history-preview-diff">
          <summary>What's different</summary>
          <ul className="history-summary">
            {data.summary.map((line, i) => (
              <li key={`${line}-${i}`}>{line}</li>
            ))}
          </ul>
        </details>
      ) : null}
      {warnings.length > 0 ? (
        <ul className="history-preview-warnings">
          {warnings.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      ) : null}
      <p className="history-preview-note">{HISTORY_PREVIEW_PLAY_REASON}</p>
      <InlineError message={preview.error} />
      <div className="history-preview-actions">
        <Button variant="primary" disabledReason={reason} onClick={press}>
          Go back to this
        </Button>
        <Button onClick={() => returnToNow()}>Return to now</Button>
      </div>
    </section>
  );
}
