import { REVIEW_ROLE_IDS } from "../../types/roles.generated";
import {
  type HostShareQrResponse,
  type HostShareRow,
  listenRowOf,
  REVIEW_ROLES,
  type ShareRole,
} from "../../types/shares";
import type { TunnelStatus } from "../../types/tunnel";
import { ApiError } from "../../utils/apiError";
import { roleCan } from "../../utils/can";
import {
  CLOUD_STORAGE_GUIDE_URL,
  ONLINE_SHARING_GUIDE_URL,
} from "./tunnelStatusCopy";

export type ShareCopyKind = "link" | "mcp";
export type ShareCopiedKey = `${ShareCopyKind}:${string}`;

export function shareCopyKey(
  kind: ShareCopyKind,
  token: string,
): ShareCopiedKey {
  return `${kind}:${token}`;
}

/** What the person chose for the next review link. */
export type ShareChoices = {
  role: ShareRole;
  withMcp: boolean;
  /** The new link plays the current version for good instead of following the latest. */
  freeze: boolean;
};

export const SHARE_DEFAULTS: ShareChoices = {
  role: "commenter",
  withMcp: false,
  freeze: false,
};

export function formatWhen(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

export function roleLabel(row: HostShareRow): string {
  return (
    REVIEW_ROLES.find((r) => r.id === row.docs_role)?.label ??
    row.docs_role ??
    "Review"
  );
}

/** The row's role as one of the three link roles, for its chip. */
export function roleOf(row: HostShareRow): ShareRole {
  return REVIEW_ROLE_IDS.find((id) => id === row.docs_role) ?? "viewer";
}

/** Follows latest or Frozen, the MCP, and the dates, as one line. */
export function reviewMeta(row: HostShareRow): string {
  const parts: string[] = [];
  if (row.paused) parts.push("Updates paused");
  if (row.review_version_label) {
    parts.push(
      row.follow_latest
        ? `Follows latest: ${row.review_version_label}`
        : `Frozen on ${row.review_version_label}`,
    );
  }
  if (row.mcp_url) parts.push("AI assistants allowed");
  if (row.created_at) parts.push(`Created ${formatWhen(row.created_at)}`);
  if (row.last_used_at && row.last_used_at !== row.created_at) {
    parts.push(`Last opened ${formatWhen(row.last_used_at)}`);
  }
  if (row.expires_at) parts.push(`Expires ${formatWhen(row.expires_at)}`);
  return parts.join(" · ");
}

export type RecordRoomGroup = {
  sessionId: string;
  guests: HostShareRow[];
  producers: HostShareRow[];
};

/** When a room was made: its first link's creation time. */
export function roomCreatedAt(room: RecordRoomGroup): string | undefined {
  return room.guests[0]?.created_at ?? room.producers[0]?.created_at;
}

function groupRecordRooms(rows: readonly HostShareRow[]): RecordRoomGroup[] {
  const map = new Map<string, RecordRoomGroup>();
  for (const row of rows) {
    const sid = row.session_id || row.token;
    const existing = map.get(sid) ?? {
      sessionId: sid,
      guests: [],
      producers: [],
    };
    if (row.record_role === "producer") existing.producers.push(row);
    else existing.guests.push(row);
    map.set(sid, existing);
  }
  return [...map.values()];
}

/** What the next listen link is: a Viewer link frozen on the version current when first copied. */
export const LISTEN_CHOICES: ShareChoices = {
  role: "viewer",
  withMcp: false,
  freeze: true,
};

/** The usable rows, split into review links, the listen link and record rooms. */
export function shareRowsOf(rows: readonly HostShareRow[]): {
  review: HostShareRow[];
  listen: HostShareRow | undefined;
  rooms: RecordRoomGroup[];
} {
  const live = rows.filter((row) => row.usable);
  const listen = listenRowOf(live);
  return {
    review: live.filter((row) => row.kind !== "record" && row !== listen),
    listen,
    rooms: groupRecordRooms(live.filter((row) => row.kind === "record")),
  };
}

const PRIVATE_HOST =
  /^(localhost|\[?::1\]?|0\.0\.0\.0|127\.[\d.]+|10\.[\d.]+|192\.168\.[\d.]+|172\.(1[6-9]|2\d|3[01])\.[\d.]+|169\.254\.[\d.]+|[^.]+|.+\.local|.+\.lan|.+\.home\.arpa)$/i;

/**
 * Whether a row says "only people on this network": when online sharing is
 * off, or unset and the link is on this computer or its network. While it is
 * connecting, reconnecting or offline, the status line above says so and a row
 * adds no note.
 */
export function reachOf(
  tunnel: TunnelStatus | null | undefined,
  url: string | null,
): "anywhere" | "network" {
  if (tunnel && tunnel.state !== "not_set_up") {
    return tunnel.state === "off" ? "network" : "anywhere";
  }
  if (!url) return "anywhere";
  try {
    return PRIVATE_HOST.test(new URL(url).hostname) ? "network" : "anywhere";
  } catch {
    return "anywhere";
  }
}

/** Where a failed create leaves the person. */
export type ShareCreateRecovery =
  | { kind: "idle" }
  | { kind: "needs_refresh"; message: string; refreshError: string | null }
  | { kind: "refreshing" }
  | { kind: "retrying" };

/** API error codes whose fix is Refresh mix, with the copy that pairs each with it. */
const REFRESH_MIX_MESSAGES: ReadonlyMap<string, string> = new Map([
  [
    "no_mix",
    "This project has no mix yet. Refresh the mix to create the link.",
  ],
  [
    "stale_mix",
    "The mix preview is out of date. Refresh it before creating a review link.",
  ],
]);

const STALE_MASTER_MESSAGE =
  "The mastered mix is out of date. Export a new master before creating a review link.";

const LISTEN_REFUSAL_BY_CODE: ReadonlyMap<string, string> = new Map([
  ["no_export", "Export the episode first, then make the link."],
  [
    "stale_export",
    "The export needs redoing. Export again, then make the link.",
  ],
  ["export_running", "Wait for the export to finish, then make the link."],
  ["frozen_review_view_unavailable", "This published version isn't available."],
  ["listen_conflicts", "This episode already has a listen link."],
]);

/** What a failed create means: Refresh mix will fix it, only an export will, or it is just an error. */
export function createRecoveryOf(
  err: unknown,
):
  | { kind: "refresh"; message: string }
  | { kind: "stale_master"; message: string }
  | { kind: "error" } {
  if (err instanceof ApiError && err.code) {
    const refresh = REFRESH_MIX_MESSAGES.get(err.code);
    if (refresh) return { kind: "refresh", message: refresh };
    if (err.code === "stale_master") {
      return { kind: "stale_master", message: STALE_MASTER_MESSAGE };
    }
    const listen = LISTEN_REFUSAL_BY_CODE.get(err.code);
    if (listen) return { kind: "stale_master", message: listen };
  }
  return { kind: "error" };
}

const WARNING_ORDER = [
  "relay_at_capacity",
  "online_sharing_not_set_up",
  "object_store_cors",
] as const;

export type ShareLinkWarningCode = (typeof WARNING_ORDER)[number];

/** A note about a link just made that still needs the host: what guests get, and the guide. */
export type ShareLinkWarning = {
  code: ShareLinkWarningCode;
  /** The link it is about. */
  token: string;
  text: string;
  guide: { label: string; href: string };
};

/** Host-facing words for each server warning code. Exported so a test can walk every string. */
export const SHARE_WARNING_COPY: Readonly<
  Record<ShareLinkWarningCode, Pick<ShareLinkWarning, "text" | "guide">>
> = {
  relay_at_capacity: {
    text: "Online sharing has reached its live link limit, so extra links return 503 until a slot frees up or you open an explicit HTTPS link on this network.",
    guide: {
      label: "How online sharing limits work",
      href: ONLINE_SHARING_GUIDE_URL,
    },
  },
  online_sharing_not_set_up: {
    text: "Online sharing isn't set up on this computer, so only people on this network can open this link. Turn on online sharing to reach anyone.",
    guide: {
      label: "How to turn on online sharing",
      href: ONLINE_SHARING_GUIDE_URL,
    },
  },
  object_store_cors: {
    text: "Guests can play this link, but its audio comes through this computer's internet connection, which can be slower. Your cloud storage doesn't let guests' browsers play from it yet.",
    guide: {
      label: "How to set up your cloud storage for guests",
      href: CLOUD_STORAGE_GUIDE_URL,
    },
  },
};

/** The one note to show for a link just made: not set up before slow audio. Slow audio is only for Editor links (Viewer and Commenter guests play the published mix from this computer); unknown codes are ignored. */
export function shareWarning(share: HostShareRow): ShareLinkWarning | null {
  const codes = new Set((share.warnings ?? []).map((w) => w.code));
  if (!roleCan(roleOf(share), "edit")) codes.delete("object_store_cors");
  const code = WARNING_ORDER.find((c) => codes.has(c));
  return code
    ? { code, token: share.token, ...SHARE_WARNING_COPY[code] }
    : null;
}

/** The note to render now: its link is still listed, the surface allows its code, and reach is known. */
export function shownLinkWarning(
  options: ShareOptions,
  token?: string,
): ShareLinkWarning | null {
  const warning = options.linkWarning;
  if (!warning) return null;
  if (token !== undefined && token !== warning.token) return null;
  const row = options.rows.find((r) => r.usable && r.token === warning.token);
  if (!row) return null;
  if (warning.code === "online_sharing_not_set_up") {
    if (options.tunnelPending) return null;
    if (reachOf(options.tunnel, row.url) !== "network") return null;
  }
  return warning;
}

export const ROOM_LINK_COPY = {
  guest: {
    title: "Guest link",
    closed: "Guest invite closed to new guests",
    copyLabel: "Guest link",
    copy: "Copy guest link",
    copied: "Copied guest link",
    replace: "Replace guest invite",
  },
  producer: {
    title: "Producer link",
    closed: "Producer invite closed to new producers",
    copyLabel: "Producer link",
    copy: "Copy producer link",
    copied: "Copied producer link",
    replace: "Replace producer invite",
  },
} as const;

/** Options for creating a new share link. */
export type ShareCreateOptions = {
  /** Use the OS system share sheet (`navigator.share`) after minting, with copy fallback. */
  viaShare?: boolean;
};

/** What the Invite sheet and the Deliver listen link show and do, from the host's flow. */
export type RecordRoomCreateOptions = { readonly withVideo?: boolean };
export type RecordOpts = RecordRoomCreateOptions;

export type ShareOptions = {
  /** Every host share row; the sheet shows the usable ones. */
  rows: readonly HostShareRow[];
  /** False until the first list answers. */
  loaded: boolean;
  /** True while the last list failed; the empty states then say so. */
  listFailed?: boolean;
  /** What the next review link will be: its role, AI assistants and pin. */
  choices: ShareChoices;
  onChoices: (next: ShareChoices) => void;
  /** One action runs at a time; the buttons wait. */
  busy: boolean;
  creatingReview?: boolean;
  listenAction?: "making" | "updating" | null;
  pausingToken?: string | null;
  recovery: ShareCreateRecovery;
  /** The choices of the create that needs Refresh mix. */
  refreshFor: { choices: ShareChoices; listen: boolean } | null;
  error: string | null;
  status: string | null;
  /** The note about the link just made (Invite feedback region; Deliver under the Listen row). */
  linkWarning?: ShareLinkWarning | null;
  /** The copy button that reads Copied for 2 s. */
  copiedKey: ShareCopiedKey | null;
  /** The copy the browser refused: its link is selected for Mod+C. */
  blockedKey: ShareCopiedKey | null;
  /** Online sharing state; null or undefined when the `tunnel.status` feature is unavailable. */
  tunnel?: TunnelStatus | null;
  /** The status is polled and has not answered; claims about reach wait for it. */
  tunnelPending?: boolean;
  /** The status could not be read: one quiet line says so while polling goes on. */
  tunnelUnreadable?: boolean;
  /** Why sharing is unavailable (the command's reason); undefined when it is available. */
  blockedReason?: string;
  /** Mints the link from the click that asks for it; `override` makes the listen link. */
  onCreate: (
    override?: ShareChoices,
    createOptions?: ShareCreateOptions,
  ) => void;
  onRefreshMix: () => void;
  onCopy: (
    kind: ShareCopyKind,
    token: string,
    label: string,
    text: string | null,
  ) => void;
  /** Opens the system share sheet for an existing link, falling back to clipboard copy or selection. */
  onShare?: (
    kind: ShareCopyKind,
    token: string,
    label: string,
    text: string | null,
  ) => void;
  /** `false` when the press was ignored (an earlier end's Undo is still open). `focus` is where Undo returns focus. */
  onStop: (token: string, focus?: () => HTMLElement | null) => boolean | void;
  onPause?: (token: string, paused: boolean) => boolean | void;
  onUpdateListen?: (
    token: string,
    options?: { openBench?: boolean; focusReturn?: () => HTMLElement | null },
  ) => boolean | void;
  onCreateRecord: (options?: RecordRoomCreateOptions) => void;
  onReplaceInvite: (sourceToken: string) => void;
  onEndRoom: (
    sessionId: string,
    focus?: () => HTMLElement | null,
  ) => boolean | void;
  /** Loads a verified HTTPS QR code and reachability check for an existing share. */
  onLoadQr?: (token: string) => Promise<HostShareQrResponse>;
  /** Without it a room has no "Open Record stage" button (the sheet is already over Record). */
  onOpenRecord?: () => void;
};
