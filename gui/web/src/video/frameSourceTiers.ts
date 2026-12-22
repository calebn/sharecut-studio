/**
 * Pure deterministic monitor frame-source tier selector and outward prefetch
 * planner (`D-video-4k-policy`, Spike S2 #6054, VID-07 #6076, VID-08 #6035).
 *
 * Invariants:
 * - Playback NEVER decodes 4K source video in the web monitor.
 * - `proxy_1080p_local` is strictly host-local and NEVER selected when
 *   `isTunnelOrShare === true` (matching `video_cache.py` `local_only`).
 * - Phones and share/tunnel viewers prefer `360p` during playback.
 * - Desktop local playback prefers `540p` (or `1080p_local` only with opt-in).
 * - `paused` and `reframing` promote to `full_res_still` when available.
 * - Fast scrubbing selects `sprite_scrub` when sprite sheets are available.
 */

export type MonitorInteractionMode =
  | "playing"
  | "paused"
  | "scrubbing"
  | "reframing";

export type MonitorDeviceClass = "desktop" | "phone";

export type VideoFrameSourceTier =
  | "proxy_360p"
  | "proxy_540p"
  | "proxy_1080p_local"
  | "full_res_still"
  | "sprite_scrub"
  | "no_camera_slate"
  | "offline_slate";

export type AvailableVideoTiers = {
  readonly proxy360p: boolean;
  readonly proxy540p: boolean;
  readonly proxy1080pLocal: boolean;
  readonly fullResStill: boolean;
  readonly spriteScrub: boolean;
};

export type FrameSourceTierInput = {
  readonly mode: MonitorInteractionMode;
  readonly deviceClass: MonitorDeviceClass;
  readonly isTunnelOrShare: boolean;
  readonly hasCameraMedia: boolean;
  readonly online?: boolean;
  readonly hostLocal1080pOptIn?: boolean;
  /** Pictures on screen at once; many small ones play from the small files. */
  readonly tiles?: number;
  readonly availableTiers: AvailableVideoTiers;
};

export type FrameSourceTierReason =
  | "no_camera_media"
  | "paused_full_res_still"
  | "reframing_full_res_still"
  | "fast_scrub_sprites"
  | "phone_or_tunnel_360p"
  | "many_tiles_360p"
  | "desktop_local_1080p_opt_in"
  | "desktop_540p"
  | "fallback_proxy"
  | "fallback_sprites"
  | "offline_no_cached_source"
  | "waiting_for_proxy";

export type FrameSourceTierDecision = {
  readonly tier: VideoFrameSourceTier;
  readonly reason: FrameSourceTierReason;
  readonly decodesOriginal4K: boolean;
  readonly localOnlyAllowed: boolean;
  /** With `full_res_still`: the playback file that shows a moment without a still. */
  readonly stillFallback?: VideoFrameSourceTier;
};

/** From 5 tiles on, each is small enough for the 360p file. */
const MAX_540P_TILES = 4;

function decision(
  tier: VideoFrameSourceTier,
  reason: FrameSourceTierReason,
  localOnlyAllowed: boolean,
): FrameSourceTierDecision {
  return {
    tier,
    reason,
    decodesOriginal4K: tier === "full_res_still",
    localOnlyAllowed,
  };
}

function selectBestProxy(
  input: FrameSourceTierInput,
  allow1080pLocal: boolean,
): {
  readonly tier: VideoFrameSourceTier;
  readonly reason: FrameSourceTierReason;
} | null {
  const { availableTiers, deviceClass, isTunnelOrShare } = input;

  if (deviceClass === "phone" || isTunnelOrShare) {
    if (availableTiers.proxy360p) {
      return { tier: "proxy_360p", reason: "phone_or_tunnel_360p" };
    }
    if (availableTiers.proxy540p) {
      return { tier: "proxy_540p", reason: "fallback_proxy" };
    }
    return null;
  }

  if ((input.tiles ?? 1) > MAX_540P_TILES && availableTiers.proxy360p) {
    return { tier: "proxy_360p", reason: "many_tiles_360p" };
  }
  if (allow1080pLocal && availableTiers.proxy1080pLocal) {
    return { tier: "proxy_1080p_local", reason: "desktop_local_1080p_opt_in" };
  }
  if (availableTiers.proxy540p) {
    return { tier: "proxy_540p", reason: "desktop_540p" };
  }
  if (availableTiers.proxy360p) {
    return { tier: "proxy_360p", reason: "fallback_proxy" };
  }
  return null;
}

