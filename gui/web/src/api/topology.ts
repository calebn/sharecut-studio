import { isShareProjectKey } from "../shareMode";
import type {
  PairTopologyWire,
  PreviewClipWire,
  TopologyActionWire,
  TopologyFindingWire,
  TopologyPreviewWire,
  TrackTopologyReport,
} from "../types/api.generated";
import { hostFetch } from "./documentTransport";

export type {
  PairTopologyWire,
  PreviewClipWire,
  TopologyActionWire,
  TopologyFindingWire,
  TopologyPreviewWire,
  TrackTopologyReport,
};

export type TopologyQuery = {
  start?: number;
  end?: number;
  signal?: AbortSignal;
};

/**
 * Host-only: classify dialogue track pairs (combined call recordings,
 * duplicates, and bleed) for Prepare (#5839). Returns null for a share key,
 * missing project, or non-ok response.
 */
export async function loadProjectTopology(
  projectPath: string,
  opts?: TopologyQuery,
): Promise<TrackTopologyReport | null> {
  if (!projectPath || isShareProjectKey(projectPath)) return null;
  const params = new URLSearchParams({ path: projectPath });
  if (opts?.start !== undefined) params.set("start", String(opts.start));
  if (opts?.end !== undefined) params.set("end", String(opts.end));
  const res = await hostFetch(`/api/project/topology?${params.toString()}`, {
    signal: opts?.signal,
  });
  if (!res.ok) return null;
  return (await res.json()) as TrackTopologyReport;
}
