import { REVIEW_ROLE_IDS, type ReviewRole } from "./roles.generated";

export type ShareRole = ReviewRole;

const ROLE_COPY: Record<ShareRole, { label: string; description: string }> = {
  viewer: {
    label: "Viewer",
    description: "Views and plays the project.",
  },
  commenter: {
    label: "Commenter",
    description:
      "Also comments and suggests edits for you or an Editor to approve.",
  },
  editor: {
    label: "Editor",
    description: "Also edits directly and approves or rejects suggestions.",
  },
};

/** Review-link roles, as in Google Docs; each holds the one before it and more. */
export const REVIEW_ROLES: readonly {
  id: ShareRole;
  label: string;
  description: string;
}[] = REVIEW_ROLE_IDS.map((id) => ({ id, ...ROLE_COPY[id] }));

export type HostShareKind = "review" | "record";

export type HostShareWarning = {
  code: string;
  message?: string;
  origin?: string;
  rule?: unknown;
};

export type HostShareRow = {
  token: string;
  url: string | null;
  kind?: HostShareKind;
  docs_role: string | null;
  record_role?: "guest" | "producer" | null;
  session_id?: string | null;
  guest_mode?: string | null;
  mcp_url: string | null;
  usable: boolean;
  invite_closed: boolean | null;
  revoked?: boolean;
  capabilities?: string[];
  review_version_id?: string;
  review_version_label?: string | null;
  follow_latest?: boolean;
  deliver_listen?: boolean;
  /** Set on a link an assistant made; it carries the assistant's limits. */
  minted_by?: string | null;
  paused?: boolean;
  paused_at?: string | null;
  tracked?: boolean;
  older?: boolean;
  created_at?: string;
  last_used_at?: string | null;
  expires_at?: string | null;
  warnings?: HostShareWarning[];
};

export type HostSharesResponse = {
  shares: HostShareRow[];
  public_origin: string;
};

export type ShareRelayCapacity = {
  state: string;
  limit?: string | null;
  share_count?: number | null;
  at_capacity: boolean;
  public_base_url?: string | null;
  summary: string;
};

export type ShareDeliveryCheck = {
  ok: boolean;
  delivery_ready: boolean;
  url?: string | null;
  scheme?: string | null;
  is_https: boolean;
  is_loopback: boolean;
  reachable: boolean;
  http_status?: number | null;
  code: string;
  message: string;
  hint?: string | null;
  relay_capacity: ShareRelayCapacity;
  tls_fingerprint_sha256?: string | null;
};

export type HostShareQrResponse = {
  token: string;
  url?: string | null;
  role?: string | null;
  svg?: string | null;
  delivery: ShareDeliveryCheck;
};

export type HostRecordInviteDeliveryResponse = {
  ok?: boolean | null;
  delivery_ready?: boolean | null;
  has_live_keys?: boolean | null;
  reused_existing_room?: boolean | null;
  session_id?: string | null;
  role?: string | null;
  url?: string | null;
  code?: string | null;
  delivery?: ShareDeliveryCheck | null;
  relay_capacity?: ShareRelayCapacity | null;
  share?: HostShareRow | null;
  qr_text?: string | null;
  qr_svg?: string | null;
  error?: string | null;
  hint?: string | null;
  status?: string | null;
  proposal_ids?: string[] | null;
  summary?: string | null;
  message?: string | null;
  duplicate_of?: string | null;
};

export type HostRecordRoom = {
  session_id: string;
  guest: HostShareRow;
  producer: HostShareRow;
  warning?: string;
  left_behind_message?: string;
};

/** A room the server made. */
export type MintedRecordRoom = HostRecordRoom & {
  /** True when the server could not revoke every earlier room's invite links, so some may still work. */
  linksStale: boolean;
};

/** The one usable tracked Deliver Listen link, if the host has made it. */
export function listenRowOf(
  rows: readonly HostShareRow[],
): HostShareRow | undefined {
  return (
    rows.find((row) => row.usable && row.tracked === true) ??
    rows.find(
      (row) =>
        row.usable &&
        row.tracked === undefined &&
        row.kind !== "record" &&
        row.docs_role === "viewer" &&
        row.follow_latest === false,
    )
  );
}
