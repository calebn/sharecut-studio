import { useSyncExternalStore } from "react";
import type {
  GuestReviewPictureEgressBudgetResponse,
  GuestReviewPictureFrameResponse,
  GuestReviewPictureLayerResponse,
  GuestReviewPictureManifestEntryResponse,
  GuestReviewPicturePinnedVersionResponse,
  GuestReviewPictureResponse,
  GuestReviewPictureSegmentResponse,
  GuestReviewPictureTileResponse,
  GuestReviewPictureVersionedManifestResponse,
} from "../types/api.generated";
import type {
  GuestReviewPictureFrame,
  GuestReviewPictureLayer,
  GuestReviewPictureManifestEntry,
  GuestReviewPictureOver,
  GuestReviewPicturePayload,
  GuestReviewPictureSegment,
  GuestReviewPictureTile,
} from "../types/reviewPicture";
import { jsonEqual } from "../utils/jsonEqual";

const guestBootstrapSeeds = new Map<string, GuestReviewPicturePayload | null>();
const listeners = new Set<() => void>();

function notify(): void {
  for (const listener of [...listeners]) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function normalizeProjectKey(projectKey: string | null | undefined): string {
  return projectKey?.trim() ?? "";
}

function normalizeEntry(
  raw:
    | GuestReviewPictureManifestEntryResponse
    | GuestReviewPictureManifestEntry,
): GuestReviewPictureManifestEntry {
  const localOnly =
    "localOnly" in raw && typeof raw.localOnly === "boolean"
      ? raw.localOnly
      : undefined;
  return {
    tier: raw.tier,
    uri: raw.uri,
    ...(raw.segmentIndex != null ? { segmentIndex: raw.segmentIndex } : {}),
    ...(raw.segmentHash != null ? { segmentHash: raw.segmentHash } : {}),
    ...(raw.bytes != null ? { bytes: raw.bytes } : {}),
    ...(raw.startSec != null ? { startSec: raw.startSec } : {}),
    ...(raw.endSec != null ? { endSec: raw.endSec } : {}),
    ...(raw.mediaStartSec != null ? { mediaStartSec: raw.mediaStartSec } : {}),
    ...(raw.mediaRate != null ? { mediaRate: raw.mediaRate } : {}),
    ...(raw.cameraId != null ? { cameraId: raw.cameraId } : {}),
    ...(localOnly !== undefined ? { localOnly } : {}),
  };
}

function normalizeTile({
  cameraId,
  width,
  height,
  cx,
  cy,
  zoom,
  whole,
}: GuestReviewPictureTileResponse | GuestReviewPictureTile) {
  return {
    cameraId,
    width,
    height,
    ...(cx != null ? { cx } : {}),
    ...(cy != null ? { cy } : {}),
    ...(zoom != null ? { zoom } : {}),
    ...(whole ? { whole } : {}),
  };
}

function normalizeFrame({
  startSec,
  endSec,
  tiles,
}:
  | GuestReviewPictureFrameResponse
  | GuestReviewPictureFrame): GuestReviewPictureFrame {
  return {
    startSec,
    endSec,
    tiles: tiles.map(normalizeTile),
  };
}

function normalizeLayer({
  key,
  kind,
  startSec,
  endSec,
  row,
  look,
  name,
  clip,
  seeThrough,
}:
  | GuestReviewPictureLayerResponse
  | GuestReviewPictureLayer): GuestReviewPictureLayer {
  return {
    key,
    kind,
    startSec,
    endSec,
    row,
    look,
    ...(name != null ? { name } : {}),
    ...(clip != null ? { clip: normalizeTile(clip) } : {}),
    ...(seeThrough ? { seeThrough } : {}),
  };
}

function normalizeOver({
  layers,
  captions,
  captionLook,
}: NonNullable<
  (GuestReviewPictureResponse | GuestReviewPicturePayload)["manifest"]
>): GuestReviewPictureOver {
  return {
    ...(layers != null ? { layers: layers.map(normalizeLayer) } : {}),
    ...(captions != null ? { captions } : {}),
    ...(captionLook != null ? { captionLook } : {}),
  };
}

function normalizeSegment(
  raw: GuestReviewPictureSegmentResponse | GuestReviewPictureSegment,
): GuestReviewPictureSegment {
  return {
    index: raw.index,
    hash: raw.hash,
    bytes: raw.bytes,
    startSec: raw.startSec,
    endSec: raw.endSec,
  };
}

function normalizeVersionedManifest(
  raw:
    | GuestReviewPictureVersionedManifestResponse
    | NonNullable<
        NonNullable<
          GuestReviewPicturePayload["versionedManifests"]
        >["liveManifest"]
      >
    | null
    | undefined,
) {
  if (!raw) return undefined;
  return {
    ...(raw.versionId != null ? { versionId: raw.versionId } : {}),
    manifestVersion: raw.manifestVersion,
    segments: raw.segments.map(normalizeSegment),
  };
}

function normalizePinnedVersion(
  raw:
    | GuestReviewPicturePinnedVersionResponse
    | NonNullable<GuestReviewPicturePayload["pinnedVersion"]>
    | null
    | undefined,
) {
  if (!raw) return undefined;
  return {
    versionId: raw.versionId,
    ...(raw.versionLabel != null ? { versionLabel: raw.versionLabel } : {}),
    manifestVersion: raw.manifestVersion,
    expectedSegmentHashes: [...raw.expectedSegmentHashes],
  };
}

function normalizeAspectRatio(
  raw: GuestReviewPictureResponse | GuestReviewPicturePayload,
): GuestReviewPicturePayload["aspectRatio"] {
  const { aspectRatio } = raw;
  return aspectRatio === "16:9" || aspectRatio === "9:16"
    ? aspectRatio
    : undefined;
}

function normalizeEgressBudget(
  raw:
    | GuestReviewPictureEgressBudgetResponse
    | NonNullable<GuestReviewPicturePayload["egressBudget"]>
    | null
    | undefined,
) {
  if (!raw) return undefined;
  return {
    capBytes: raw.capBytes,
    consumedBytes: raw.consumedBytes,
    ...(raw.nextSegmentBytes != null
      ? { nextSegmentBytes: raw.nextSegmentBytes }
      : {}),
  };
}

/**
 * Normalizes OpenAPI-nullable optional fields into the strict `GuestReviewPicturePayload` shape
 * consumed by `GuestReviewPicture` and `useReviewPicture`. Returns `null` when absent.
 */
export function normalizeGuestReviewPicture(
  raw:
    | GuestReviewPictureResponse
    | GuestReviewPicturePayload
    | null
    | undefined,
): GuestReviewPicturePayload | null {
  if (!raw?.manifest) return null;
  const frozenManifest = normalizeVersionedManifest(
    raw.versionedManifests?.frozenManifest,
  );
  const liveManifest = normalizeVersionedManifest(
    raw.versionedManifests?.liveManifest,
  );
  const pinnedVersion = normalizePinnedVersion(raw.pinnedVersion);
  const aspectRatio = normalizeAspectRatio(raw);
  const egressBudget = normalizeEgressBudget(raw.egressBudget);
  const versionedManifests =
    frozenManifest !== undefined || liveManifest !== undefined
      ? {
          ...(frozenManifest !== undefined ? { frozenManifest } : {}),
          ...(liveManifest !== undefined ? { liveManifest } : {}),
        }
      : undefined;

  return {
    ...(raw.enabled !== undefined ? { enabled: raw.enabled } : {}),
    ...(raw.deliver_listen !== undefined
      ? { deliver_listen: raw.deliver_listen }
      : {}),
    manifest: {
      manifestVersion: raw.manifest.manifestVersion,
      entries: raw.manifest.entries.map(normalizeEntry),
      ...(raw.manifest.frames != null
        ? { frames: raw.manifest.frames.map(normalizeFrame) }
        : {}),
      ...normalizeOver(raw.manifest),
    },
    ...(pinnedVersion !== undefined ? { pinnedVersion } : {}),
    ...(versionedManifests !== undefined ? { versionedManifests } : {}),
    ...(raw.cameraId != null ? { cameraId: raw.cameraId } : {}),
    ...(aspectRatio !== undefined ? { aspectRatio } : {}),
    ...(egressBudget !== undefined ? { egressBudget } : {}),
    ...(raw.egressExhausted != null
      ? { egressExhausted: raw.egressExhausted }
      : {}),
  };
}

/** Seed, update, or clear initial guest review picture payload for *projectKey* from review bootstrap. */
export function rememberGuestReviewPicture(
  projectKey: string | null,
  data: GuestReviewPicturePayload | null,
): void {
  const key = normalizeProjectKey(projectKey);
  // Most reads bring nothing new, and the picture on screen then stays as it is.
  if (!key || jsonEqual(guestBootstrapSeeds.get(key), data)) return;
  guestBootstrapSeeds.set(key, data);
  notify();
}

/** Read cached guest review picture seed for *projectKey*, or `null` when absent or cleared. */
export function readGuestReviewPictureSeed(
  projectKey: string | null,
): GuestReviewPicturePayload | null {
  const key = normalizeProjectKey(projectKey);
  return key ? (guestBootstrapSeeds.get(key) ?? null) : null;
}

/** Reactively read the bootstrap-seeded guest review picture payload for *projectKey*. */
export function useGuestReviewPictureSeed(
  projectKey: string | null,
): GuestReviewPicturePayload | null {
  const key = normalizeProjectKey(projectKey);
  return useSyncExternalStore(
    subscribe,
    () => (key ? (guestBootstrapSeeds.get(key) ?? null) : null),
    () => null,
  );
}

/** Clear all cached bootstrap review picture seeds (used between tests). */
export function resetReviewPictureSync(): void {
  guestBootstrapSeeds.clear();
  notify();
}
