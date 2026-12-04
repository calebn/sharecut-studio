import { apiFetch, HOST_KEY } from "./http";

export type DistributionMetadata = {
  support_url: string;
  report_available: boolean;
  pending_reports_count?: number;
  privacy_url: string;
  repository_url: string;
  release_manifest_url: string | null;
};

export async function fetchDiagnosticsMeta(): Promise<DistributionMetadata> {
  const res = await apiFetch(HOST_KEY, { host: "/api/diagnostics" });
  return res.json() as Promise<DistributionMetadata>;
}

export type DiagnosticsBundleResult = {
  path: string;
  filename: string;
  support_url: string;
  size_bytes: number;
  files: string[];
  app_version: string;
  created_at: string;
};

export type DiagnosticsSubmitResult = {
  status: string;
  status_url: string;
  support_reference?: string | null;
  issue_url?: string | null;
};

export type DiagnosticsReportStatusResult = {
  status: string;
  issue_url: string | null;
  support_reference?: string | null;
};

export type DiagnosticsOutboxState =
  | "saved"
  | "sending"
  | "received"
  | "published"
  | "uncertain"
  | "needs_attention"
  | "expired"
  | "cancelled";

export type DiagnosticsOutboxEntry = {
  id: string;
  state: DiagnosticsOutboxState;
  queued_at: string;
  expires_at: string;
  updated_at: string;
  app_version: string;
  bundle_size_bytes: number;
  attempts: number;
  has_local_payload: boolean;
  cancelled_in_flight: boolean;
  can_retry: boolean;
  can_cancel: boolean;
  can_discard_local: boolean;
  can_delete: boolean;
  last_error_code: string | null;
  support_reference: string | null;
  status_url: string | null;
  report_status: string | null;
  issue_url: string | null;
  accepted_at: string | null;
  receipt_expires_at: string | null;
};

export type DiagnosticsOutboxList = {
  entries: DiagnosticsOutboxEntry[];
  pending_count: number;
};

export function diagnosticsBundleHref(filename: string): string {
  return `/api/diagnostics/bundle/${encodeURIComponent(filename)}`;
}

export function diagnosticsOutboxBundleHref(entryId: string): string {
  return `/api/diagnostics/outbox/${encodeURIComponent(entryId)}/bundle`;
}

export async function submitDiagnosticsReport(input: {
  filename: string;
  description: string;
  consent: boolean;
}): Promise<DiagnosticsSubmitResult> {
  const res = await apiFetch(
    "",
    { host: "/api/diagnostics/submit" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    },
  );
  return res.json() as Promise<DiagnosticsSubmitResult>;
}

export async function fetchDiagnosticsReportStatus(
  url: string,
): Promise<DiagnosticsReportStatusResult> {
  const res = await apiFetch("", {
    host: `/api/diagnostics/report-status?url=${encodeURIComponent(url)}`,
  });
  return res.json() as Promise<DiagnosticsReportStatusResult>;
}

export async function fetchDiagnosticsOutbox(): Promise<DiagnosticsOutboxList> {
  const res = await apiFetch(HOST_KEY, { host: "/api/diagnostics/outbox" });
  return res.json() as Promise<DiagnosticsOutboxList>;
}

export async function enqueueDiagnosticsOutbox(input: {
  filename: string;
  description: string;
  consent: boolean;
  deferred_consent: boolean;
}): Promise<DiagnosticsOutboxEntry> {
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/diagnostics/outbox" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    },
  );
  return res.json() as Promise<DiagnosticsOutboxEntry>;
}

export async function retryDiagnosticsOutboxEntry(
  entryId: string,
): Promise<DiagnosticsOutboxEntry> {
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/diagnostics/outbox/${encodeURIComponent(entryId)}/retry` },
    { method: "POST" },
  );
  return res.json() as Promise<DiagnosticsOutboxEntry>;
}

export async function cancelDiagnosticsOutboxEntry(
  entryId: string,
): Promise<DiagnosticsOutboxEntry> {
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/diagnostics/outbox/${encodeURIComponent(entryId)}/cancel` },
    { method: "POST" },
  );
  return res.json() as Promise<DiagnosticsOutboxEntry>;
}

export async function discardDiagnosticsOutboxLocal(
  entryId: string,
): Promise<DiagnosticsOutboxEntry> {
  const res = await apiFetch(
    HOST_KEY,
    {
      host: `/api/diagnostics/outbox/${encodeURIComponent(entryId)}/discard-local`,
    },
    { method: "POST" },
  );
  return res.json() as Promise<DiagnosticsOutboxEntry>;
}

export async function deleteDiagnosticsOutboxEntry(
  entryId: string,
): Promise<{ deleted: boolean; id: string }> {
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/diagnostics/outbox/${encodeURIComponent(entryId)}` },
    { method: "DELETE" },
  );
  return res.json() as Promise<{ deleted: boolean; id: string }>;
}

export async function createDiagnosticsBundle(opts?: {
  outDir?: string;
  path?: string;
}): Promise<DiagnosticsBundleResult> {
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/diagnostics/bundle" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        out_dir: opts?.outDir ?? null,
        path: opts?.path ?? null,
      }),
    },
  );
  return res.json() as Promise<DiagnosticsBundleResult>;
}
