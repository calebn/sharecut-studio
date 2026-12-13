import type { ShellBreakpoint } from "../state/types";
import type {
  PresenceCursor,
  PresenceTab,
  PresenceTransport,
  PresenceViewport,
  SessionClient,
} from "../types/session";
import type { StageRole } from "../types/stage";
import { clampToSession } from "../utils/time";
import { MIN_VIEWPORT_SPAN_SEC } from "../utils/timelineZoom.generated";
import { clampZoomPxPerSec } from "../utils/zoom";

import { serverNowMs } from "./clock";

export { serverNowMs } from "./clock";

// The rates a leader plays at: a chosen speed runs 1× to 2×, an L scan up to 4×, and a J reverse scan -1× to -4×. A published rate outside those bounds (a bug, a newer client, a crafted message) is clamped to them, so a follower never plays slower or faster than a leader can (#3816 F6, #3234). `followerPlayRate` caps what a follower's drift correction asks of its player at ±4×.
export const FOLLOW_RATE_MIN = 1;
export const FOLLOW_RATE_MAX = 4;

/** The signed rate a follower plays a leader's published rate at; zero or unusable reads as 1×. */
export function leaderRate(rate: unknown): number {
  if (typeof rate !== "number" || !Number.isFinite(rate) || rate === 0) {
    return 1;
  }
  const mag = Math.min(
    FOLLOW_RATE_MAX,
    Math.max(FOLLOW_RATE_MIN, Math.abs(rate)),
  );
  return rate < 0 ? -mag : mag;
}

/** A follower's signed player rate after drift correction, capped at ±4×. */
export function followerPlayRate(rate: number): number {
  return Math.max(-FOLLOW_RATE_MAX, Math.min(FOLLOW_RATE_MAX, rate));
}

export function expectedPlayheadSec(
  t: PresenceTransport,
  serverNowMs: number,
  durationSec: number,
): number {
  const stampMs = (t.stamped_ns ?? 0) / 1e6;
  if (!Number.isFinite(t.playhead_sec) || !Number.isFinite(durationSec)) {
    return Number.NaN;
  }
  const raw = t.playing
    ? t.playhead_sec + ((serverNowMs - stampMs) / 1000) * leaderRate(t.rate)
    : t.playhead_sec;
  if (!Number.isFinite(raw)) {
    return Number.NaN;
  }
  return clampToSession(raw, durationSec);
}

/**
 * Stamped transport advances between presence frames. Unstamped or invalid
 * transport falls back to its finite playhead or the top-level position.
 */
export function remotePlayheadSec(
  client: Pick<SessionClient, "playhead_sec" | "meta">,
  durationSec: number,
  nowMs = serverNowMs(),
): number | null {
  const transport = client.meta?.transport;
  if (transport?.stamped_ns != null && Number.isFinite(transport.stamped_ns)) {
    const expected = expectedPlayheadSec(
      transport,
      nowMs,
      Number.isFinite(durationSec) ? durationSec : Number.MAX_SAFE_INTEGER,
    );
    if (Number.isFinite(expected)) return expected;
  }
  const raw = [client.meta?.transport?.playhead_sec, client.playhead_sec].find(
    (v): v is number => typeof v === "number" && Number.isFinite(v),
  );
  return raw === undefined ? null : clampToSession(raw, durationSec);
}

export type Correction =
  | { action: "none" }
  | { action: "nudge"; rate: number }
  | { action: "seek"; toSec: number };

const DEFAULTS = { seekAboveMs: 250, nudgeAboveMs: 80, nudgeRate: 0.03 };

export type NudgeClock = { startedAt: number | null };

