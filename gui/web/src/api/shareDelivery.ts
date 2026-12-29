import { isShareProjectKey } from "../shareMode";
import type { HostShareQrResponse } from "../types/shares";
import { apiFetch, HOST_KEY } from "./http";

/** Fetch a host-only QR SVG and live reachability report for an existing share. */
export async function getHostShareQr(
  projectPath: string,
  shareToken: string,
  options?: { probe?: boolean },
): Promise<HostShareQrResponse> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Share management is not available for shared guests");
  }
  const params = new URLSearchParams({ path: projectPath });
  if (options?.probe === false) {
    params.set("probe", "false");
  }
  const res = await apiFetch(HOST_KEY, {
    host: `/api/shares/${encodeURIComponent(shareToken)}/qr?${params.toString()}`,
  });
  return res.json() as Promise<HostShareQrResponse>;
}
