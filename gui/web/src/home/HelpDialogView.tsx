import {
  type RefObject,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  type DiagnosticsBundleResult,
  type DiagnosticsOutboxEntry,
  type DiagnosticsOutboxState,
  diagnosticsBundleHref,
  diagnosticsOutboxBundleHref,
} from "../api";
import { copyText } from "../record";
import { useDawStore } from "../state/dawStore";
import type { HelpStep } from "../state/types";
import type { SystemIconName } from "../system/icons";
import { SystemIcon } from "../system/SystemIcon";
import { Button, Dialog, InlineError } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { tip } from "../ui/tip";

export type { HelpStep };

export const REPORT_TITLE = "Export diagnostics";
export const REPORTS_TITLE = "Reports";
export const CREATE_LABEL = "Export";

const OUTBOX_STATE_LABELS: Record<DiagnosticsOutboxState, string> = {
  saved: "Saved on this computer",
  sending: "Sending",
  received: "Report received",
  published: "Published",
  uncertain: "Could not confirm submission",
  needs_attention: "Needs attention",
  expired: "Expired",
  cancelled: "Cancelled",
};

function formatReportDate(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toISOString().slice(0, 10);
}

function outboxDetailText(entry: DiagnosticsOutboxEntry): string | null {
  if (entry.cancelled_in_flight && entry.state === "uncertain") {
    return "Cancellation stopped further retries and removed local files. Because upload had already started, the report may already have been accepted or published and cannot be deleted remotely.";
  }
  if (entry.state === "expired") {
    return "Expired after 7 days before it could be sent. Local files were removed.";
  }
  if (entry.state === "cancelled") {
    return "Pending upload cancelled and local files removed.";
  }
  if (entry.state === "received") {
    if (entry.report_status === "failed") {
      return "Report publication failed. Contact support with your reference.";
    }
    if (entry.report_status === "publish_uncertain") {
      return "Publication could not be confirmed. Check status later or contact support with your reference.";
    }
    return "Waiting to publish.";
  }
  if (entry.state === "needs_attention") {
    switch (entry.last_error_code) {
      case "relay_legacy_unsupported":
        return "This report service does not support automatic offline sending. Save the ZIP and open support instead.";
      case "relay_origin_changed":
        return "The configured report service changed since this report was saved. Save the ZIP or discard the local files.";
      case "outbox_payload_changed":
      case "outbox_payload_missing":
        return "The saved report files could not be verified and were not sent. Export a fresh diagnostics ZIP instead.";
      case "report_idempotency_conflict":
        return "This submission key conflicted with another report. Export a fresh diagnostics ZIP instead.";
      case "report_idempotency_expired":
        return "This submission key expired on the report service. Export a fresh diagnostics ZIP instead.";
      default:
        return "This report could not be submitted automatically. Save the ZIP and open support instead.";
    }
  }
  if (entry.state === "uncertain") {
    return "Upload started, but the reply was lost. ShareCut Studio will check for a receipt on retry using the same key.";
  }
  return null;
}

export type HelpNotice = {
  attempt: number;
  message: string;
  tone: "status" | "error";
};

export type HelpDialogViewProps = {
  open: boolean;
  /** Desktop: the app menu button Help sits under as a popover. Left out, a sheet. */
  anchorRef?: RefObject<HTMLElement | null>;
  onClose: () => void;
  step: HelpStep;
  onStepChange: (step: HelpStep) => void;
  onOpenShortcuts: () => void;
  onOpenGuides: () => void;
  busy: boolean;
  error: string | null;
  bundle: DiagnosticsBundleResult | null;
  description: string;
  onDescriptionChange: (value: string) => void;
  consent: boolean;
  onConsentChange: (value: boolean) => void;
  submitted: string | null;
  reportStatus: string | null;
  supportReference?: string | null;
  issueUrl: string | null;
  reportAvailable: boolean;
  issueHref: string | null;
  fallbackHref: string | null;
  onCreate: () => void;
  onSubmit: () => void;
  offlineOffer?: boolean;
  queueing?: boolean;
  onQueueOffline?: () => void;
  onDiscardOfflineOffer?: () => void;
  pendingReportsCount?: number;
  outboxEntries?: DiagnosticsOutboxEntry[];
  outboxLoading?: boolean;
  outboxError?: string | null;
  outboxActionId?: string | null;
  statusNotice?: HelpNotice | null;
  onRetryOutbox?: (entryId: string) => void;
  onCancelOutbox?: (entryId: string) => void;
  onDiscardLocalOutbox?: (entryId: string) => void;
  onDeleteOutbox?: (entryId: string) => void;
};

