import type { DiagnosticsOutboxEntry, DiagnosticsOutboxState } from "../api";

export type HelpNotice = {
  attempt: number;
  message: string;
  tone: "status" | "error";
};

export type HelpCopyKind = "reference" | "issue";

export type HelpCopyFeedback = {
  scope: string;
  attempt: number;
  message: string;
  tone: "status" | "error";
};

export const OUTBOX_STATE_LABELS: Record<DiagnosticsOutboxState, string> = {
  saved: "Saved on this computer",
  sending: "Sending",
  received: "Report received",
  published: "Published",
  uncertain: "Could not confirm submission",
  needs_attention: "Needs attention",
  expired: "Expired",
  cancelled: "Cancelled",
};

export function formatReportDate(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  const two = (part: number) => String(part).padStart(2, "0");
  return `${parsed.getFullYear()}-${two(parsed.getMonth() + 1)}-${two(parsed.getDate())}`;
}

export function outboxDetailText(entry: DiagnosticsOutboxEntry): string | null {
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
