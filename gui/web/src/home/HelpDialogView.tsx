import {
  type RefObject,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { DiagnosticsBundleResult, DiagnosticsOutboxEntry } from "../api";
import { copyText } from "../record";
import { useDawStore } from "../state/dawStore";
import type { HelpStep } from "../state/types";
import type { SystemIconName } from "../system/icons";
import { SystemIcon } from "../system/SystemIcon";
import { Button, Dialog, tip } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { isOff } from "../utils/isOff";
import { HelpReportStepSection } from "./HelpReportStepSection";
import { HelpReportsOutboxSection } from "./HelpReportsOutboxSection";
import {
  type HelpCopyFeedback,
  type HelpCopyKind,
  type HelpNotice,
} from "./helpOutbox";

export type { HelpNotice, HelpStep };

export const REPORT_TITLE = "Export diagnostics";
export const REPORTS_TITLE = "Reports";
export const CREATE_LABEL = "Export";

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
          "button:not([disabled], [aria-disabled='true']), a[href]",
        ) ??
        reportsEmptyActionRef.current ??
        backButtonRef.current;
    } else {
      target =
        prev.step === "reports" ? reportsRowRef.current : reportRowRef.current;
    }
    if (target && !isOff(target)) {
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
      "button:not([disabled], [aria-disabled='true']), a[href]",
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
        return target && isOff(target) ? null : target;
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
  const [copyFeedback, setCopyFeedback] = useState<HelpCopyFeedback | null>(
    null,
  );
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
    kind: HelpCopyKind,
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
        {...tip("Back")}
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
        <HelpReportsOutboxSection
          outboxEntries={outboxEntries}
          outboxLoading={outboxLoading}
          outboxError={outboxError}
          outboxActionId={outboxActionId}
          statusNotice={statusNotice}
          currentCopy={currentCopy}
          reportsListRef={reportsListRef}
          reportsEmptyActionRef={reportsEmptyActionRef}
          deletedIndexRef={deletedIndexRef}
          onOpenReportStep={() => onStepChange("report")}
          onCopyValue={(kind, value, scope) =>
            void copyValue(kind, value, scope)
          }
          onRetryOutbox={onRetryOutbox}
          onCancelOutbox={onCancelOutbox}
          onDiscardLocalOutbox={onDiscardLocalOutbox}
          onDeleteOutbox={onDeleteOutbox}
        />
      ) : (
        <HelpReportStepSection
          error={error}
          bundle={bundle}
          description={description}
          onDescriptionChange={onDescriptionChange}
          consent={consent}
          onConsentChange={onConsentChange}
          submitted={submitted}
          reportStatus={reportStatus}
          supportReference={supportReference}
          reportAvailable={reportAvailable}
          issueHref={issueHref}
          fallbackHref={fallbackHref}
          busy={busy}
          queueing={queueing}
          offlineOffer={offlineOffer}
          onQueueOffline={onQueueOffline}
          onDiscardOfflineOffer={onDiscardOfflineOffer}
          publishedIssueUrl={publishedIssueUrl}
          copyTarget={copyTarget}
          reportCopyScope={reportCopyScope}
          currentCopy={currentCopy}
          onCopyValue={(kind, value, scope) =>
            void copyValue(kind, value, scope)
          }
        />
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
