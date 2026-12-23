import type { ProfileWarmResult } from "../types/api.generated";
import { hostFetch } from "./documentTransport";

export type ProfileRate = 8000 | 16000;
export type ProfileWarmStatus = ProfileWarmResult["status"];
/** What a warm request came to: the server's answer, or `failed` when there was no usable answer. */
export type ProfileWarmOutcome = ProfileWarmStatus | "failed";

export async function warmLevelProfile(
  path: string,
  trackId: string,
  sampleRate: ProfileRate,
  operationId: string,
): Promise<ProfileWarmOutcome> {
  try {
    const query = new URLSearchParams({ path });
    const response = await hostFetch(
      `/api/document/level-profile/warm?${query}`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          track_id: trackId,
          sample_rate: sampleRate,
          operation_id: operationId,
        }),
      },
    );
    if (!response.ok) return "failed";
    const result: { status?: unknown } = await response.json();
    return result.status === "ready" ||
      result.status === "unavailable" ||
      result.status === "cancelled"
      ? result.status
      : result.status === "deferred"
        ? "deferred"
        : "failed";
  } catch {
    return "failed";
  }
}

export async function cancelLevelProfile(
  path: string,
  operationId: string,
): Promise<boolean> {
  try {
    const response = await hostFetch(
      `/api/document/level-profile/cancel?${new URLSearchParams({ path })}`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ operation_id: operationId }),
      },
    );
    return response.ok && (await response.json()).status === "requested";
  } catch {
    return false;
  }
}
