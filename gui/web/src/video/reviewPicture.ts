/**
 * Pure Review-with-Picture egress policy, adaptive 360p/540p ladder, guest
 * manifest sanitizer, frozen ReviewMixVersion pinning, and comment frame anchor (`D-video-4k-policy`,
 * `VID-17` #6044). Zero DOM/window/storage calls.
 */

import type {
  GuestReviewPictureFrame,
  GuestReviewPictureOver,
} from "../types/reviewPicture.ts";
import type { FilePlace } from "./cameraTimeline.ts";
import {
  type AvailableVideoTiers,
  type FrameSourceTierReason,
  type MonitorDeviceClass,
  type MonitorInteractionMode,
  selectFrameSourceTier,
  type VideoFrameSourceTier,
} from "./frameSourceTiers.ts";
import { PROGRAM_GRIDS } from "./programGrids.ts";
import type { SlotVideo } from "./slotBuffers.ts";

export const REVIEW_SEGMENT_DURATION_SEC = 10;

const UPGRADE_540P_MBPS = 3.0;
const HOLD_540P_MBPS = 2.0;
const METERED_TYPES = new Set(["slow-2g", "2g", "3g"]);
const SCHEME_OR_DRIVE_RE = /^(?:[a-z][a-z0-9+.-]*:|\/\/|[a-z]:[\\/])/i;
const HOST_ROOT_RE =
  /^\/(?:Users|home|Volumes|var|tmp|private|etc|opt|root|mnt|media|srv)(?:\/|$)/i;
const ALLOWED_TIERS = [
  "proxy_360p",
  "proxy_540p",
  "sprite_scrub",
  "full_res_still",
] as const;
const GUEST_TIERS = new Set<string>(ALLOWED_TIERS);

export type GuestAllowedVideoTier = (typeof ALLOWED_TIERS)[number];
export type SaveDataSource = "user_override" | "network_signal" | "default_off";
export type ReviewPicturePolicyInput = {
  readonly pictureEnabled: boolean;
  readonly userSaveDataOverride?: boolean;
  readonly networkSaveData?: boolean;
  readonly effectiveType?: string;
  readonly metered?: boolean;
  readonly egressExhausted?: boolean;
  readonly plannedSegmentBytes?: number;
};
export type ReviewPicturePolicy = {
  readonly pictureEnabled: boolean;
  readonly shouldFetchVideo: boolean;
  readonly selectedTier: VideoFrameSourceTier | "none";
  readonly maxAllowedTier:
    | "none"
    | "full_res_still"
    | "proxy_360p"
    | "proxy_540p";
  readonly scheduledBytes: number;
  readonly saveData: boolean;
  readonly saveDataSource: SaveDataSource;
  readonly audioUnaffected: true;
  readonly reason:
    | "picture_disabled"
    | "egress_exhausted_stills_only"
    | "save_data_360p_cap"
    | "adaptive_540p_cap";
};
export type GuestManifestEntry = {
  readonly tier: GuestAllowedVideoTier;
  readonly uri: string;
  readonly segmentIndex?: number;
  readonly segmentHash?: string;
  readonly bytes?: number;
  readonly startSec?: number;
  readonly endSec?: number;
  /** Second inside the file shown at `startSec`; the file's start when absent. */
  readonly mediaStartSec?: number;
  /** File seconds per timeline second; 1 when absent, 0 holds the frame. */
  readonly mediaRate?: number;
  readonly cameraId?: string;
};

/** What *entry* plays and where in its file, for the `<video>` of the picture. */
export function guestVideoOf({
  uri,
  startSec = 0,
  mediaStartSec = 0,
  mediaRate = 1,
}: GuestManifestEntry): SlotVideo & { readonly place: FilePlace } {
  // Without a camera file named: a frame of any camera stands in for the next one.
  return {
    url: uri,
    place: { showSec: startSec, fileSec: mediaStartSec, rate: mediaRate },
  };
}

