import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useDawStore } from "../state/dawStore";
import type { GuestReviewPictureLayer } from "../types/reviewPicture";
import { errorMessage } from "../utils/apiError";
import { readLocal, removeLocal, writeLocal } from "../utils/storage";
import type { AspectRatio } from "../video/compositorLayout";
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
import { type GuestTilePlace, guestPlaces } from "../video/reviewPictureFrames";
import type { SlotLook } from "../video/slotBuffers";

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
  /** The shape of the show, which the cameras are laid out in. */
  readonly aspectRatio?: AspectRatio;
  /** False until the reviewer plays or moves the playhead: until then only a still loads. */
  readonly started?: boolean;
};

/** A camera on screen, and what plays in its place: null where it has nothing to show. */
export type ReviewPictureTile = GuestTilePlace & {
  readonly entry: GuestManifestEntry | null;
};

export type ReviewPictureModel = {
  readonly visible: boolean;
  readonly error: string | null;
  readonly saveDataChoice: SaveDataChoice;
  readonly sanitizedManifest: SanitizedGuestVideoManifest | null;
  readonly manifestResolution: ReviewManifestSourceResolution | null;
  readonly policy: ReviewPicturePolicy;
  readonly tierSelection: ReviewVideoTierSelection;
  /** The cameras on screen, the lead one first. */
  readonly tiles: readonly ReviewPictureTile[];
  /** The most cameras the show ever has on screen at once. */
  readonly mostTiles: number;
  /** What the first camera that has a picture shows. */
  readonly activeEntry: GuestManifestEntry | null;
  /** The video of a tile at a second still to come; null when there is no other one to load. */
  readonly videoAt:
    | ((
        tile: number,
        tSec: number,
      ) => {
        readonly entry: GuestManifestEntry;
        readonly look: SlotLook;
      } | null)
    | null;
  /**
   * The video of the b-roll *key* at a second of the show, now or still to come. Null while
   * none may load: before the first Play, and while *clipsHold*.
   */
  readonly clipAt:
    | ((key: string, tSec: number) => GuestManifestEntry | null)
    | null;
  /** B-roll stays on its first frame: on Save data and at the end of the link's traffic. */
  readonly clipsHold: boolean;
  /** B-roll or a still lies over the cameras at this moment. */
  readonly covered: boolean;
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

/**
 * The sizes a camera has for the moment at `tSec`, of its `entries`. In a grid each one is
 * small on screen, so its smallest preview is enough whatever the connection is.
 */
function tiersAt(
  entries: readonly GuestManifestEntry[],
  tSec: number,
  inGrid: boolean,
): AvailableVideoTiers {
  const has = (tier: string) =>
    pickExactTierEntryForTime(entries, tier, tSec) !== null;
  const proxy360p = has("proxy_360p");
  return {
    ...EMPTY_TIERS,
    proxy360p,
    proxy540p: !(inGrid && proxy360p) && has("proxy_540p"),
    fullResStill: has("full_res_still"),
  };
}

/** The b-roll and stills on screen at `tSec`, the uppermost last. */
function mediaLayersAt(
  layers: readonly GuestReviewPictureLayer[] = [],
  tSec: number,
): readonly GuestReviewPictureLayer[] {
  return layers
    .filter(
      ({ kind, startSec, endSec }) =>
        kind !== "lower_third" && startSec <= tSec && tSec < endSec,
    )
    .sort((a, b) => a.row - b.row || a.startSec - b.startSec);
}

type EntriesOf = (cameraId: string | null) => readonly GuestManifestEntry[];

/** The files of each camera; of all of them where the link names none. */
function entriesByCamera(entries: readonly GuestManifestEntry[]): EntriesOf {
  const byCamera = new Map<string | undefined, GuestManifestEntry[]>();
  for (const entry of entries) {
    const files = byCamera.get(entry.cameraId);
    if (files) files.push(entry);
    else byCamera.set(entry.cameraId, [entry]);
  }
  return (cameraId) =>
    cameraId === null ? entries : (byCamera.get(cameraId) ?? []);
}

const NO_ENTRIES: readonly GuestManifestEntry[] = [];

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
    aspectRatio = "16:9",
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
  const { entries = NO_ENTRIES, frames, layers } = sanitizedManifest ?? {};
  const entriesOf = useMemo(() => entriesByCamera(entries), [entries]);
  const places = useMemo(
    () => guestPlaces(frames, aspectRatio),
    [aspectRatio, frames],
  );
  const placesHere = places.at(safeQuantizedSec);
  const inGrid = placesHere.length > 1;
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
  const lastTier =
    lastVideoTier.current?.scopeKey === scopeKey
      ? lastVideoTier.current.tier
      : undefined;
  const selections = (placesHere.length > 0 ? placesHere : [null]).map(
    (place) =>
      selectTier(
        place
          ? tiersAt(entriesOf(place.cameraId), safeQuantizedSec, inGrid)
          : EMPTY_TIERS,
        lastTier,
      ),
  );
  // The first camera that has a video, else the lead one.
  const tierSelection = (selections.find(({ tier }) =>
    isProxyVideoTier(tier),
  ) ?? selections[0]) as ReviewVideoTierSelection;
  const { tier } = tierSelection;
  useEffect(() => {
    // The size of a grid's tiles says nothing of the connection.
    if (isProxyVideoTier(tier) && !inGrid) {
      lastVideoTier.current = { scopeKey, tier };
    }
  }, [inGrid, scopeKey, tier]);

  const pictureOff = visible && saveDataChoice === "off";
  const pictureOn = visible && !pictureOff && !pinnedUnavailable;
  const pickEntry = (cameraId: string | null, tier: string) =>
    pictureOn
      ? pickManifestEntryForTime(entriesOf(cameraId), tier, safeQuantizedSec)
      : null;
  const playedEntries = placesHere.map(({ cameraId }, index) => {
    const selection = selections[index] ?? tierSelection;
    // Without a video for this moment, or offline, a still can take its place.
    return pickEntry(
      cameraId,
      selection.reason === "waiting_for_proxy" ||
        selection.tier === "offline_slate"
        ? "full_res_still"
        : selection.tier,
    );
  });
  const tiles = placesHere.map(
    (place, index): ReviewPictureTile => ({
      ...place,
      entry: started
        ? (playedEntries[index] ?? null)
        : pickEntry(place.cameraId, "full_res_still"),
    }),
  );
  const firstEntry = (found: readonly (GuestManifestEntry | null)[]) =>
    found.find((entry) => entry !== null) ?? null;
  const playsTier = lastTier ?? (isProxyVideoTier(tier) ? tier : undefined);
  const videoAt = useMemo(() => {
    if (!started || !pictureOn) return null;
    if (entries.filter((entry) => isProxyVideoTier(entry.tier)).length < 2) {
      return null;
    }
    return (tile: number, tSec: number) => {
      const placesThen = places.at(tSec);
      const place = placesThen[tile];
      if (!place) return null;
      const files = entriesOf(place.cameraId);
      const then = selectTier(
        tiersAt(files, tSec, placesThen.length > 1),
        playsTier,
      );
      const entry = pickManifestEntryForTime(files, then.tier, tSec);
      return entry && isProxyVideoTier(entry.tier)
        ? { entry, look: place.look }
        : null;
    };
  }, [entries, entriesOf, pictureOn, places, playsTier, selectTier, started]);
  const clipsHold = tierSelection.saveData || budgetExhausted;
  const clipsPlay = started && pictureOn && !clipsHold;
  const clipAt = useMemo(() => {
    if (!clipsPlay) return null;
    return (key: string, tSec: number) => {
      const files = entriesOf(key);
      const then = selectTier(tiersAt(files, tSec, false), playsTier);
      const entry = pickManifestEntryForTime(files, then.tier, tSec);
      return entry && isProxyVideoTier(entry.tier) ? entry : null;
    };
  }, [clipsPlay, entriesOf, playsTier, selectTier]);
  const layersHere = pictureOn ? mediaLayersAt(layers, safeQuantizedSec) : [];
  const covered = layersHere.length > 0;
  // A link has no camera where b-roll hides it, so the b-roll is the picture there.
  const clipKey = layersHere.findLast(
    ({ kind, seeThrough }) => kind === "broll" && !seeThrough,
  )?.key;
  const pickClip = (tier: string) =>
    clipKey === undefined ? null : pickEntry(clipKey, tier);
  const playedEntry = firstEntry([...playedEntries, pickClip("proxy_360p")]);
  const activeEntry = firstEntry([
    ...tiles.map(({ entry }) => entry),
    clipKey === undefined
      ? null
      : (clipAt?.(clipKey, safeQuantizedSec) ?? null),
    pickClip("full_res_still"),
  ]);
  const waitingForPlay = activeEntry === null && playedEntry !== null;
  const heldBack =
    placesHere.some(({ cameraId }) => {
      const here = tiersAt(entriesOf(cameraId), safeQuantizedSec, inGrid);
      return here.proxy360p || here.proxy540p;
    }) &&
    (tierSelection.saveData || budgetExhausted);
  const pictureGap =
    pictureOn &&
    !covered &&
    !waitingForPlay &&
    !heldBack &&
    activeEntry === null;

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
      firstEntry(
        places
          .at(safeSec)
          .map(({ cameraId: shownId }) =>
            pickExactTierEntryForTime(
              entriesOf(shownId),
              "full_res_still",
              safeSec,
            ),
          ),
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
    tiles,
    mostTiles: places.most,
    activeEntry,
    videoAt,
    clipAt,
    clipsHold,
    covered,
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
