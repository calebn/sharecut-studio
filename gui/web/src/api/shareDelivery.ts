import { isShareProjectKey } from "../shareMode";
import type {
  HostRecordInviteDeliveryResponse,
  HostShareQrResponse,
} from "../types/shares";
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

/** Deliver a verified HTTPS keyed recording-room invite (`#e2ee=...`) and QR code. */
export async function deliverHostRecordInvite(
  projectPath: string,
  options?: {
    role?: "guest" | "producer";
    publicBaseUrl?: string;
    lanHost?: string;
    lanPort?: number;
    tls?: boolean;
    reuseExisting?: boolean;
    createIfMissing?: boolean;
    withVideo?: boolean;
  },
): Promise<HostRecordInviteDeliveryResponse> {
  if (isShareProjectKey(projectPath)) {
    throw new Error("Share management is not available for shared guests");
  }
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/shares/deliver-record" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: projectPath,
        role: options?.role ?? "guest",
        public_base_url: options?.publicBaseUrl,
        lan_host: options?.lanHost,
        lan_port: options?.lanPort ?? 8765,
        tls: options?.tls ?? true,
        reuse_existing: options?.reuseExisting ?? true,
        create_if_missing: options?.createIfMissing ?? true,
        with_video: options?.withVideo ?? false,
      }),
    },
  );
  return res.json() as Promise<HostRecordInviteDeliveryResponse>;
}
