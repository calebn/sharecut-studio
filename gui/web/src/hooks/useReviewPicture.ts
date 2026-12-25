import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useDawStore } from "../state/dawStore";
import { errorMessage } from "../utils/apiError";
import { readLocal, removeLocal, writeLocal } from "../utils/storage";
import type {
  AvailableVideoTiers,
  MonitorDeviceClass,
  MonitorInteractionMode,
} from "../video/frameSourceTiers";
import {
  buildCommentFrameAttachment,
  type CommentFrameAttachment,
  type ContentAddressedSegment,
  type EgressBudgetInput,
  evaluateEgressBudget,
  type GuestManifestEntry,
  type PinnedReviewVersion,
  type RawGuestVideoManifest,
  type ReviewManifestSourceResolution,
  type ReviewPicturePolicy,
  type ReviewVideoTierSelection,
  resolveReviewManifestSource,
  resolveReviewPicturePolicy,
  type SanitizedGuestVideoManifest,
  sanitizeGuestVideoManifest,
  selectReviewVideoTier,
  type VersionedReviewManifest,
} from "../video/reviewPicture";

export type SaveDataChoice = "auto" | "save_data" | "show_picture" | "off";

export type UseReviewPictureOptions = {
  readonly videoEnabled: boolean;
  readonly pictureEnabled: boolean;
  readonly rawManifest: RawGuestVideoManifest | null;
  readonly pinnedVersion?: PinnedReviewVersion;
  readonly versionedManifests?: Readonly<{
    readonly frozenManifest?: VersionedReviewManifest;
    readonly liveManifest?: VersionedReviewManifest;
  }>;
  readonly bandwidthMbps?: number;
  readonly egressBudget?: EgressBudgetInput;
  readonly deviceClass?: MonitorDeviceClass;
  readonly interactionMode?: MonitorInteractionMode;
  readonly networkSaveData?: boolean;
  readonly effectiveType?: string;
  readonly metered?: boolean;
  readonly egressExhausted?: boolean;
  readonly storageKeyScope?: string;
  readonly cameraId?: string;
  readonly quantizedTimeSec?: number;
  readonly sourceSec?: number;
  readonly online?: boolean;
  /** False until the reviewer plays or moves the playhead: until then only a still loads. */
  readonly started?: boolean;
};

export type ReviewPictureModel = {
  readonly visible: boolean;
  readonly error: string | null;
  readonly saveDataChoice: SaveDataChoice;
  readonly sanitizedManifest: SanitizedGuestVideoManifest | null;
  readonly manifestResolution: ReviewManifestSourceResolution | null;
  readonly policy: ReviewPicturePolicy;
  readonly tierSelection: ReviewVideoTierSelection;
  readonly activeEntry: GuestManifestEntry | null;
  /** The video at a second still to come; null when there is no other one to load. */
  readonly videoAt: ((tSec: number) => GuestManifestEntry | null) | null;
  readonly pinnedUnavailable: boolean;
  /** The edit shows no camera at this moment, or its preview isn't ready. */
  readonly pictureGap: boolean;
  /** The reviewer turned the picture off: nothing of it is fetched. */
  readonly pictureOff: boolean;
  /** No still for this moment, and the video waits for the first play. */
  readonly waitingForPlay: boolean;
  readonly lastAttachment: CommentFrameAttachment | null;
  readonly setSaveDataChoice: (choice: SaveDataChoice) => void;
  readonly attachFrameAnchor: (tSec?: number) => CommentFrameAttachment | null;
  readonly clearAttachmentError: () => void;
};

const STORAGE_PREFIX = "sharecut:review-picture:save-data:";

const EMPTY_TIERS: AvailableVideoTiers = {
  proxy360p: false,
  proxy540p: false,
  proxy1080pLocal: false,
  fullResStill: false,
  spriteScrub: false,
};

function ownGet<T>(
  map: Readonly<Record<string, T>>,
  key: string,
): T | undefined {
  return Object.hasOwn(map, key) ? map[key] : undefined;
}

function readStoredChoice(storageKey: string): SaveDataChoice {
  if (!storageKey) return "auto";
  const raw = readLocal(storageKey);
  if (raw === "save_data" || raw === "show_picture" || raw === "off") {
    return raw;
  }
  return "auto";
}

/** Whether this browser's guest turned the picture of the link *token* off. */
export function reviewPictureTurnedOff(token: string): boolean {
  return readStoredChoice(`${STORAGE_PREFIX}share:${token}`) === "off";
}

function persistChoice(storageKey: string, choice: SaveDataChoice): void {
  if (!storageKey) return;
  if (choice === "auto") {
    removeLocal(storageKey);
    return;
  }
  writeLocal(storageKey, choice);
}

