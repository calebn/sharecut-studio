import { type DiagnosticsBundleResult, diagnosticsBundleHref } from "../api";
import { Button, InlineError } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import type { HelpCopyFeedback, HelpCopyKind } from "./helpOutbox";

export type HelpReportStepSectionProps = {
  error: string | null;
  bundle: DiagnosticsBundleResult | null;
  description: string;
  onDescriptionChange: (value: string) => void;
  consent: boolean;
  onConsentChange: (value: boolean) => void;
  submitted: string | null;
  reportStatus: string | null;
  supportReference: string | null;
  reportAvailable: boolean;
  issueHref: string | null;
  fallbackHref: string | null;
  busy: boolean;
  queueing: boolean;
  offlineOffer: boolean;
  onQueueOffline?: () => void;
  onDiscardOfflineOffer?: () => void;
  publishedIssueUrl: string | null;
  copyTarget: {
    supportReference: string | null;
    issueUrl: string | null;
  } | null;
  reportCopyScope: string | null;
  currentCopy: HelpCopyFeedback | null;
  onCopyValue: (kind: HelpCopyKind, value: string, scope: string) => void;
};

export function HelpReportStepSection({
  error,
  bundle,
  description,
  onDescriptionChange,
  consent,
  onConsentChange,
  submitted,
  reportStatus,
  supportReference,
  reportAvailable,
  issueHref,
  fallbackHref,
  busy,
  queueing,
  offlineOffer,
  onQueueOffline,
  onDiscardOfflineOffer,
  publishedIssueUrl,
  copyTarget,
  reportCopyScope,
  currentCopy,
  onCopyValue,
}: HelpReportStepSectionProps) {
  return (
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
            <label className="help-report-consent">
              <input
                type="checkbox"
                checked={consent}
                onChange={(event) => onConsentChange(event.target.checked)}
              />
              <span>
                I agree to upload my description and diagnostics ZIP. Both will
                be publicly accessible; the ZIP link expires after 30 days.
              </span>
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
                <a href={publishedIssueUrl} target="_blank" rel="noreferrer">
                  Open published issue
                </a>
              ) : null}
            </p>
          ) : null}
          <p>
            If submission is unavailable, reveal the zip in your file manager
            (macOS Downloads: Option-Command-L) and attach it to the support
            request. The bundle is not sent anywhere until you attach it.
          </p>
        </div>
      ) : null}
      {offlineOffer && bundle && !submitted ? (
        <div className="help-offline-offer stack">
          <p className="help-report-detail">
            You&apos;re offline or the report service couldn&apos;t be reached.
            Send this report when ShareCut Studio is running and can connect?
            Your description and diagnostics ZIP will be public if accepted.
            Pending reports are kept on this computer for up to 7 days; the
            public ZIP and status expire 30 days after acceptance, and the
            GitHub issue may remain.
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
                onCopyValue(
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
                onCopyValue(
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
          <a href={fallbackHref ?? undefined} target="_blank" rel="noreferrer">
            Open support
          </a>
        </p>
      ) : null}
      <div className="share-dialog-live">
        <InlineError message={error} />
      </div>
    </div>
  );
}