export function selectFrameSourceTier(
  input: FrameSourceTierInput,
): FrameSourceTierDecision {
  const online = input.online ?? true;
  const localOnlyAllowed =
    !input.isTunnelOrShare && input.deviceClass === "desktop";
  const allow1080pLocal =
    localOnlyAllowed && (input.hostLocal1080pOptIn ?? false);

  if (!input.hasCameraMedia) {
    return decision("no_camera_slate", "no_camera_media", localOnlyAllowed);
  }

  const proxy = selectBestProxy(input, allow1080pLocal);
  if (input.mode === "paused" || input.mode === "reframing") {
    if (input.availableTiers.fullResStill) {
      const still = decision(
        "full_res_still",
        input.mode === "reframing"
          ? "reframing_full_res_still"
          : "paused_full_res_still",
        localOnlyAllowed,
      );
      return proxy ? { ...still, stillFallback: proxy.tier } : still;
    }
  }

  if (input.mode === "scrubbing") {
    if (input.availableTiers.spriteScrub) {
      return decision("sprite_scrub", "fast_scrub_sprites", localOnlyAllowed);
    }
  }

  if (proxy !== null) {
    return decision(proxy.tier, proxy.reason, localOnlyAllowed);
  }

  if (input.availableTiers.spriteScrub) {
    return decision("sprite_scrub", "fallback_sprites", localOnlyAllowed);
  }

  return online
    ? decision("no_camera_slate", "waiting_for_proxy", localOnlyAllowed)
    : decision("offline_slate", "offline_no_cached_source", localOnlyAllowed);
}

export type PrefetchSegment = {
  readonly id: string;
  readonly startSec: number;
  readonly endSec: number;
};

export type OutwardPrefetchItem<T extends PrefetchSegment> = {
  readonly segment: T;
  readonly distanceSec: number;
  readonly containsPlayhead: boolean;
};

/**
 * Orders proxy/sprite segments outward from `playheadSec` (`#6034` / `#6035`):
 * segment containing the playhead first, then nearest segments ahead/behind
 * in deterministic order.
 */
export function planOutwardPrefetchOrder<T extends PrefetchSegment>(
  segments: readonly T[],
  playheadSec: number,
): readonly OutwardPrefetchItem<T>[] {
  const safePlayhead = Number.isFinite(playheadSec)
    ? Math.max(0, playheadSec)
    : 0;

  const scored = segments
    .filter(
      (seg) =>
        Number.isFinite(seg.startSec) &&
        Number.isFinite(seg.endSec) &&
        seg.endSec >= seg.startSec,
    )
    .map((segment) => {
      const containsPlayhead =
        segment.startSec <= safePlayhead && safePlayhead <= segment.endSec;
      const distanceSec = containsPlayhead
        ? 0
        : Math.min(
            Math.abs(segment.startSec - safePlayhead),
            Math.abs(segment.endSec - safePlayhead),
          );
      const isAhead = segment.endSec >= safePlayhead;
      return { segment, distanceSec, containsPlayhead, isAhead };
    });

  scored.sort((a, b) => {
    if (a.containsPlayhead !== b.containsPlayhead) {
      return a.containsPlayhead ? -1 : 1;
    }
    if (a.distanceSec !== b.distanceSec) {
      return a.distanceSec - b.distanceSec;
    }
    if (a.isAhead !== b.isAhead) {
      return a.isAhead ? -1 : 1;
    }
    if (a.segment.startSec !== b.segment.startSec) {
      return a.segment.startSec - b.segment.startSec;
    }
    return a.segment.id.localeCompare(b.segment.id);
  });

  return scored.map(({ segment, distanceSec, containsPlayhead }) => ({
    segment,
    distanceSec,
    containsPlayhead,
  }));
}
