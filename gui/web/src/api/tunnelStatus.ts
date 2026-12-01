import type { TunnelStatus } from "../types/tunnel";
import { withAbortTimeout } from "../utils/abortTimeout";
import { apiFetch, HOST_KEY } from "./http";

export const TUNNEL_STATUS_TIMEOUT_MS = 4000;

export function loadTunnelStatus(): Promise<TunnelStatus> {
  return withAbortTimeout(
    TUNNEL_STATUS_TIMEOUT_MS,
    "Online sharing didn't answer.",
    async (signal) => {
      const res = await apiFetch(
        HOST_KEY,
        { host: "/api/tunnel/status" },
        { signal },
      );
      return (await res.json()) as TunnelStatus;
    },
  );
}