function toUserOverride(choice: SaveDataChoice): boolean | undefined {
  if (choice === "save_data") return true;
  if (choice === "show_picture") return false;
  return undefined;
}

/** The item playing at `tSec`, or null in a gap. An item without times always plays. */
function pickSpanForTime<
  T extends { readonly startSec?: number; readonly endSec?: number },
>(items: readonly T[], tSec: number): T | null {
  return (
    items.find(
      (item) =>
        (item.startSec === undefined || item.startSec <= tSec) &&
        (item.endSec === undefined || tSec < item.endSec),
    ) ?? null
  );
}

function pickSegmentForTime(
  segments: readonly ContentAddressedSegment[],
  tSec: number,
): ContentAddressedSegment | null {
  return pickSpanForTime(segments, tSec);
}

function pickExactTierEntryForTime(
  entries: readonly GuestManifestEntry[],
  tier: string,
  tSec: number,
): GuestManifestEntry | null {
  const sameTier = entries.filter((entry) => entry.tier === tier);
  if (sameTier.length === 0) return null;
  return pickSpanForTime(sameTier, tSec);
}

/** The sizes the link has for the moment at `tSec`: a camera can have fewer than another. */
function tiersAt(
  manifest: SanitizedGuestVideoManifest | null,
  tSec: number,
): AvailableVideoTiers {
  if (!manifest) return EMPTY_TIERS;
  const has = (tier: string) =>
    pickExactTierEntryForTime(manifest.entries, tier, tSec) !== null;
  return {
    ...manifest.availableTiers,
    proxy360p: has("proxy_360p"),
    proxy540p: has("proxy_540p"),
    fullResStill: has("full_res_still"),
  };
}

export function isProxyVideoTier(
  tier: string,
): tier is "proxy_360p" | "proxy_540p" {
  return tier === "proxy_360p" || tier === "proxy_540p";
}

/** The picture at `tSec` from `tier`, else from a cheaper tier that has this moment. */
function pickManifestEntryForTime(
  entries: readonly GuestManifestEntry[],
  tier: string,
  tSec: number,
): GuestManifestEntry | null {
  const cheaper =
    tier === "proxy_540p"
      ? ["proxy_360p", "full_res_still"]
      : tier === "proxy_360p"
        ? ["full_res_still"]
        : [];
  for (const candidate of [tier, ...cheaper]) {
    const entry = pickExactTierEntryForTime(entries, candidate, tSec);
    if (entry) return entry;
  }
  return null;
}

/**
 * Review-with-Picture controller hook (`VID-17` Slice 1):
 * strictly enforces `PODCAST_VIDEO` & audio-only sovereignty, unconditionally
 * sanitizes guest manifests (blocking raw 4K & host paths), pins frozen
 * `ReviewMixVersion` cuts without live fallback, manages adaptive 360p/540p
 * & Save-Data egress tiers, persists overrides via `storage.ts`, and builds
 * sanitized comment frame anchors without subscribing to `playheadSec`.
 */
