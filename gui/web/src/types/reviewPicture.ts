/** The picture of a review link, as the host sends it. */

export type GuestReviewPictureManifestEntry = {
  readonly tier: string;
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
  readonly localOnly?: boolean;
};

export type GuestReviewPictureTile = {
  readonly cameraId: string;
  /** The size of the camera's picture. */
  readonly width: number;
  readonly height: number;
  /** The crop, left out where the middle of the picture fills the tile. */
  readonly cx?: number;
  readonly cy?: number;
  readonly zoom?: number;
  /** Shows all of the picture, with room beside it. */
  readonly whole?: boolean;
};

/** The cameras on screen over a stretch of the show, the lead one first. */
export type GuestReviewPictureFrame = {
  readonly startSec: number;
  readonly endSec: number;
  readonly tiles: readonly GuestReviewPictureTile[];
};

/** B-roll, a still or a name title over the cameras. The key says nothing else about it. */
export type GuestReviewPictureLayer = {
  readonly key: string;
  readonly kind: "broll" | "still" | "lower_third";
  readonly startSec: number;
  readonly endSec: number;
  readonly row: number;
  /** Another one when its picture is. */
  readonly look: string;
  /** What a name title says first. */
  readonly name?: string;
  /** How b-roll goes into the frame, when its video can play. */
  readonly clip?: GuestReviewPictureTile;
  /** B-roll that the show under it can be seen through. It has no video, so its picture holds. */
  readonly seeThrough?: boolean;
};

export type GuestReviewPictureCaption = {
  readonly key: string;
  readonly startSec: number;
  readonly endSec: number;
  readonly lines: readonly string[];
};

/** What lies over the cameras. Each is left out where the show has none. */
export type GuestReviewPictureOver = {
  readonly layers?: readonly GuestReviewPictureLayer[];
  readonly captions?: readonly GuestReviewPictureCaption[];
  /** Another one when the captions look different. */
  readonly captionLook?: string;
};

export interface GuestReviewPictureSegment {
  index: number;
  hash: string;
  bytes: number;
  startSec: number;
  endSec: number;
}

export interface GuestReviewPicturePayload {
  enabled?: boolean;
  deliver_listen?: boolean;
  manifest?:
    | (GuestReviewPictureOver & {
        manifestVersion: string;
        entries: readonly GuestReviewPictureManifestEntry[];
        /** Left out by a version published before links showed grids and crops. */
        frames?: readonly GuestReviewPictureFrame[];
      })
    | null;
  pinnedVersion?: {
    versionId: string;
    versionLabel?: string;
    manifestVersion: string;
    expectedSegmentHashes: readonly string[];
  };
  versionedManifests?: {
    frozenManifest?: {
      versionId?: string;
      manifestVersion: string;
      segments: readonly GuestReviewPictureSegment[];
    };
    liveManifest?: {
      versionId?: string;
      manifestVersion: string;
      segments: readonly GuestReviewPictureSegment[];
    };
  };
  cameraId?: string;
  aspectRatio?: "16:9" | "9:16";
  egressBudget?: {
    capBytes: number;
    consumedBytes: number;
    nextSegmentBytes?: number;
  };
  egressExhausted?: boolean;
}