export function HelpDialogView({
  open,
  anchorRef,
  onClose,
  step,
  onStepChange,
  onOpenShortcuts,
  onOpenGuides,
  busy,
  error,
  bundle,
  description,
  onDescriptionChange,
  consent,
  onConsentChange,
  submitted,
  reportStatus,
  supportReference = null,
  issueUrl,
  reportAvailable,
  issueHref,
  fallbackHref,
  onCreate,
  onSubmit,
  offlineOffer = false,
  queueing = false,
  onQueueOffline,
  onDiscardOfflineOffer,
  pendingReportsCount = 0,
  outboxEntries = [],
  outboxLoading = false,
  outboxError = null,
  outboxActionId = null,
  statusNotice = null,
  onRetryOutbox,
  onCancelOutbox,
  onDiscardLocalOutbox,
  onDeleteOutbox,
}: HelpDialogViewProps) {
  const reportRowRef = useRef<HTMLButtonElement>(null);
  const reportsRowRef = useRef<HTMLButtonElement>(null);
  const firstRowRef = useRef<HTMLButtonElement>(null);
  const createRef = useRef<HTMLButtonElement>(null);
  const backButtonRef = useRef<HTMLButtonElement>(null);
  const reportsListRef = useRef<HTMLUListElement>(null);
  const reportsEmptyActionRef = useRef<HTMLButtonElement>(null);
  const deletedIndexRef = useRef<number | null>(null);
  const seen = useRef({ open, step });
  const [shown, setShown] = useState({ open, step, changed: false });
  if (shown.open !== open || shown.step !== step) {
    setShown({ open, step, changed: open && shown.open });
  }
  useEffect(() => {
    const prev = seen.current;
    seen.current = { open, step };
    if (!open || !prev.open || prev.step === step) return;
    let target: HTMLElement | null = null;
    if (step === "report") {
      target = createRef.current;
    } else if (step === "reports") {
      target =
        reportsListRef.current?.querySelector<HTMLElement>(
          "button:not([disabled]), a[href]",
        ) ??
        reportsEmptyActionRef.current ??
        backButtonRef.current;
    } else {
      target =
        prev.step === "reports" ? reportsRowRef.current : reportRowRef.current;
    }
    if (target && !(target instanceof HTMLButtonElement && target.disabled)) {
      target.focus();
    }
  }, [open, step]);

  // Restore focus after deleting a report row so focus never falls back to body.
  const entryCount = outboxEntries.length;
  useEffect(() => {
    if (!open || step !== "reports" || deletedIndexRef.current === null) return;
    const deletedIndex = deletedIndexRef.current;
    deletedIndexRef.current = null;
    if (entryCount === 0) {
      (reportsEmptyActionRef.current ?? backButtonRef.current)?.focus();
      return;
    }
    const items = reportsListRef.current?.querySelectorAll(
      "li.help-report-card",
    );
    if (!items || items.length === 0) {
      backButtonRef.current?.focus();
      return;
    }
    const nextItem = items[Math.min(deletedIndex, items.length - 1)];
    const focusable = nextItem?.querySelector<HTMLElement>(
      "button:not([disabled]), a[href]",
    );
    (focusable ?? backButtonRef.current)?.focus();
  }, [open, step, entryCount]);

  const stepRef = useRef(step);
  useLayoutEffect(() => {
    stepRef.current = step;
  }, [step]);
  const initialFocusRef = useMemo(
    () => ({
      get current() {
        const target =
          stepRef.current === "report"
            ? createRef.current
            : stepRef.current === "reports"
              ? (reportsEmptyActionRef.current ?? backButtonRef.current)
              : firstRowRef.current;
        // A busy Export button is disabled and cannot take focus; null lets
        // the Dialog fall back to Close instead of leaving focus on body.
        return target instanceof HTMLButtonElement && target.disabled
          ? null
          : target;
      },
    }),
    [],
  );
  const title =
    step === "menu"
      ? "Help"
      : step === "reports"
        ? REPORTS_TITLE
        : REPORT_TITLE;
  const activeReference =
    open && step === "report" && submitted && supportReference
      ? supportReference
      : null;
  const publishedIssueUrl =
    open && step === "report" && submitted && reportStatus === "published"
      ? issueUrl
      : null;
  const copyTarget = useMemo(
    () =>
      submitted && (activeReference || publishedIssueUrl)
        ? {
            supportReference: activeReference,
            issueUrl: publishedIssueUrl,
            submitted,
            anchored: Boolean(anchorRef),
          }
        : null,
    [activeReference, publishedIssueUrl, submitted, anchorRef],
  );
  const [copyFeedback, setCopyFeedback] = useState<{
    scope: string;
    attempt: number;
    message: string;
    tone: "status" | "error";
  } | null>(null);
  const copyAttempt = useRef(0);
  const reportCopyScope = copyTarget
    ? `report:${copyTarget.submitted}:${copyTarget.supportReference ?? ""}:${copyTarget.issueUrl ?? ""}`
    : null;
  const activeScope = step === "reports" ? "reports" : reportCopyScope;
  useLayoutEffect(() => {
    if (!activeScope) return;
    return () => {
      copyAttempt.current += 1;
    };
  }, [activeScope]);

  const currentCopy =
    copyFeedback && copyFeedback.scope === activeScope ? copyFeedback : null;

  const copyValue = async (
    kind: "reference" | "issue",
    value: string,
    scope: string,
  ) => {
    const attempt = ++copyAttempt.current;
    let result: "copied" | "failed";
    try {
      await copyText(value);
      result = "copied";
    } catch {
      result = "failed";
    }
    if (attempt !== copyAttempt.current) return;
    const message =
      kind === "reference"
        ? result === "copied"
          ? "Reference copied."
          : "Couldn't copy the reference. Select the reference above to copy it."
        : result === "copied"
          ? "Issue link copied."
          : "Couldn't copy the issue link. Open the published issue to copy its address.";
    const tone = result === "failed" ? "error" : "status";
    setCopyFeedback({ scope, attempt, message, tone });
    if (anchorRef) {
      useDawStore.getState().announceStatus(message, {
        tone,
        toast: false,
      });
    }
  };

  // Announce outbox action status once on anchored desktop popover via shell status region.
  const announcedNoticeRef = useRef<number | null>(null);
  useEffect(() => {
    if (!open || !anchorRef || !statusNotice) return;
    if (announcedNoticeRef.current === statusNotice.attempt) return;
    announcedNoticeRef.current = statusNotice.attempt;
    useDawStore.getState().announceStatus(statusNotice.message, {
      tone: statusNotice.tone,
      toast: false,
    });
  }, [open, anchorRef, statusNotice]);

  const rows: {
    label: string;
    icon: SystemIconName;
    onSelect: () => void;
    ref?: RefObject<HTMLButtonElement | null>;
    ariaLabel?: string;
    badge?: number;
  }[] = [
    {
      label: "Commands and shortcuts",
      icon: "keyboard",
      onSelect: onOpenShortcuts,
      ref: firstRowRef,
    },
    {
      label: "Report a problem",
      icon: "message-square",
      onSelect: () => onStepChange("report"),
      ref: reportRowRef,
    },
    {
      label: REPORTS_TITLE,
      icon: "inbox",
      onSelect: () => onStepChange("reports"),
      ref: reportsRowRef,
      badge: pendingReportsCount > 0 ? pendingReportsCount : undefined,
      ariaLabel:
        pendingReportsCount > 0
          ? `${REPORTS_TITLE}, ${pendingReportsCount} pending`
          : undefined,
    },
    {
      label: "Guides",
      icon: "book-open",
      onSelect: onOpenGuides,
      ariaLabel: "Guides, opens in a new tab",
    },
  ];

  const back =
    step === "menu" ? undefined : (
      <button
        ref={backButtonRef}
        type="button"
        className="sys-icon-btn"
        aria-label="Back"
        onClick={() => onStepChange("menu")}
        {...tip({ text: "Back", drawnOnly: true })}
      >
        <SystemIcon name="chevron-left" size={16} />
      </button>
    );

  const footer =
    step === "report" ? (
      <div className="share-dialog-actions">
        <Button
          ref={createRef}
          variant={bundle ? "default" : "primary"}
          type="button"
          disabledReason={busy || queueing ? BUSY_REASON : undefined}
          aria-busy={busy || undefined}
          onClick={onCreate}
        >
          {busy ? "Exporting…" : CREATE_LABEL}
        </Button>
        {reportAvailable && bundle ? (
          <Button
            variant="primary"
            type="button"
            disabledReason={
              busy || queueing
                ? BUSY_REASON
                : submitted
                  ? "This report is already submitted."
                  : description.trim().length < 10
                    ? "Describe the problem in at least 10 characters to submit."
                    : !consent
                      ? "Agree to the upload to submit."
                      : undefined
            }
            onClick={onSubmit}
          >
            {busy ? "Submitting…" : "Submit report"}
          </Button>
        ) : null}
      </div>
    ) : undefined;

  const liveAnnouncement = (() => {
    if (!anchorRef) {
      if (currentCopy) {
        return {
          key: `copy-${currentCopy.attempt}`,
          text: currentCopy.message,
        };
      }
      if (step === "reports" && statusNotice) {
        return {
          key: `notice-${statusNotice.attempt}`,
          text: statusNotice.message,
        };
      }
    }
    if (shown.changed) {
      return { key: `step-${step}`, text: title };
    }
    return null;
  })();

  const body = (
    <>
      {step === "menu" ? (
        <ul className="help-sheet-rows" aria-label="Help">
          {rows.map((row) => (
            <li key={row.label}>
              <button
                ref={row.ref}
                type="button"
                className="help-sheet-row"
                aria-label={row.ariaLabel}
                onClick={row.onSelect}
              >
                <span className="help-sheet-row-label">
                  <SystemIcon name={row.icon} />
                  {row.label}
                </span>
                <span className="help-sheet-row-trail">
                  {row.badge !== undefined ? (
                    <span className="help-sheet-row-badge" aria-hidden="true">
                      {row.badge}
                    </span>
                  ) : null}
                  <SystemIcon name="chevron-right" />
                </span>
              </button>
            </li>
          ))}
        </ul>
      ) : step === "reports" ? (
        <div className="share-dialog-body stack">
          <p className="host-mcp-lead">
            Saved reports waiting to send on this computer and recent receipts.
            Pending reports expire after 7 days.
          </p>
          {outboxLoading && outboxEntries.length === 0 ? (
            <p className="help-report-meta">Loading reports…</p>
          ) : outboxEntries.length === 0 ? (
            <div className="stack">
              <p className="help-report-meta">
                No saved reports on this computer.
              </p>
              <div className="help-report-actions">
                <Button
                  ref={reportsEmptyActionRef}
                  type="button"
                  onClick={() => onStepChange("report")}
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
                const showReference =
                  accepted && Boolean(entry.support_reference);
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
                      <span className="help-report-meta">
                        v{entry.app_version}
                      </span>
                    </div>
                    <p className="help-report-meta">
                      Created {formatReportDate(entry.queued_at)} ·{" "}
                      {expiryLabel}
                    </p>
                    {detail ? (
                      <p className="help-report-detail">{detail}</p>
                    ) : null}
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
                            void copyValue(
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
                              void copyValue(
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
          {currentCopy ? (
            <p
              className={
                currentCopy.tone === "error"
                  ? "inline-error pipeline-error"
                  : "share-dialog-status"
              }
            >
              {currentCopy.message}
            </p>
          ) : statusNotice ? (
            <p
              className={
                statusNotice.tone === "error"
                  ? "inline-error pipeline-error"
                  : "share-dialog-status"
              }
            >
              {statusNotice.message}
            </p>
          ) : null}
          <div className="share-dialog-live">
            <InlineError message={outboxError} />
          </div>
        </div>
      ) : (
        <div className="share-dialog-body stack">
          <p className="host-mcp-lead">
            Includes logs and settings. No audio, transcripts or project files.
            Nothing is uploaded when you create it.
          </p>
          {bundle ? (
            <div className="stack" role="status" aria-live="polite">
              <p>
                Saved to <code>{bundle.path}</code>
              </p>
              <p>
                Bundle size: {(bundle.size_bytes / 1024).toFixed(1)} KiB. App
                version: {bundle.app_version}.
              </p>
              <details>
                <summary>Preview what's included</summary>
                <ul>
                  {bundle.files.map((file) => (
                    <li key={file}>{file}</li>
                  ))}
                </ul>
              </details>
              <label htmlFor="report-description">Describe the problem</label>
              <p id="report-description-hint">
                Enter at least 10 characters to submit a report.
              </p>
              <textarea
                id="report-description"
                aria-describedby="report-description-hint"
                value={description}
                maxLength={4000}
                onChange={(event) => onDescriptionChange(event.target.value)}
              />
              {reportAvailable ? (
                <label>
                  <input
                    type="checkbox"
                    checked={consent}
                    onChange={(event) => onConsentChange(event.target.checked)}
                  />
                  I agree to upload my description and diagnostics ZIP. Both
                  will be publicly accessible; the ZIP link expires after 30
                  days.
                </label>
              ) : null}
              {submitted ? (
                <p>
                  {reportStatus === "failed"
                    ? "Report publication failed. Download the ZIP and contact support. "
                    : reportStatus === "publish_uncertain"
                      ? "Publication could not be confirmed. Check publication status later, or save the ZIP and contact support. "
                      : reportStatus === "published"
                        ? "Report published. "
                        : supportReference
                          ? "Report received. Waiting to publish. "
                          : "Report queued for publication. "}
                  <a href={submitted} target="_blank" rel="noreferrer">
                    Check publication status
                  </a>
                  .{" "}
                  {publishedIssueUrl ? (
                    <a
                      href={publishedIssueUrl}
                      target="_blank"
                      rel="noreferrer"
                    >
                      Open published issue
                    </a>
                  ) : null}
                </p>
              ) : null}
              <p>
                If submission is unavailable, reveal the zip in your file
                manager (macOS Downloads: Option-Command-L) and attach it to the
                support request. The bundle is not sent anywhere until you
                attach it.
              </p>
            </div>
          ) : null}
          {offlineOffer && bundle && !submitted ? (
            <div className="help-offline-offer stack">
              <p className="help-report-detail">
                You&apos;re offline or the report service couldn&apos;t be
                reached. Send this report when ShareCut Studio is running and
                can connect? Your description and diagnostics ZIP will be public
                if accepted. Pending reports are kept on this computer for up to
                7 days; the public ZIP and status expire 30 days after
                acceptance, and the GitHub issue may remain.
              </p>
              <div className="help-report-actions">
                {onQueueOffline ? (
                  <Button
                    variant="primary"
                    type="button"
                    disabledReason={
                      busy || queueing
                        ? BUSY_REASON
                        : description.trim().length < 10
                          ? "Describe the problem in at least 10 characters to save."
                          : !consent
                            ? "Agree to the upload to save."
                            : undefined
                    }
                    aria-busy={queueing || undefined}
                    onClick={onQueueOffline}
                  >
                    {queueing ? "Saving…" : "Send when online"}
                  </Button>
                ) : null}
                <a
                  href={diagnosticsBundleHref(bundle.filename)}
                  download={bundle.filename}
                  className="help-action-link"
                >
                  Save diagnostics ZIP
                </a>
                {onDiscardOfflineOffer ? (
                  <Button
                    type="button"
                    disabledReason={queueing ? BUSY_REASON : undefined}
                    onClick={onDiscardOfflineOffer}
                  >
                    Discard
                  </Button>
                ) : null}
              </div>
            </div>
          ) : null}
          {copyTarget && reportCopyScope ? (
            <div className="stack">
              {copyTarget.supportReference ? (
                <p>
                  Reference: <code>{copyTarget.supportReference}</code>
                </p>
              ) : null}
              {copyTarget.supportReference ? (
                <Button
                  type="button"
                  onClick={() =>
                    void copyValue(
                      "reference",
                      copyTarget.supportReference as string,
                      reportCopyScope,
                    )
                  }
                >
                  Copy reference
                </Button>
              ) : null}
              {copyTarget.issueUrl ? (
                <Button
                  type="button"
                  onClick={() =>
                    void copyValue(
                      "issue",
                      copyTarget.issueUrl as string,
                      reportCopyScope,
                    )
                  }
                >
                  Copy issue link
                </Button>
              ) : null}
              {currentCopy ? (
                <p
                  className={
                    currentCopy.tone === "error"
                      ? "inline-error pipeline-error"
                      : "share-dialog-status"
                  }
                >
                  {currentCopy.message}
                </p>
              ) : null}
            </div>
          ) : null}
          {issueHref ? (
            <p className="help-support-link">
              <a
                href={fallbackHref ?? undefined}
                target="_blank"
                rel="noreferrer"
              >
                Open support
              </a>
            </p>
          ) : null}
          <div className="share-dialog-live">
            <InlineError message={error} />
          </div>
        </div>
      )}
      <p className="sr-only" role="status">
        {liveAnnouncement ? (
          <span key={liveAnnouncement.key}>{liveAnnouncement.text}</span>
        ) : (
          ""
        )}
      </p>
    </>
  );
  const frame = {
    open,
    onClose,
    title,
    panelClassName: "help-sheet-panel",
    headerStart: back,
    footer,
    initialFocusRef,
  };

  return anchorRef ? (
    <Dialog
      {...frame}
      anchor={{
        reason:
          "On desktop Help is a popover under the app menu button that opened it (DLG-HELP).",
        ref: anchorRef,
        align: "start",
      }}
    >
      {body}
    </Dialog>
  ) : (
    <Dialog {...frame}>{body}</Dialog>
  );
}
