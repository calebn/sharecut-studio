import { shareTokenFromKey } from "../shareMode";
import type {
  MonitorDeviceClass,
  MonitorInteractionMode,
} from "./frameSourceTiers";
import {
  type EgressBudgetInput,
  type PinnedReviewVersion,
  type RawGuestVideoManifest,
  REVIEW_SEGMENT_DURATION_SEC,
  type VersionedReviewManifest,
} from "./reviewPicture";

export type NavigatorConnectionSignals = {
  readonly online: boolean;
  /** On mobile data. Absent where the browser doesn't say. */
  readonly metered?: boolean;
  readonly networkSaveData?: boolean;
  readonly effectiveType?: string;
  readonly bandwidthMbps?: number;
};

export type MapReviewShareToPictureInput = {
  readonly videoEnabled: boolean;
  readonly pictureEnabled?: boolean;
  readonly deliverListen?: boolean;
  readonly guestMode: string | null;
  readonly shareCapabilities?: readonly string[] | null;
  readonly projectPath?: string | null;
  readonly shareToken?: string | null;
  readonly rawManifest: RawGuestVideoManifest | null;
  readonly pinnedVersion?: PinnedReviewVersion;
  readonly versionedManifests?: Readonly<{
    readonly frozenManifest?: VersionedReviewManifest;
    readonly liveManifest?: VersionedReviewManifest;
  }>;
  readonly frozenReview?: boolean;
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
  readonly previousVideoTier?: "proxy_360p" | "proxy_540p";
  readonly quantizedTimeSec?: number;
  readonly sourceSec?: number;
  readonly online?: boolean;
};

/** Structural subset aligned with `UseReviewPictureOptions` without crossing `services -> hooks`. */
export type MappedReviewPictureOptions = {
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
  readonly previousVideoTier?: "proxy_360p" | "proxy_540p";
  readonly quantizedTimeSec?: number;
  readonly sourceSec?: number;
  readonly online?: boolean;
};

/**
 * True for Deliver Listen / listen-only shares: explicit `deliver_listen` or
 * `listen` guest modes, or share capability lists that lack `"view"`.
 */
export function isDeliverListenShare(
  guestMode: string | null,
  shareCapabilities?: readonly string[] | null,
  deliverListenFlag?: boolean,
): boolean {
  if (deliverListenFlag === true) {
    return true;
  }
  const mode =
    typeof guestMode === "string" ? guestMode.trim().toLowerCase() : "";
  if (mode === "deliver_listen" || mode === "listen") {
    return true;
  }
  if (Array.isArray(shareCapabilities) && !shareCapabilities.includes("view")) {
    return true;
  }
  return false;
}

/** Every timeline second at which the picture can change, ascending. */
export function reviewPictureEdges(
  manifest: RawGuestVideoManifest | null | undefined,
): readonly number[] {
  const edges = new Set<number>();
  for (const { startSec, endSec } of manifest?.entries ?? []) {
    if (startSec !== undefined) edges.add(startSec);
    if (endSec !== undefined) edges.add(endSec);
  }
  return [...edges].sort((a, b) => a - b);
}

/**
 * Quantizes timeline seconds onto content-addressed 10 s segment boundaries
 * so Review-with-Picture follows play positions cleanly without hot `playheadSec` ticks.
 */
export function quantizeReviewTimeSec(
  sec: number | null | undefined,
  stepSec: number = REVIEW_SEGMENT_DURATION_SEC,
): number {
  if (
    sec === null ||
    sec === undefined ||
    !Number.isFinite(sec) ||
    sec < 0 ||
    !Number.isFinite(stepSec) ||
    stepSec <= 0
  ) {
    return 0;
  }
  return Math.floor(sec / stepSec) * stepSec;
}

type ConnectionLike = {
  readonly type?: unknown;
  readonly saveData?: unknown;
  readonly effectiveType?: unknown;
  readonly downlink?: unknown;
};

