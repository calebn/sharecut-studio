import {
  type RefObject,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import {
  cancelDiagnosticsOutboxEntry,
  createDiagnosticsBundle,
  type DiagnosticsBundleResult,
  type DiagnosticsOutboxEntry,
  deleteDiagnosticsOutboxEntry,
  discardDiagnosticsOutboxLocal,
  enqueueDiagnosticsOutbox,
  fetchDiagnosticsMeta,
  fetchDiagnosticsOutbox,
  fetchDiagnosticsReportStatus,
  retryDiagnosticsOutboxEntry,
  submitDiagnosticsReport,
} from "../api";
import { noAnswerStatus } from "../guestLoadFailure";
import type { HelpStep } from "../state/types";
import { ApiError, errorMessage } from "../utils/apiError";
import { useStableCallback } from "../utils/useStableCallback";
import { HelpDialogView, type HelpNotice } from "./HelpDialogView";

const BUNDLE_WRITE_FAILED_CODE = "bundle_write_failed";
const PENDING_STATES = new Set(["saved", "sending", "uncertain"]);

function countPending(entries: DiagnosticsOutboxEntry[]): number {
  return entries.filter((entry) => PENDING_STATES.has(entry.state)).length;
}

/** Fixed words, never the server's text: it can carry a path. */
function exportFailureSentence(error: unknown): string {
  if (error instanceof ApiError) {
    if (noAnswerStatus(error.status, error.code)) {
      return "ShareCut isn't answering. Check that it is still running on this computer.";
    }
    if (error.code === BUNDLE_WRITE_FAILED_CODE) {
      return "ShareCut couldn't save the diagnostics. Check that this computer has free space, then try again.";
    }
  }
  return "ShareCut couldn't export the diagnostics. Try again.";
}

function shouldOfferOfflineQueue(error: unknown): boolean {
  if (error instanceof ApiError) {
    if (error.code === "report_submission_ambiguous") return false;
    if (
      error.code === "report_relay_unavailable" ||
      error.code === "report_relay_rate_limited"
    ) {
      return true;
    }
    return noAnswerStatus(error.status, error.code);
  }
  return error instanceof TypeError;
}

function submitFailureSentence(error: unknown): string {
  if (error instanceof ApiError) {
    switch (error.code) {
      case "report_submission_ambiguous":
        return "Submission couldn't be confirmed. Try submitting again to check for a receipt, or save the ZIP and contact support.";
      case "report_relay_rate_limited":
        return "Too many reports were sent right now. Wait a moment and try again, or save the ZIP and contact support.";
      case "report_idempotency_conflict":
        return "This submission key was already used for a different report. Export a fresh diagnostics ZIP and try again.";
      case "report_idempotency_expired":
        return "This submission expired. Export a fresh diagnostics ZIP and try again.";
      case "report_relay_unavailable":
        return "Report submission isn't available right now. Try again, or save the ZIP and contact support.";
      case "report_submit_rejected":
      case "report_submit_invalid":
      case "report_description_length":
      case "report_bundle_too_large":
        return "This report couldn't be submitted. Check your description or export a fresh ZIP, then try again.";
      default:
        break;
    }
    if (noAnswerStatus(error.status, error.code)) {
      return "ShareCut isn't answering. Check that it is still running on this computer.";
    }
  }
  return errorMessage(error);
}

function outboxFailureSentence(error: unknown): string {
  if (error instanceof ApiError) {
    switch (error.code) {
      case "outbox_full":
        return "Too many saved reports are waiting on this computer. Cancel or delete an older report in Reports, or save the ZIP and open support.";
      case "outbox_storage_not_private":
        return "ShareCut Studio could not verify private storage on this computer, so this report was not saved. Save the diagnostics ZIP and open support instead.";
      case "relay_legacy_unsupported":
        return "This report service does not support automatic offline sending. Save the diagnostics ZIP and open support instead.";
      case "report_consent_required":
        return "Confirm upload consent before saving this report to send later.";
      case "outbox_entry_not_found":
        return "That saved report is no longer on this computer.";
      case "outbox_invalid_state":
        return "That action is no longer available for this report.";
      default:
        break;
    }
    if (noAnswerStatus(error.status, error.code)) {
      return "ShareCut isn't answering. Check that it is still running on this computer.";
    }
  }
  return "ShareCut couldn't update saved reports. Save the diagnostics ZIP and open support if needed.";
}

type Props = {
  open: boolean;
  anchorRef?: RefObject<HTMLElement | null>;
  onClose: () => void;
  initialStep?: HelpStep;
  onOpenShortcuts?: () => void;
  onOpenGuides?: () => void;
};

export function HelpDialog({
  open,
  anchorRef,
  onClose,
  initialStep = "menu",
  onOpenShortcuts,
  onOpenGuides,
}: Props) {
  const [step, setStep] = useState<HelpStep>(initialStep);
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) setStep(initialStep);
  }
  const [session, setSession] = useState({ open, epoch: 0 });
  const [busy, setBusy] = useState(false);
  const [queueing, setQueueing] = useState(false);
  const [offlineOffer, setOfflineOffer] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [bundle, setBundle] = useState<DiagnosticsBundleResult | null>(null);
  const [description, setDescription] = useState("");
  const [consent, setConsent] = useState(false);
  const [submitted, setSubmitted] = useState<string | null>(null);
  const submitting = useRef(false);
  const queueingRef = useRef(false);
  const [reportSent, setReportSent] = useState(false);
  const activeReportUrl = useRef<string | null>(null);
  const requestGeneration = useRef(0);
  const noticeCounter = useRef(0);
  const [reportStatus, setReportStatus] = useState<string | null>(null);
  const [supportReference, setSupportReference] = useState<string | null>(null);
  const [reportAvailable, setReportAvailable] = useState(false);
  const [pendingReportsCount, setPendingReportsCount] = useState(0);
  const [issueUrl, setIssueUrl] = useState<string | null>(null);
  const [supportUrl, setSupportUrl] = useState<string | null>(null);
  const [outboxEntries, setOutboxEntries] = useState<DiagnosticsOutboxEntry[]>(
    [],
  );
  const [outboxLoading, setOutboxLoading] = useState(false);
  const [outboxError, setOutboxError] = useState<string | null>(null);
  const [outboxActionId, setOutboxActionId] = useState<string | null>(null);
  const [statusNotice, setStatusNotice] = useState<HelpNotice | null>(null);

  if (session.open !== open) {
    setSession({ open, epoch: session.epoch + 1 });
    if (!open) {
      setBusy(false);
      setQueueing(false);
      setOfflineOffer(false);
      setError(null);
      setBundle(null);
      if (reportSent) setDescription("");
      setReportSent(false);
      setConsent(false);
      setSubmitted(null);
      setReportStatus(null);
      setSupportReference(null);
      setIssueUrl(null);
      setOutboxError(null);
      setOutboxActionId(null);
      setStatusNotice(null);
    }
  }
  const acceptsSession = useStableCallback(
    (epoch: number) => open && session.epoch === epoch,
  );

  const pushNotice = useCallback(
    (message: string, tone: "status" | "error" = "status") => {
      noticeCounter.current += 1;
      setStatusNotice({
        attempt: noticeCounter.current,
        message,
        tone,
      });
    },
    [],
  );

  useEffect(() => {
    if (!open) {
      requestGeneration.current += 1;
      submitting.current = false;
      queueingRef.current = false;
      activeReportUrl.current = null;
      return;
    }
    let cancelled = false;
    void fetchDiagnosticsMeta()
      .then((meta) => {
        if (!cancelled && acceptsSession(session.epoch)) {
          setSupportUrl(meta.support_url);
          setReportAvailable(meta.report_available);
          setPendingReportsCount(meta.pending_reports_count ?? 0);
        }
      })
      .catch(() => {
        /* link appears after a successful bundle */
      });
    return () => {
      cancelled = true;
    };
  }, [open, session.epoch, acceptsSession]);

  const needsOutboxPoll = outboxEntries.some(
    (entry) =>
      PENDING_STATES.has(entry.state) ||
      (entry.state === "received" &&
        entry.report_status !== "published" &&
        entry.report_status !== "failed"),
  );

  useEffect(() => {
    if (!open || step !== "reports") return;
    let cancelled = false;
    const load = (initial: boolean) => {
      if (initial) setOutboxLoading(true);
      void fetchDiagnosticsOutbox()
        .then((list) => {
          if (!cancelled && acceptsSession(session.epoch)) {
            setOutboxEntries(list.entries);
            setPendingReportsCount(list.pending_count);
            setOutboxError(null);
            setOutboxLoading(false);
          }
        })
        .catch((err: unknown) => {
          if (!cancelled && acceptsSession(session.epoch)) {
            setOutboxError(outboxFailureSentence(err));
            setOutboxLoading(false);
          }
        });
    };
    load(true);
    const timer = window.setInterval(() => {
      if (needsOutboxPoll) load(false);
    }, 5000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [open, step, needsOutboxPoll, session.epoch, acceptsSession]);

  useEffect(() => {
    if (!open || !submitted || issueUrl || reportStatus === "failed") return;
    let cancelled = false;
    const check = () => {
      void fetchDiagnosticsReportStatus(submitted)
        .then((result) => {
          if (
            !cancelled &&
            acceptsSession(session.epoch) &&
            activeReportUrl.current === submitted
          ) {
            setReportStatus(result.status);
            if (result.support_reference) {
              setSupportReference(result.support_reference);
            }
            if (result.status === "published") setIssueUrl(result.issue_url);
          }
        })
        .catch(() => {
          /* keep the status link available */
        });
    };
    check();
    const timer = window.setInterval(check, 5000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [open, submitted, issueUrl, reportStatus, session.epoch, acceptsSession]);

  const onCreate = useCallback(async () => {
    requestGeneration.current += 1;
    const generation = requestGeneration.current;
    submitting.current = false;
    queueingRef.current = false;
    activeReportUrl.current = null;
    setSubmitted(null);
    setOfflineOffer(false);
    setReportStatus(null);
    setSupportReference(null);
    setIssueUrl(null);
    setBundle(null);
    setBusy(true);
    setError(null);
    try {
      const result = await createDiagnosticsBundle();
      if (
        !acceptsSession(session.epoch) ||
        generation !== requestGeneration.current
      ) {
        return;
      }
      setBundle(result);
      setSupportUrl(result.support_url);
    } catch (err) {
      if (
        !acceptsSession(session.epoch) ||
        generation !== requestGeneration.current
      ) {
        return;
      }
      setError(exportFailureSentence(err));
    } finally {
      if (
        acceptsSession(session.epoch) &&
        generation === requestGeneration.current
      ) {
        setBusy(false);
      }
    }
  }, [session.epoch, acceptsSession]);

  const onSubmit = useCallback(async () => {
    if (!bundle || !consent || submitted || submitting.current) return;
    const generation = requestGeneration.current;
    const sentDescription = description;
    submitting.current = true;
    setBusy(true);
    setError(null);
    setOfflineOffer(false);
    setReportStatus(null);
    setSupportReference(null);
    setIssueUrl(null);
    try {
      const result = await submitDiagnosticsReport({
        filename: bundle.filename,
        description,
        consent,
      });
      if (
        !acceptsSession(session.epoch) ||
        generation !== requestGeneration.current
      ) {
        // Clear only the draft that was sent, not one typed since a reopen.
        setDescription((current) =>
          current === sentDescription ? "" : current,
        );
        return;
      }
      activeReportUrl.current = result.status_url;
      setReportSent(true);
      setSubmitted(result.status_url);
      setReportStatus(result.status);
      setSupportReference(result.support_reference ?? null);
      setIssueUrl(
        result.status === "published" ? (result.issue_url ?? null) : null,
      );
    } catch (err) {
      if (
        acceptsSession(session.epoch) &&
        generation === requestGeneration.current
      ) {
        setError(submitFailureSentence(err));
        if (shouldOfferOfflineQueue(err)) {
          setOfflineOffer(true);
        }
      }
    } finally {
      if (
        acceptsSession(session.epoch) &&
        generation === requestGeneration.current
      ) {
        submitting.current = false;
        setBusy(false);
      }
    }
  }, [bundle, consent, description, submitted, session.epoch, acceptsSession]);

  const onQueueOffline = useCallback(async () => {
    if (!bundle || !consent || queueingRef.current) return;
    const generation = requestGeneration.current;
    const sentDescription = description;
    queueingRef.current = true;
    setQueueing(true);
    setError(null);
    try {
      const entry = await enqueueDiagnosticsOutbox({
        filename: bundle.filename,
        description,
        consent,
        deferred_consent: true,
      });
      if (
        !acceptsSession(session.epoch) ||
        generation !== requestGeneration.current
      ) {
        setDescription((current) =>
          current === sentDescription ? "" : current,
        );
        return;
      }
      setReportSent(true);
      setOfflineOffer(false);
      setOutboxEntries((prev) => {
        const next = [entry, ...prev.filter((item) => item.id !== entry.id)];
        setPendingReportsCount(countPending(next));
        return next;
      });
      pushNotice("Report saved on this computer to send when online.");
      setStep("reports");
    } catch (err) {
      if (
        acceptsSession(session.epoch) &&
        generation === requestGeneration.current
      ) {
        setError(outboxFailureSentence(err));
      }
    } finally {
      if (
        acceptsSession(session.epoch) &&
        generation === requestGeneration.current
      ) {
        queueingRef.current = false;
        setQueueing(false);
      }
    }
  }, [bundle, consent, description, session.epoch, acceptsSession, pushNotice]);

  const onDiscardOfflineOffer = useCallback(() => {
    setOfflineOffer(false);
  }, []);

  const updateOutboxEntry = useCallback((updated: DiagnosticsOutboxEntry) => {
    setOutboxEntries((prev) => {
      const next = prev.map((item) =>
        item.id === updated.id ? updated : item,
      );
      setPendingReportsCount(countPending(next));
      return next;
    });
  }, []);

  const onRetryOutbox = useCallback(
    async (entryId: string) => {
      const epoch = session.epoch;
      setOutboxActionId(entryId);
      setOutboxError(null);
      try {
        const updated = await retryDiagnosticsOutboxEntry(entryId);
        if (!acceptsSession(epoch)) return;
        updateOutboxEntry(updated);
        pushNotice("Retry requested.");
      } catch (err) {
        if (!acceptsSession(epoch)) return;
        setOutboxError(outboxFailureSentence(err));
      } finally {
        if (acceptsSession(epoch)) setOutboxActionId(null);
      }
    },
    [session.epoch, acceptsSession, updateOutboxEntry, pushNotice],
  );

  const onCancelOutbox = useCallback(
    async (entryId: string) => {
      const epoch = session.epoch;
      setOutboxActionId(entryId);
      setOutboxError(null);
      try {
        const updated = await cancelDiagnosticsOutboxEntry(entryId);
        if (!acceptsSession(epoch)) return;
        updateOutboxEntry(updated);
        pushNotice(
          updated.cancelled_in_flight
            ? "Stopped further retries and removed local files. Because upload already started, the report may already have been received."
            : "Pending upload cancelled and local files removed.",
        );
      } catch (err) {
        if (!acceptsSession(epoch)) return;
        setOutboxError(outboxFailureSentence(err));
      } finally {
        if (acceptsSession(epoch)) setOutboxActionId(null);
      }
    },
    [session.epoch, acceptsSession, updateOutboxEntry, pushNotice],
  );

  const onDiscardLocalOutbox = useCallback(
    async (entryId: string) => {
      const epoch = session.epoch;
      setOutboxActionId(entryId);
      setOutboxError(null);
      try {
        const updated = await discardDiagnosticsOutboxLocal(entryId);
        if (!acceptsSession(epoch)) return;
        updateOutboxEntry(updated);
        pushNotice("Local report files removed.");
      } catch (err) {
        if (!acceptsSession(epoch)) return;
        setOutboxError(outboxFailureSentence(err));
      } finally {
        if (acceptsSession(epoch)) setOutboxActionId(null);
      }
    },
    [session.epoch, acceptsSession, updateOutboxEntry, pushNotice],
  );

  const onDeleteOutbox = useCallback(
    async (entryId: string) => {
      const epoch = session.epoch;
      setOutboxActionId(entryId);
      setOutboxError(null);
      try {
        await deleteDiagnosticsOutboxEntry(entryId);
        if (!acceptsSession(epoch)) return;
        setOutboxEntries((prev) => {
          const next = prev.filter((item) => item.id !== entryId);
          setPendingReportsCount(countPending(next));
          return next;
        });
        pushNotice("Report removed from list.");
      } catch (err) {
        if (!acceptsSession(epoch)) return;
        setOutboxError(outboxFailureSentence(err));
      } finally {
        if (acceptsSession(epoch)) setOutboxActionId(null);
      }
    },
    [session.epoch, acceptsSession, pushNotice],
  );

  const issueHref = bundle?.support_url ?? supportUrl;
  const fallbackHref =
    issueHref?.includes("github.com/") && issueHref.endsWith("/issues")
      ? `${issueHref}/new?template=bug_report.yml&what-happened=${encodeURIComponent(description)}&version=${encodeURIComponent(bundle?.app_version ?? "")}`
      : issueHref;

  return (
    <HelpDialogView
      open={open}
      anchorRef={anchorRef}
      onClose={onClose}
      step={step}
      onStepChange={setStep}
      onOpenShortcuts={onOpenShortcuts ?? (() => undefined)}
      onOpenGuides={onOpenGuides ?? (() => undefined)}
      busy={busy}
      error={error}
      bundle={bundle}
      description={description}
      onDescriptionChange={setDescription}
      consent={consent}
      onConsentChange={setConsent}
      submitted={submitted}
      reportStatus={reportStatus}
      supportReference={supportReference}
      issueUrl={issueUrl}
      reportAvailable={reportAvailable}
      issueHref={issueHref}
      fallbackHref={fallbackHref}
      onCreate={() => void onCreate()}
      onSubmit={() => void onSubmit()}
      offlineOffer={offlineOffer}
      queueing={queueing}
      onQueueOffline={() => void onQueueOffline()}
      onDiscardOfflineOffer={onDiscardOfflineOffer}
      pendingReportsCount={pendingReportsCount}
      outboxEntries={outboxEntries}
      outboxLoading={outboxLoading}
      outboxError={outboxError}
      outboxActionId={outboxActionId}
      statusNotice={statusNotice}
      onRetryOutbox={(id) => void onRetryOutbox(id)}
      onCancelOutbox={(id) => void onCancelOutbox(id)}
      onDiscardLocalOutbox={(id) => void onDiscardLocalOutbox(id)}
      onDeleteOutbox={(id) => void onDeleteOutbox(id)}
    />
  );
}
