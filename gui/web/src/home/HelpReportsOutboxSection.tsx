import type { RefObject } from "react";
import {
  type DiagnosticsOutboxEntry,
  diagnosticsOutboxBundleHref,
} from "../api";
import { Button, InlineError } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import {
  formatReportDate,
  type HelpCopyFeedback,
  type HelpCopyKind,
  type HelpNotice,
  OUTBOX_STATE_LABELS,
  outboxDetailText,
} from "./helpOutbox";

export type HelpReportsOutboxSectionProps = {
  outboxEntries: DiagnosticsOutboxEntry[];
  outboxLoading: boolean;
  outboxError: string | null;
  outboxActionId: string | null;
  statusNotice: HelpNotice | null;
  currentCopy: HelpCopyFeedback | null;
  reportsListRef: RefObject<HTMLUListElement | null>;
  reportsEmptyActionRef: RefObject<HTMLButtonElement | null>;
  deletedIndexRef: RefObject<number | null>;
  onOpenReportStep: () => void;
  onCopyValue: (kind: HelpCopyKind, value: string, scope: string) => void;
  onRetryOutbox?: (entryId: string) => void;
  onCancelOutbox?: (entryId: string) => void;
  onDiscardLocalOutbox?: (entryId: string) => void;
  onDeleteOutbox?: (entryId: string) => void;
};

export function HelpReportsOutboxSection({
  outboxEntries,
  outboxLoading,
  outboxError,
  outboxActionId,
  statusNotice,
  currentCopy,
  reportsListRef,
  reportsEmptyActionRef,
  deletedIndexRef,
  onOpenReportStep,
  onCopyValue,
  onRetryOutbox,
  onCancelOutbox,
  onDiscardLocalOutbox,
  onDeleteOutbox,
}: HelpReportsOutboxSectionProps) {
  const activeNotice = currentCopy ?? statusNotice;

  return (
    <div className="share-dialog-body stack">
      <p className="host-mcp-lead">
        Saved reports waiting to send on this computer and recent receipts.
        Pending reports expire after 7 days.
      </p>
      {outboxLoading && outboxEntries.length === 0 ? (
        <p className="help-report-meta">Loading reports…</p>
      ) : outboxEntries.length === 0 ? (
        <div className="stack">
          <p className="help-report-meta">No saved reports on this computer.</p>
          <div className="help-report-actions">
            <Button
              ref={reportsEmptyActionRef}
              type="button"
              onClick={onOpenReportStep}
            >
              Report a problem
            </Button>
          </div>
        </div>
      ) : (
        <ul
          ref={reportsListRef}
          className="help-reports-list"
          aria-label="Saved reports"
        >
          {outboxEntries.map((entry, index) => {
            const detail = outboxDetailText(entry);
            const accepted =
              entry.state === "received" || entry.state === "published";
            const showReference = accepted && Boolean(entry.support_reference);
            const showIssue =
              entry.state === "published" && Boolean(entry.issue_url);
            const actionBusy = outboxActionId === entry.id;
            const expiryLabel = entry.receipt_expires_at
              ? `Receipt expires ${formatReportDate(entry.receipt_expires_at)}`
              : `Expires ${formatReportDate(entry.expires_at)}`;

            return (
              <li key={entry.id} className="help-report-card">
                <div className="help-report-header">
                  <span className="help-report-state">
                    {OUTBOX_STATE_LABELS[entry.state]}
                  </span>
                  <span className="help-report-meta">v{entry.app_version}</span>
                </div>
                <p className="help-report-meta">
                  Created {formatReportDate(entry.queued_at)} · {expiryLabel}
                </p>
                {detail ? <p className="help-report-detail">{detail}</p> : null}
                {showReference ? (
                  <p className="help-report-detail">
                    Reference: <code>{entry.support_reference}</code>
                  </p>
                ) : null}
                <div className="help-report-actions">
                  {showReference ? (
                    <Button
                      type="button"
                      onClick={() =>
                        onCopyValue(
                          "reference",
                          entry.support_reference as string,
                          "reports",
                        )
                      }
                    >
                      Copy reference
                    </Button>
                  ) : null}
                  {showIssue ? (
                    <>
                      <a
                        href={entry.issue_url as string}
                        target="_blank"
                        rel="noreferrer"
                        className="help-action-link"
                      >
                        Open published issue
                      </a>
                      <Button
                        type="button"
                        onClick={() =>
                          onCopyValue(
                            "issue",
                            entry.issue_url as string,
                            "reports",
                          )
                        }
                      >
                        Copy issue link
                      </Button>
                    </>
                  ) : null}
                  {entry.can_retry && onRetryOutbox ? (
                    <Button
                      type="button"
                      disabledReason={actionBusy ? BUSY_REASON : undefined}
                      onClick={() => onRetryOutbox(entry.id)}
                    >
                      Retry now
                    </Button>
                  ) : null}
                  {entry.has_local_payload ? (
                    <a
                      href={diagnosticsOutboxBundleHref(entry.id)}
                      download={`sharecut-diagnostics-${entry.id}.zip`}
                      className="help-action-link"
                    >
                      Save ZIP
                    </a>
                  ) : null}
                  {entry.can_cancel && onCancelOutbox ? (
                    <Button
                      type="button"
                      disabledReason={actionBusy ? BUSY_REASON : undefined}
                      onClick={() => onCancelOutbox(entry.id)}
                    >
                      Cancel pending upload
                    </Button>
                  ) : null}
                  {entry.can_discard_local && onDiscardLocalOutbox ? (
                    <Button
                      type="button"
                      disabledReason={actionBusy ? BUSY_REASON : undefined}
                      onClick={() => onDiscardLocalOutbox(entry.id)}
                    >
                      Discard local files
                    </Button>
                  ) : null}
                  {entry.can_delete && onDeleteOutbox ? (
                    <Button
                      type="button"
                      disabledReason={actionBusy ? BUSY_REASON : undefined}
                      onClick={() => {
                        deletedIndexRef.current = index;
                        onDeleteOutbox(entry.id);
                      }}
                    >
                      Delete
                    </Button>
                  ) : null}
                </div>
              </li>
            );
          })}
        </ul>
      )}
      {activeNotice ? (
        <p
          className={
            activeNotice.tone === "error"
              ? "inline-error pipeline-error"
              : "share-dialog-status"
          }
        >
          {activeNotice.message}
        </p>
      ) : null}
      <div className="share-dialog-live">
        <InlineError message={outboxError} />
      </div>
    </div>
  );
}