export type RawGuestManifestEntry = Omit<GuestManifestEntry, "tier"> & {
  readonly tier: string;
  readonly localOnly?: boolean;
  readonly [extra: string]: unknown;
};
export type RawGuestVideoManifest = GuestReviewPictureOver & {
  readonly manifestVersion: string;
  readonly entries: readonly RawGuestManifestEntry[];
  readonly frames?: readonly GuestReviewPictureFrame[];
};
export type SanitizedGuestVideoManifest = GuestReviewPictureOver & {
  readonly manifestVersion: string;
  readonly availableTiers: AvailableVideoTiers;
  readonly allowedTiers: readonly GuestAllowedVideoTier[];
  readonly entries: readonly GuestManifestEntry[];
  readonly frames?: readonly GuestReviewPictureFrame[];
  readonly strippedCount: number;
};
export type EgressBudgetInput = {
  readonly capBytes: number;
  readonly consumedBytes: number;
  readonly nextSegmentBytes?: number;
};
export type EgressBudgetResult = {
  readonly allowed: boolean;
  readonly remainingBytes: number;
  readonly reason:
    | "within_budget"
    | "egress_cap_reached"
    | "segment_exceeds_remaining_cap";
  readonly audioUnaffected: true;
};
export type ReviewVideoTierInput = ReviewPicturePolicyInput & {
  readonly mode: MonitorInteractionMode;
  readonly deviceClass: MonitorDeviceClass;
  readonly hasCameraMedia: boolean;
  readonly online?: boolean;
  readonly availableTiers: AvailableVideoTiers;
  readonly downlinkMbps?: number;
  readonly previousVideoTier?: "proxy_360p" | "proxy_540p";
  readonly egressBudget?: EgressBudgetInput;
};
export type ReviewVideoTierSelection = {
  readonly tier: VideoFrameSourceTier | "none";
  readonly reason:
    | FrameSourceTierReason
    | "picture_disabled"
    | "egress_cap_reached";
  readonly shouldFetchVideo: boolean;
  readonly saveData: boolean;
  readonly audioUnaffected: true;
  readonly decodesOriginal4K: boolean;
  readonly localOnlyAllowed: false;
  readonly egress: EgressBudgetResult | null;
};
export type ContentAddressedSegment = {
  readonly index: number;
  readonly hash: string;
  readonly bytes: number;
  readonly startSec: number;
  readonly endSec: number;
};
export type PinnedReviewVersion = {
  readonly versionId: string;
  readonly versionLabel?: string;
  readonly manifestVersion: string;
  readonly expectedSegmentHashes: readonly string[];
};
export type VersionedReviewManifest = {
  readonly versionId?: string;
  readonly manifestVersion: string;
  readonly segments: readonly ContentAddressedSegment[];
};
export type ReviewManifestSourceInput = {
  readonly pinned: boolean;
  readonly pinnedVersion?: PinnedReviewVersion;
  readonly frozenManifest?: VersionedReviewManifest;
  readonly liveManifest?: VersionedReviewManifest;
};
export type ReviewManifestSourceResolution =
  | {
      readonly ok: true;
      readonly mode: "frozen" | "live";
      readonly versionId?: string;
      readonly versionLabel?: string;
      readonly manifestVersion: string;
      readonly segments: readonly ContentAddressedSegment[];
      readonly usedLiveFallback: false;
    }
  | {
      readonly ok: false;
      readonly mode: "frozen" | "live";
      readonly errorCode:
        | "frozen_review_view_unavailable"
        | "live_manifest_unavailable";
      readonly reason: string;
      readonly segments: readonly [];
      readonly usedLiveFallback: false;
    };
export type CommentFrameAttachment = {
  readonly timelineSec: number;
  readonly sourceSec: number;
  readonly cameraId: string;
  readonly manifestVersion: string;
  readonly thumbnailStillKey: string;
  readonly segmentHash: string;
};

function hasCtrl(s: string): boolean {
  for (let i = 0; i < s.length; i += 1) {
    if (s.charCodeAt(i) <= 0x1f || s.charCodeAt(i) === 0x7f) return true;
  }
  return false;
}

function reqNum(v: number, name: string, intOnly = false): number {
  if (!(intOnly ? Number.isInteger(v) : Number.isFinite(v)) || v < 0) {
    throw new RangeError(`${name} invalid`);
  }
  return v;
}

function reqId(v: string, name: string): string {
  const s = v.trim();
  if (!s || hasCtrl(s)) throw new RangeError(`${name} invalid`);
  return s;
}