export function useReviewPicture(
  options: UseReviewPictureOptions,
): ReviewPictureModel {
  const {
    videoEnabled,
    pictureEnabled,
    rawManifest,
    pinnedVersion,
    versionedManifests,
    bandwidthMbps,
    egressBudget,
    deviceClass = "desktop",
    interactionMode = "playing",
    networkSaveData,
    effectiveType,
    metered,
    egressExhausted,
    storageKeyScope = "",
    cameraId = "cam-primary",
    quantizedTimeSec,
    sourceSec,
    online = true,
    started = true,
  } = options;

  const sanitization = useMemo<{
    readonly manifest: SanitizedGuestVideoManifest | null;
    readonly error: string | null;
  }>(() => {
    if (!videoEnabled || !pictureEnabled || rawManifest === null) {
      return { manifest: null, error: null };
    }
    try {
      return {
        manifest: sanitizeGuestVideoManifest(rawManifest),
        error: null,
      };
    } catch (failure: unknown) {
      return {
        manifest: null,
        error: errorMessage(failure, "Review video manifest is unreadable."),
      };
    }
  }, [pictureEnabled, rawManifest, videoEnabled]);

  const sanitizedManifest = sanitization.manifest;
  const visible =
    videoEnabled &&
    pictureEnabled &&
    sanitizedManifest !== null &&
    sanitizedManifest.entries.length > 0;
  const scopeKey = visible ? storageKeyScope.trim() : "";
  const storageKey = scopeKey ? `${STORAGE_PREFIX}${scopeKey}` : "";

  const [overrideByScope, setOverrideByScope] = useState<
    Readonly<Record<string, SaveDataChoice>>
  >({});
  const [attachmentByScope, setAttachmentByScope] = useState<
    Readonly<Record<string, CommentFrameAttachment>>
  >({});
  const [errorByScope, setErrorByScope] = useState<
    Readonly<Record<string, string | null>>
  >({});

  const saveDataChoice: SaveDataChoice =
    ownGet(overrideByScope, scopeKey) ?? readStoredChoice(storageKey);

  const setSaveDataChoice = (choice: SaveDataChoice) => {
    setOverrideByScope((prev) => ({ ...prev, [scopeKey]: choice }));
    persistChoice(storageKey, choice);
  };

  const manifestResolution =
    useMemo<ReviewManifestSourceResolution | null>(() => {
      if (!visible || (!pinnedVersion && !versionedManifests)) {
        return null;
      }
      if (
        pinnedVersion &&
        sanitizedManifest &&
        sanitizedManifest.manifestVersion.trim() !==
          pinnedVersion.manifestVersion.trim()
      ) {
        return {
          ok: false,
          mode: "frozen",
          errorCode: "frozen_review_view_unavailable",
          reason: "Pinned review manifest version mismatch.",
          segments: [],
          usedLiveFallback: false,
        };
      }
      try {
        return resolveReviewManifestSource({
          pinned: Boolean(pinnedVersion),
          pinnedVersion,
          frozenManifest: versionedManifests?.frozenManifest,
          liveManifest: versionedManifests?.liveManifest,
        });
      } catch (failure: unknown) {
        return {
          ok: false,
          mode: pinnedVersion ? "frozen" : "live",
          errorCode: pinnedVersion
            ? "frozen_review_view_unavailable"
            : "live_manifest_unavailable",
          reason: errorMessage(failure, "Pinned review cut unavailable."),
          segments: [],
          usedLiveFallback: false,
        };
      }
    }, [pinnedVersion, sanitizedManifest, versionedManifests, visible]);

  const pinnedUnavailable =
    Boolean(pinnedVersion) &&
    manifestResolution !== null &&
    !manifestResolution.ok;

  const pictureAllowed = visible && !pinnedUnavailable;
  const userSaveDataOverride = toUserOverride(saveDataChoice);
  const budgetExhausted = useMemo(() => {
    if (egressExhausted) return true;
    if (!egressBudget) return false;
    try {
      return !evaluateEgressBudget(egressBudget).allowed;
    } catch {
      return true;
    }
  }, [egressBudget, egressExhausted]);

  const policy = resolveReviewPicturePolicy({
    pictureEnabled: pictureAllowed,
    userSaveDataOverride,
    networkSaveData,
    effectiveType,
    metered,
    egressExhausted: budgetExhausted,
  });

  const safeQuantizedSec =
    quantizedTimeSec !== undefined &&
    Number.isFinite(quantizedTimeSec) &&
    quantizedTimeSec >= 0
      ? quantizedTimeSec
      : 0;
  const tiersHere = tiersAt(sanitizedManifest, safeQuantizedSec);
  const hasCameraMedia = (sanitizedManifest?.entries.length ?? 0) > 0;
  const selectTier = useCallback(
    (
      availableTiers: AvailableVideoTiers,
      previousVideoTier: "proxy_360p" | "proxy_540p" | undefined,
    ) =>
      selectReviewVideoTier({
        pictureEnabled: pictureAllowed,
        userSaveDataOverride,
        networkSaveData,
        effectiveType,
        metered,
        egressExhausted: budgetExhausted,
        mode: interactionMode,
        deviceClass,
        hasCameraMedia,
        online,
        availableTiers,
        downlinkMbps: bandwidthMbps,
        previousVideoTier,
        egressBudget,
      }),
    [
      bandwidthMbps,
      budgetExhausted,
      deviceClass,
      effectiveType,
      egressBudget,
      hasCameraMedia,
      interactionMode,
      metered,
      networkSaveData,
      online,
      pictureAllowed,
      userSaveDataOverride,
    ],
  );

  // The size that played last, so a connection near the limit doesn't switch back and forth.
  const lastVideoTier = useRef<{
    readonly scopeKey: string;
    readonly tier: "proxy_360p" | "proxy_540p";
  }>(undefined);
  const tierSelection = selectTier(
    tiersHere,
    lastVideoTier.current?.scopeKey === scopeKey
      ? lastVideoTier.current.tier
      : undefined,
  );
  const { tier } = tierSelection;
  useEffect(() => {
    if (isProxyVideoTier(tier)) {
      lastVideoTier.current = { scopeKey, tier };
    }
  }, [scopeKey, tier]);

  const pictureOff = visible && saveDataChoice === "off";
  const pictureOn = visible && !pictureOff && !pinnedUnavailable;
  // Without a video for this moment, or offline, a still can take its place.
  const playedTier =
    tierSelection.reason === "waiting_for_proxy" ||
    tierSelection.tier === "offline_slate"
      ? "full_res_still"
      : tierSelection.tier;
  const pickEntry = (tier: string, tSec: number) =>
    pictureOn && sanitizedManifest
      ? pickManifestEntryForTime(sanitizedManifest.entries, tier, tSec)
      : null;
  const playedEntry = pickEntry(playedTier, safeQuantizedSec);
  const activeEntry = started
    ? playedEntry
    : pickEntry("full_res_still", safeQuantizedSec);
  const videoAt = useMemo(() => {
    if (!started || !pictureOn || !sanitizedManifest) return null;
    const { entries } = sanitizedManifest;
    if (entries.filter((entry) => isProxyVideoTier(entry.tier)).length < 2) {
      return null;
    }
    return (tSec: number) => {
      const then = selectTier(
        tiersAt(sanitizedManifest, tSec),
        isProxyVideoTier(tier) ? tier : undefined,
      );
      const entry = pickManifestEntryForTime(entries, then.tier, tSec);
      return entry && isProxyVideoTier(entry.tier) ? entry : null;
    };
  }, [pictureOn, sanitizedManifest, selectTier, started, tier]);
  const waitingForPlay = activeEntry === null && playedEntry !== null;
  const heldBack =
    (tiersHere.proxy360p || tiersHere.proxy540p) &&
    (tierSelection.saveData || budgetExhausted);
  const pictureGap =
    pictureOn && !waitingForPlay && !heldBack && activeEntry === null;

  const attachFrameAnchor = (tSec?: number): CommentFrameAttachment | null => {
    if (!visible || !sanitizedManifest) {
      setErrorByScope((prev) => ({
        ...prev,
        [scopeKey]: "Picture is unavailable for this review.",
      }));
      return null;
    }
    if (pinnedUnavailable) {
      setErrorByScope((prev) => ({
        ...prev,
        [scopeKey]: "Pinned review cut is unavailable.",
      }));
      return null;
    }
    const candidateSec =
      tSec !== undefined
        ? tSec
        : quantizedTimeSec !== undefined
          ? quantizedTimeSec
          : useDawStore.getState().playheadSec;
    const safeSec =
      Number.isFinite(candidateSec) && candidateSec >= 0 ? candidateSec : 0;
    const safeSourceSec =
      sourceSec !== undefined && Number.isFinite(sourceSec) && sourceSec >= 0
        ? sourceSec
        : safeSec;

    const stillEntry =
      pickExactTierEntryForTime(
        sanitizedManifest.entries,
        "full_res_still",
        safeSec,
      ) ??
      activeEntry ??
      playedEntry;

    const matchedSeg =
      manifestResolution?.ok && manifestResolution.segments.length > 0
        ? pickSegmentForTime(manifestResolution.segments, safeSec)
        : null;
    const segmentHash =
      matchedSeg?.hash ?? stillEntry?.segmentHash ?? "segment-0";
    const manifestVersion = manifestResolution?.ok
      ? manifestResolution.manifestVersion
      : sanitizedManifest.manifestVersion;

    if (!stillEntry) {
      setErrorByScope((prev) => ({
        ...prev,
        [scopeKey]: "No safe guest frame is available.",
      }));
      return null;
    }

    try {
      const attachment = buildCommentFrameAttachment({
        timelineSec: safeSec,
        sourceSec: safeSourceSec,
        cameraId: stillEntry.cameraId ?? cameraId,
        manifestVersion,
        thumbnailStillKey: stillEntry.uri,
        segmentHash,
      });
      setAttachmentByScope((prev) => ({ ...prev, [scopeKey]: attachment }));
      setErrorByScope((prev) => ({ ...prev, [scopeKey]: null }));
      return attachment;
    } catch (failure: unknown) {
      setErrorByScope((prev) => ({
        ...prev,
        [scopeKey]: errorMessage(failure, "Couldn't attach frame to comment."),
      }));
      return null;
    }
  };

  const clearAttachmentError = () => {
    setErrorByScope((prev) => ({ ...prev, [scopeKey]: null }));
  };

  const activeError =
    sanitization.error ?? ownGet(errorByScope, scopeKey) ?? null;

  return {
    visible,
    error: activeError,
    saveDataChoice,
    sanitizedManifest,
    manifestResolution,
    policy,
    tierSelection,
    activeEntry,
    videoAt,
    pinnedUnavailable,
    pictureGap,
    pictureOff,
    waitingForPlay,
    lastAttachment: visible
      ? (ownGet(attachmentByScope, scopeKey) ?? null)
      : null,
    setSaveDataChoice,
    attachFrameAnchor,
    clearAttachmentError,
  };
}