export function planCorrection(
  localSec: number,
  expectedSec: number,
  opts = DEFAULTS,
  nowMs = Date.now(),
  clock: NudgeClock = { startedAt: null },
): Correction {
  if (!Number.isFinite(localSec) || !Number.isFinite(expectedSec)) {
    return { action: "none" };
  }
  const driftMs = (expectedSec - localSec) * 1000;
  const abs = Math.abs(driftMs);
  if (abs > opts.seekAboveMs) {
    clock.startedAt = null;
    return { action: "seek", toSec: expectedSec };
  }
  if (abs > opts.nudgeAboveMs) {
    if (clock.startedAt == null) {
      clock.startedAt = nowMs;
    } else if (nowMs - clock.startedAt > 1000) {
      clock.startedAt = null;
      return { action: "seek", toSec: expectedSec };
    }
    const sign = driftMs > 0 ? 1 : -1;
    return { action: "nudge", rate: 1 + sign * opts.nudgeRate };
  }
  clock.startedAt = null;
  return { action: "none" };
}

/** Span published before the timeline has been measured. */
const UNMEASURED_VIEWPORT_SPAN_SEC = 60;

/**
 * Relative headroom over `MIN_VIEWPORT_SPAN_SEC` for a clamped span, so float
 * error can never land it under the server's `end - start < min` check
 * (`services/session_sync/commands.py`), which would drop the presence frame.
 */
const VIEWPORT_SPAN_FLOAT_MARGIN = 1e-6;

/**
 * The zoom and scroll that show a leader's viewport here. The leader may zoom
 * past this session's ceiling (another viewport width), so the zoom is clamped
 * to `sessionSec` and the scroll lands on their start at that zoom.
 */
export function viewportToZoomScroll(
  v: PresenceViewport,
  viewportWidthPx: number,
  sessionSec: number,
): { zoomPxPerSec: number; scrollLeft: number } {
  const span = Math.max(MIN_VIEWPORT_SPAN_SEC, v.end_sec - v.start_sec);
  const zoom = clampZoomPxPerSec(viewportWidthPx / span, sessionSec);
  return { zoomPxPerSec: zoom, scrollLeft: Math.max(0, v.start_sec * zoom) };
}

/**
 * The time window a logical scroll and zoom show. A padded fixed-playhead
 * view can scroll before 0: the window shifts to 0 instead of shrinking, so
 * followers keep one zoom and the server never sees a negative end.
 */
export function zoomScrollToViewport(
  scrollLeft: number,
  zoomPxPerSec: number,
  viewportWidthPx: number,
): PresenceViewport {
  const zoom = zoomPxPerSec > 0 ? zoomPxPerSec : 1;
  const span = Math.max(
    MIN_VIEWPORT_SPAN_SEC,
    viewportWidthPx > 0 ? viewportWidthPx / zoom : UNMEASURED_VIEWPORT_SPAN_SEC,
  );
  const start = Math.max(0, scrollLeft / zoom);
  const end = start + span;
  // Float addition can land a hair under the minimum (0.8 − 0.799 <
  // 0.001), and the server would drop the whole presence frame.
  return {
    start_sec: start,
    end_sec:
      end - start < MIN_VIEWPORT_SPAN_SEC
        ? start + MIN_VIEWPORT_SPAN_SEC * (1 + VIEWPORT_SPAN_FLOAT_MARGIN)
        : end,
  };
}

export function isObservingClient(client: {
  meta?: { following?: string | null } | null;
}): boolean {
  return Boolean(client.meta?.following);
}

export function isLiveClient(
  lastSeenNs: number | undefined,
  serverNowMs: number,
  maxAgeMs = 30_000,
): boolean {
  if (lastSeenNs == null) {
    return true;
  }
  const seenMs = lastSeenNs / 1e6;
  return serverNowMs - seenMs <= maxAgeMs;
}

/** Share guests join session sync as `guest-<share id>-<id>` (`review_share._guest_client_id`). */
export const GUEST_CLIENT_ID_PREFIX = "guest-";

export function isGuestClientId(clientId: string): boolean {
  return clientId.startsWith(GUEST_CLIENT_ID_PREFIX);
}

