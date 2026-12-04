import {
  type RefObject,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { DiagnosticsBundleResult } from "../api";
import { copyText } from "../record";
import { useDawStore } from "../state/dawStore";
import type { HelpStep } from "../state/types";
import type { SystemIconName } from "../system/icons";
import { SystemIcon } from "../system/SystemIcon";
import { Button, Dialog, InlineError } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";

export type { HelpStep };

export const REPORT_TITLE = "Export diagnostics";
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
}: HelpDialogViewProps) {
  const reportRowRef = useRef<HTMLButtonElement>(null);
  const firstRowRef = useRef<HTMLButtonElement>(null);
  const createRef = useRef<HTMLButtonElement>(null);
  const seen = useRef({ open, step });
  const [shown, setShown] = useState({ open, step, changed: false });
  if (shown.open !== open || shown.step !== step) {
    setShown({ open, step, changed: open && shown.open });
  }
  useEffect(() => {
    const prev = seen.current;
    seen.current = { open, step };
    if (!open || !prev.open || prev.step === step) return;
    const target = (step === "report" ? createRef : reportRowRef).current;
    if (target && !target.disabled) target.focus();
  }, [open, step]);
  const stepRef = useRef(step);
  useLayoutEffect(() => {
    stepRef.current = step;
  }, [step]);
  const initialFocusRef = useMemo(
    () => ({
      get current() {
        const target = (stepRef.current === "report" ? createRef : firstRowRef)
          .current;
        // A busy Export button is disabled and cannot take focus; null lets
        // the Dialog fall back to Close instead of leaving focus on body.
        return target?.disabled ? null : target;
      },
    }),
    [],
  );
  const title = step === "menu" ? "Help" : REPORT_TITLE;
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
    target: typeof copyTarget;
    attempt: number;
    message: string;
    tone: "status" | "error";
  } | null>(null);
  const copyAttempt = useRef(0);
  useLayoutEffect(() => {
    if (!copyTarget) return;
    return () => {
      copyAttempt.current += 1;
    };
  }, [copyTarget]);
  const currentCopy = copyFeedback?.target === copyTarget ? copyFeedback : null;
  const copyValue = async (kind: "reference" | "issue", value: string) => {
    if (!copyTarget) return;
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
    setCopyFeedback({ target: copyTarget, attempt, message, tone });
    if (copyTarget.anchored) {
      useDawStore.getState().announceStatus(message, {
        tone,
        toast: false,
      });
    }
  };

  const rows: {
    label: string;
    icon: SystemIconName;
    onSelect: () => void;
    ref?: RefObject<HTMLButtonElement | null>;
    ariaLabel?: string;
  }[] = [
    {
      label: "Shortcuts and gestures",
      icon: "keyboard",
      onSelect: onOpenShortcuts,
      ref: firstRowRef,
    },
    {
      label: "Report a problem",
      icon: "message-square",
      onSelect: () => onStepChange("report"),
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
        type="button"
        className="sys-icon-btn"
        aria-label="Back"
        title="Back"
        onClick={() => onStepChange("menu")}
      >
        <SystemIcon name="chevron-left" size={16} />
      </button>
    );
  const footer =
    step === "menu" ? undefined : (
      <div className="share-dialog-actions">
        <Button
          ref={createRef}
          variant={bundle ? "default" : "primary"}
          type="button"
          disabledReason={busy ? BUSY_REASON : undefined}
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
              busy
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
    );
  const body = (
    <>
      {step === "menu" ? (
        <ul className="help-sheet-rows" aria-label="Help">
          {rows.map((row) => (
            <li key={row.label}>
              <button
                ref={row.label === "Report a problem" ? reportRowRef : row.ref}
                type="button"
                className="help-sheet-row"
                aria-label={row.ariaLabel}
                onClick={row.onSelect}
              >
                <span className="help-sheet-row-label">
                  <SystemIcon name={row.icon} />
                  {row.label}
                </span>
                <SystemIcon name="chevron-right" />
              </button>
            </li>
          ))}
        </ul>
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
          {copyTarget ? (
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
                    void copyValue("issue", copyTarget.issueUrl as string)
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
            <p>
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
        {!anchorRef && currentCopy ? (
          <span key={currentCopy.attempt}>{currentCopy.message}</span>
        ) : shown.changed ? (
          title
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
