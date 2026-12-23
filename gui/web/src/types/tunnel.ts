/**
 * `GET /api/tunnel/status`: whether guests can reach this computer's links.
 * `not_set_up` is a local-only host (no online sharing settings and no status
 * ever written); the Invite sheet shows nothing for it.
 */
export type TunnelState =
  | "online"
  | "limited"
  | "connecting"
  | "reconnecting"
  | "offline"
  | "off"
  | "not_set_up";

export type TunnelReasonKind =
  | "network"
  | "timeout"
  | "relay closed"
  | "rate limited"
  | "auth"
  | "unavailable"
  | "config"
  | "error";

/** Why a failure happened, when `reason_kind` alone cannot say. Absent in older status files. */
export type TunnelReasonCode = "relay_older";

/** What the sharing service holds back while online sharing is connected. */
export type TunnelLimit = "shares" | "bandwidth";

/** How much of the month guest review video has left: `low` soon pauses it, `spent` has. */
export type VideoBudget = "low" | "spent";

export type TunnelStatus = {
  state: TunnelState;
  reason: string | null;
  reason_kind: TunnelReasonKind | null;
  reason_code?: TunnelReasonCode | null;
  /** Set while `state` is `limited`. */
  limit?: TunnelLimit | null;
  /** Null while there is enough, and on a computer without video. Links open either way. */
  video_budget?: VideoBudget | null;
  /** Where to report a problem; the Help dialog's link. */
  support_url?: string;
  relay_host: string | null;
  public_base_url: string | null;
  share_count: number | null;
  /** Wall-clock seconds (Unix epoch) of the next reconnect try while reconnecting. */
  retry_at: number | null;
};