export function isLocalPresenceClient(
  clientId: string,
  localId: string | null,
): boolean {
  if (!localId) {
    return false;
  }
  if (clientId === localId) {
    return true;
  }
  return isGuestClientId(clientId) && clientId.endsWith(`-${localId}`);
}

export function remotePresenceClients<
  T extends { client_id: string; last_seen_ns?: number },
>(clients: T[], localId: string | null, serverNowMs: number): T[] {
  if (!localId) {
    return [];
  }
  return clients.filter(
    (c) =>
      !isLocalPresenceClient(c.client_id, localId) &&
      isLiveClient(c.last_seen_ns, serverNowMs),
  );
}

export function resolveFollowTarget<
  T extends {
    client_id: string;
    last_seen_ns?: number;
    meta?: { following?: string | null } | null;
  },
>(clients: T[], followingClientId: string, nowMs: number): T | null {
  const byId = new Map(clients.map((c) => [c.client_id, c]));
  const seen = new Set<string>();
  let id: string | null = followingClientId;
  while (id) {
    if (seen.has(id)) {
      return null;
    }
    seen.add(id);
    const client = byId.get(id);
    if (!client || !isLiveClient(client.last_seen_ns, nowMs)) {
      return null;
    }
    const next = client.meta?.following;
    if (typeof next === "string" && next) {
      id = next;
      continue;
    }
    return client;
  }
  return null;
}

let programmatic = 0;
let programmaticUi = 0;

export function withProgrammaticScroll(fn: () => void): void {
  programmatic += 1;
  try {
    fn();
  } finally {
    requestAnimationFrame(() => {
      programmatic -= 1;
    });
  }
}

export function isProgrammaticScroll(): boolean {
  return programmatic > 0;
}

export function withProgrammaticUi(fn: () => void): void {
  programmaticUi += 1;
  try {
    fn();
  } finally {
    programmaticUi -= 1;
  }
}

export function isProgrammaticUi(): boolean {
  return programmaticUi > 0;
}

export function setPresenceCursor(cursor: PresenceCursor | null): void {
  cursorSink?.(cursor);
}

type CursorSink = (cursor: PresenceCursor | null) => void;
let cursorSink: CursorSink | null = null;

export function setPresenceCursorSink(sink: CursorSink | null): void {
  cursorSink = sink;
}

export type FollowUiCaps = {
  guestShare: boolean;
  breakpoint: ShellBreakpoint;
  /** What the link opens; a guest without one is taken as an Editor link. */
  role?: StageRole;
};

const HOST_ONLY_TABS: readonly PresenceTab[] = ["history", "pipeline"];

const HOST_ONLY_TAB_SET: ReadonlySet<PresenceTab> = new Set(HOST_ONLY_TABS);

/** Review is the Queue for every role, so a host on `impact` or `tighten` is a place a guest can follow to. */
const GUEST_TABS: readonly PresenceTab[] = [
  "transcript",
  "comments",
  "impact",
  "tighten",
];

export const KNOWN_TABS: ReadonlySet<string> = new Set([
  ...GUEST_TABS,
  ...HOST_ONLY_TABS,
]);

export function tabAvailable(tab: PresenceTab, caps: FollowUiCaps): boolean {
  return !(caps.guestShare && HOST_ONLY_TAB_SET.has(tab));
}

export type FollowDegraded = { tab?: PresenceTab; audition?: "fx" | "raw" };

/** Why a follow is only partial, for the Following pill's tooltip and screen-reader text. */
export function followDetail(
  d: FollowDegraded,
  tabLabel: (t: PresenceTab) => string,
  guest: boolean,
): string | undefined {
  const bits: string[] = [];
  if (guest && d.audition) {
    bits.push("Listening in Mix");
  }
  if (d.tab) {
    bits.push(`in ${tabLabel(d.tab)} (host-only)`);
  }
  if (d.audition) {
    bits.push(`auditioning ${d.audition.toUpperCase()}`);
  }
  return bits.length ? bits.join(" · ") : undefined;
}
