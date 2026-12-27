/**
 * `GET /api/tunnel/status`: re-exports and aliases the generated wire types from
 * `api.generated.ts`, alongside the UI-narrowed literal unions for `limit`,
 * `video_budget`, and `reason_code`.
 */
export type {
  FailureKind as TunnelReasonKind,
  TunnelPhase,
  TunnelState,
  TunnelStatusResponse,
  TunnelStatusResponse as TunnelStatus,
} from "./api.generated";

/** Why a failure happened, when `reason_kind` alone cannot say. Absent in older status files. */
export type TunnelReasonCode = "relay_older";

/** What the sharing service holds back while online sharing is connected. */
export type TunnelLimit = "shares" | "bandwidth";

/** How much of the month guest review video has left: `low` soon pauses it, `spent` has. */
export type VideoBudget = "low" | "spent";