function isPathClean(s: string): boolean {
  const c = s.replace(/\/+/g, "/");
  return (
    !s.includes("\\") &&
    !HOST_ROOT_RE.test(c) &&
    !c.split(/[/?#]/).includes("..")
  );
}

function safeUri(raw: string): boolean {
  let cur = raw.trim();
  for (let i = 0; i <= 8; i += 1) {
    if (!cur || hasCtrl(cur) || SCHEME_OR_DRIVE_RE.test(cur)) return false;
    if (!cur.includes("%")) return isPathClean(cur);
    if (i === 8) return false;
    try {
      const next = decodeURIComponent(cur).trim();
      if (next === cur) return isPathClean(cur);
      cur = next;
    } catch {
      return false;
    }
  }
  return false;
}

function resolveSaveData(p: ReviewPicturePolicyInput): {
  readonly saveData: boolean;
  readonly saveDataSource: SaveDataSource;
} {
  const ovr = p.userSaveDataOverride;
  if (ovr !== undefined)
    return { saveData: ovr, saveDataSource: "user_override" };
  const eff = p.effectiveType?.trim().toLowerCase() ?? "";
  const sig = Boolean(p.networkSaveData || p.metered || METERED_TYPES.has(eff));
  return {
    saveData: sig,
    saveDataSource: sig ? "network_signal" : "default_off",
  };
}

/** Audio-first & metered Save Data review-with-picture policy resolver. */
export function resolveReviewPicturePolicy(
  input: ReviewPicturePolicyInput,
): ReviewPicturePolicy {
  const { saveData, saveDataSource } = resolveSaveData(input);
  const { pictureEnabled: on, egressExhausted: ex } = input;
  const selectedTier = !on
    ? "none"
    : ex
      ? "full_res_still"
      : saveData
        ? "proxy_360p"
        : "proxy_540p";
  const shouldFetchVideo = on && !ex;
  const b = input.plannedSegmentBytes;
  const scheduledBytes =
    shouldFetchVideo && b !== undefined ? reqNum(b, "bytes") : 0;
  const reason = !on
    ? "picture_disabled"
    : ex
      ? "egress_exhausted_stills_only"
      : saveData
        ? "save_data_360p_cap"
        : "adaptive_540p_cap";
  return {
    pictureEnabled: on,
    shouldFetchVideo,
    selectedTier,
    maxAllowedTier: selectedTier,
    scheduledBytes,
    saveData,
    saveDataSource,
    audioUnaffected: true,
    reason,
  };
}

function sanitizeEntry(raw: RawGuestManifestEntry): GuestManifestEntry | null {
  if (raw.localOnly || !GUEST_TIERS.has(raw.tier) || !safeUri(raw.uri)) {
    return null;
  }
  const s = raw.startSec;
  const e = raw.endSec;
  if (s !== undefined && e !== undefined && e < s) {
    throw new RangeError("endSec < startSec");
  }
  const out: {
    -readonly [K in keyof GuestManifestEntry]: GuestManifestEntry[K];
  } = { tier: raw.tier as GuestAllowedVideoTier, uri: raw.uri.trim() };
  if (raw.segmentIndex !== undefined)
    out.segmentIndex = reqNum(raw.segmentIndex, "idx", true);
  if (raw.segmentHash !== undefined)
    out.segmentHash = reqId(raw.segmentHash, "hash");
  if (raw.bytes !== undefined) out.bytes = reqNum(raw.bytes, "bytes");
  if (s !== undefined) out.startSec = reqNum(s, "startSec");
  if (e !== undefined) out.endSec = reqNum(e, "endSec");
  if (raw.mediaStartSec !== undefined)
    out.mediaStartSec = reqNum(raw.mediaStartSec, "mediaStartSec");
  if (raw.mediaRate !== undefined)
    out.mediaRate = reqNum(raw.mediaRate, "mediaRate");
  if (raw.cameraId !== undefined) out.cameraId = reqId(raw.cameraId, "camera");
  return out;
}

const MAX_TILES = PROGRAM_GRIDS.length + 1;

/** A frame that can't be drawn is a mistake of the host, and refuses the whole manifest. */
function checkedFrame(frame: GuestReviewPictureFrame): GuestReviewPictureFrame {
  const { startSec, endSec, tiles } = frame;
  if (reqNum(endSec, "endSec") < reqNum(startSec, "startSec"))
    throw new RangeError("endSec < startSec");
  if (tiles.length === 0 || tiles.length > MAX_TILES)
    throw new RangeError("tiles invalid");
  for (const { cameraId, width, height } of tiles) {
    reqId(cameraId, "camera");
    if (!(width > 0 && height > 0)) throw new RangeError("size invalid");
  }
  return frame;
}

/** Strips local-only, raw/source paths, unsafe URIs, and non-proxy entries. */
export function sanitizeGuestVideoManifest(
  raw: RawGuestVideoManifest,
): SanitizedGuestVideoManifest {
  const manifestVersion = reqId(raw.manifestVersion, "manifestVersion");
  const entries: GuestManifestEntry[] = [];
  const seenSeg = new Set<string>();
  let strippedCount = 0;
  for (const item of raw.entries) {
    const clean = sanitizeEntry(item);
    const k =
      clean?.segmentIndex !== undefined
        ? `${clean.tier}:${clean.segmentIndex}`
        : "";
    if (!clean || (k && seenSeg.has(k))) strippedCount += 1;
    else {
      if (k) seenSeg.add(k);
      entries.push(clean);
    }
  }
  const has = new Set<GuestAllowedVideoTier>(entries.map((e) => e.tier));
  return {
    manifestVersion,
    availableTiers: {
      proxy360p: has.has("proxy_360p"),
      proxy540p: has.has("proxy_540p"),
      proxy1080pLocal: false,
      fullResStill: has.has("full_res_still"),
      spriteScrub: has.has("sprite_scrub"),
    },
    allowedTiers: ALLOWED_TIERS.filter((t) => has.has(t)),
    entries,
    ...(raw.frames ? { frames: raw.frames.map(checkedFrame) } : {}),
    ...(raw.layers ? { layers: raw.layers } : {}),
    ...(raw.captions ? { captions: raw.captions } : {}),
    ...(raw.captionLook ? { captionLook: raw.captionLook } : {}),
    strippedCount,
  };
}

/** Pure per-link egress cap check; blocking video never pauses audio. */
export function evaluateEgressBudget(
  input: EgressBudgetInput,
): EgressBudgetResult {
  const cap = reqNum(input.capBytes, "capBytes");
  const consumed = reqNum(input.consumedBytes, "consumedBytes");
  const next =
    input.nextSegmentBytes !== undefined
      ? reqNum(input.nextSegmentBytes, "next")
      : 0;
  const remainingBytes = Math.max(0, cap - consumed);
  const reason =
    cap === 0 || remainingBytes === 0
      ? "egress_cap_reached"
      : next > remainingBytes
        ? "segment_exceeds_remaining_cap"
        : "within_budget";
  return {
    allowed: reason === "within_budget",
    remainingBytes,
    reason,
    audioUnaffected: true,
  };
}

function prefer540p(p: ReviewVideoTierInput, can540: boolean): boolean {
  const mbps = p.downlinkMbps;
  if (!can540 || !p.availableTiers.proxy540p || mbps === undefined)
    return false;
  if (!Number.isFinite(mbps) || mbps < 0) return false;
  return (
    mbps >=
    (p.previousVideoTier === "proxy_540p" ? HOLD_540P_MBPS : UPGRADE_540P_MBPS)
  );
}

/** Adaptive 360p/540p tier selector delegating legality to `selectFrameSourceTier`. */
export function selectReviewVideoTier(
  p: ReviewVideoTierInput,
): ReviewVideoTierSelection {
  const egress = p.egressBudget ? evaluateEgressBudget(p.egressBudget) : null;
  const exhausted =
    Boolean(p.egressExhausted) || (egress !== null && !egress.allowed);
  const { saveData } = resolveSaveData(p);
  const avail = p.availableTiers;
  // A phone gets 540p only where there is no 360p: a bigger picture beats none.
  const can540 =
    !exhausted && !saveData && (p.deviceClass !== "phone" || !avail.proxy360p);
  const use540 = prefer540p(p, can540);
  const useStill =
    exhausted &&
    avail.fullResStill &&
    (p.mode === "playing" || (p.mode === "scrubbing" && !avail.spriteScrub));
  const base = p.pictureEnabled
    ? selectFrameSourceTier({
        mode: useStill ? "paused" : p.mode,
        deviceClass: p.deviceClass,
        isTunnelOrShare: true,
        hasCameraMedia: p.hasCameraMedia,
        online: p.online,
        hostLocal1080pOptIn: false,
        availableTiers: {
          proxy360p: !exhausted && !use540 && avail.proxy360p,
          proxy540p: can540 && avail.proxy540p,
          proxy1080pLocal: false,
          fullResStill: avail.fullResStill,
          spriteScrub: avail.spriteScrub,
        },
      })
    : null;
  const keep =
    base !== null &&
    (base.tier === "full_res_still" ||
      base.tier === "sprite_scrub" ||
      !p.hasCameraMedia);
  const blocked = base !== null && exhausted && !keep;
  const tier = base === null || blocked ? "none" : base.tier;
  const reason =
    base === null
      ? "picture_disabled"
      : blocked
        ? "egress_cap_reached"
        : base.reason;
  const stream = !exhausted && (tier === "proxy_360p" || tier === "proxy_540p");
  return {
    tier,
    reason,
    shouldFetchVideo: stream,
    saveData,
    audioUnaffected: true,
    decodesOriginal4K: base !== null && !blocked && base.decodesOriginal4K,
    localOnlyAllowed: false,
    egress,
  };
}

function validateSegments(
  segments: readonly ContentAddressedSegment[],
  label: string,
): readonly ContentAddressedSegment[] {
  const seen = new Set<number>();
  const valid = segments.map((s) => {
    const idx = reqNum(s.index, `${label}.index`, true);
    if (seen.has(idx)) throw new RangeError(`${label} duplicate index`);
    seen.add(idx);
    const startSec = reqNum(s.startSec, "startSec");
    const endSec = reqNum(s.endSec, "endSec");
    if (endSec < startSec) throw new RangeError("endSec < startSec");
    return {
      index: idx,
      hash: reqId(s.hash, "hash"),
      bytes: reqNum(s.bytes, "bytes"),
      startSec,
      endSec,
    };
  });
  return valid.sort((a, b) => a.index - b.index);
}

function failResolution(
  mode: "frozen" | "live",
  reason: string,
): ReviewManifestSourceResolution {
  const errorCode =
    mode === "frozen"
      ? "frozen_review_view_unavailable"
      : "live_manifest_unavailable";
  return {
    ok: false,
    mode,
    errorCode,
    reason,
    segments: [],
    usedLiveFallback: false,
  };
}

/** Pins frozen ReviewMixVersion shares strictly without live fallback. */
export function resolveReviewManifestSource(
  p: ReviewManifestSourceInput,
): ReviewManifestSourceResolution {
  if (!p.pinned) {
    const live = p.liveManifest;
    if (!live) return failResolution("live", "missing live");
    return {
      ok: true,
      mode: "live",
      manifestVersion: reqId(live.manifestVersion, "live.manifestVersion"),
      segments: validateSegments(live.segments, "live.segments"),
      usedLiveFallback: false,
    };
  }
  const { pinnedVersion: pin, frozenManifest: frozen } = p;
  if (!pin || !frozen) return failResolution("frozen", "missing frozen");
  const versionId = reqId(pin.versionId, "versionId");
  const pinnedVer = reqId(pin.manifestVersion, "manifestVersion");
  const frozenVer = reqId(frozen.manifestVersion, "frozen.manifestVersion");
  const fv = frozen.versionId?.trim();
  if (frozenVer !== pinnedVer || (fv !== undefined && fv !== versionId)) {
    return failResolution("frozen", "version mismatch");
  }
  const ordered = validateSegments(frozen.segments, "frozen.segments");
  const h = pin.expectedSegmentHashes;
  const badHash = ordered.some((s, i) => s.index !== i || s.hash !== h[i]);
  if (ordered.length !== h.length || badHash)
    return failResolution("frozen", "hash mismatch");
  const lbl = pin.versionLabel;
  return {
    ok: true,
    mode: "frozen",
    versionId,
    ...(lbl !== undefined ? { versionLabel: reqId(lbl, "versionLabel") } : {}),
    manifestVersion: pinnedVer,
    segments: ordered,
    usedLiveFallback: false,
  };
}

/** Validates and constructs a comment frame thumbnail anchor descriptor. */
export function buildCommentFrameAttachment(
  p: CommentFrameAttachment,
): CommentFrameAttachment {
  const thumbnailStillKey = reqId(p.thumbnailStillKey, "thumbnailStillKey");
  if (!safeUri(thumbnailStillKey)) throw new RangeError("unsafe still path");
  return {
    timelineSec: reqNum(p.timelineSec, "timelineSec"),
    sourceSec: reqNum(p.sourceSec, "sourceSec"),
    cameraId: reqId(p.cameraId, "cameraId"),
    manifestVersion: reqId(p.manifestVersion, "manifestVersion"),
    thumbnailStillKey,
    segmentHash: reqId(p.segmentHash, "segmentHash"),
  };
}