/** Reads browser network & Save-Data hints safely without `any` or throws in JSDOM/SSR. */
export function readNavigatorConnectionSignals(): NavigatorConnectionSignals {
  if (typeof navigator === "undefined") {
    return { online: true };
  }
  const online =
    typeof navigator.onLine === "boolean" ? navigator.onLine : true;
  let conn: ConnectionLike | null = null;
  if ("connection" in navigator) {
    const candidate = (navigator as { readonly connection?: unknown })
      .connection;
    if (typeof candidate === "object" && candidate !== null) {
      conn = candidate as ConnectionLike;
    }
  }
  if (!conn) {
    return { online };
  }
  const metered =
    typeof conn.type === "string" ? conn.type === "cellular" : undefined;
  const networkSaveData =
    typeof conn.saveData === "boolean" ? conn.saveData : undefined;
  const effectiveType =
    typeof conn.effectiveType === "string" ? conn.effectiveType : undefined;
  const bandwidthMbps =
    typeof conn.downlink === "number" &&
    Number.isFinite(conn.downlink) &&
    conn.downlink >= 0
      ? conn.downlink
      : undefined;
  return {
    online,
    ...(metered !== undefined ? { metered } : {}),
    ...(networkSaveData !== undefined ? { networkSaveData } : {}),
    ...(effectiveType !== undefined ? { effectiveType } : {}),
    ...(bandwidthMbps !== undefined ? { bandwidthMbps } : {}),
  };
}

function resolveStorageScope(input: MapReviewShareToPictureInput): string {
  const explicit = input.storageKeyScope?.trim();
  if (explicit) return explicit;
  const directToken = input.shareToken?.trim();
  if (directToken) return `share:${directToken}`;
  const pathToken = input.projectPath
    ? shareTokenFromKey(input.projectPath.trim())
    : null;
  if (pathToken) return `share:${pathToken}`;
  return "";
}

/**
 * Pure Review-with-Picture adapter (`VID-17` Slice 2) mapping guest share state
 * into `useReviewPicture` options while enforcing `PODCAST_VIDEO`, Deliver
 * Listen audio-only exclusion, strict frozen `pinnedVersion` fail-closed
 * behavior, and zero storage scope when disabled.
 */
export function mapReviewShareToPicture(
  input: MapReviewShareToPictureInput,
): MappedReviewPictureOptions {
  const videoEnabled = Boolean(input.videoEnabled);
  const deliverListen = isDeliverListenShare(
    input.guestMode,
    input.shareCapabilities,
    input.deliverListen,
  );
  const frozenMissingPin = input.frozenReview === true && !input.pinnedVersion;
  const pictureEnabled =
    input.pictureEnabled !== false &&
    !deliverListen &&
    !frozenMissingPin &&
    input.rawManifest !== null;

  if (!videoEnabled || !pictureEnabled || input.rawManifest === null) {
    return {
      videoEnabled: false,
      pictureEnabled: false,
      rawManifest: null,
      deviceClass: input.deviceClass,
      interactionMode: input.interactionMode,
      online: input.online ?? true,
      storageKeyScope: "",
    };
  }

  return {
    videoEnabled: true,
    pictureEnabled: true,
    rawManifest: input.rawManifest,
    pinnedVersion: input.pinnedVersion,
    versionedManifests: input.versionedManifests,
    bandwidthMbps: input.bandwidthMbps,
    egressBudget: input.egressBudget,
    deviceClass: input.deviceClass ?? "desktop",
    interactionMode: input.interactionMode ?? "playing",
    networkSaveData: input.networkSaveData,
    effectiveType: input.effectiveType,
    metered: input.metered,
    egressExhausted: input.egressExhausted,
    storageKeyScope: resolveStorageScope(input),
    cameraId: input.cameraId,
    previousVideoTier: input.previousVideoTier,
    quantizedTimeSec: input.quantizedTimeSec,
    sourceSec: input.sourceSec,
    online: input.online ?? true,
  };
}
