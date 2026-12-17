import { isShareProjectKey } from "../shareMode";
import type { ExportEvidence } from "./exportEvidence";
import { apiFetch, HOST_KEY } from "./http";

export type ExportCurrencyKind =
  | "none"
  | "running"
  | "edited"
  | "needs_redoing"
  | "current";

export type ExportMasterQcStatus = {
  failed: boolean;
  too_loud: boolean;
  measured_lufs: number | null;
  measured_true_peak_db: number | null;
  target_lufs: number | null;
  target_true_peak_db: number | null;
  lufs_tolerance_lu: number | null;
  true_peak_tolerance_db: number | null;
  loudness_changed_lufs: number | null;
};

export type DeliverExportStatus = {
  currency: ExportCurrencyKind;
  needs_redoing: boolean;
  marker_only_exporting: boolean;
  export_id: string | null;
  finished_at: string | null;
  applied_settings: ExportEvidence | null;
  master_qc: ExportMasterQcStatus | null;
};

export async function readDeliverExportStatus(
  projectPath: string,
  signal?: AbortSignal,
): Promise<DeliverExportStatus | null> {
  if (!projectPath || isShareProjectKey(projectPath)) return null;
  const res = await apiFetch(
    HOST_KEY,
    {
      host: `/api/export/deliverables/status?path=${encodeURIComponent(projectPath)}`,
    },
    { signal },
  );
  return (await res.json()) as DeliverExportStatus;
}
