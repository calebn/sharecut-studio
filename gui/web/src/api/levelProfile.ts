import type { ProfileWarmResult } from "../types/api.generated";
import { hostFetch } from "./documentTransport";

export type ProfileRate = 8000 | 16000;
export type ProfileWarmStatus = ProfileWarmResult["status"];

export async function warmLevelProfile(
  path: string,
  trackId: string,
  sampleRate: ProfileRate,
): Promise<ProfileWarmStatus> {
  try {
    const query = new URLSearchParams({ path });
    const response = await hostFetch(
      `/api/document/level-profile/warm?${query}`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ track_id: trackId, sample_rate: sampleRate }),
      },
    );
    if (!response.ok) return "deferred";
    const result: { status?: unknown } = await response.json();
    return result.status === "ready" || result.status === "unavailable"
      ? result.status
      : "deferred";
  } catch {
    return "deferred";
  }
}
