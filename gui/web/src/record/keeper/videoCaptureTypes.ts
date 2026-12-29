/** What the two ways to record a camera in a browser share. Browser parts come in through `factories`. */

import type { SyncSound } from "./syncSound";
import {
  VIDEO_CAPTURE_FRAGMENT_SEC,
  VIDEO_RUNG_SPECS,
} from "./videoCapabilities";
import type { ActiveVideoRungId } from "./videoKeeperJournal";

export const DEFAULT_FRAGMENT_DURATION_MS = VIDEO_CAPTURE_FRAGMENT_SEC * 1000;

export type BrowserVideoFragment = {
  readonly data: Uint8Array;
  readonly initData?: Uint8Array;
  readonly durationSec: number;
  readonly ptsSec: number;
  readonly hasKeyframe?: boolean;
  /** With the first fragment: how long after the capture's start its first picture came. */
  readonly startDelaySec?: number;
};

export type MediaStreamTrackLike = {
  readonly id?: string;
  /** The camera gives no pictures for now, as in a phone call. */
  readonly muted?: boolean;
  readonly addEventListener?: (
    type: "unmute",
    listener: (event: { readonly timeStamp: number }) => void,
    options: { once: true },
  ) => void;
  readonly stop?: () => void;
  readonly clone?: () => MediaStreamTrackLike;
  readonly getSettings?: () => {
    readonly width?: number;
    readonly height?: number;
  };
  readonly applyConstraints?: (picture: {
    readonly width: number;
    readonly height: number;
    readonly frameRate: number;
  }) => Promise<void>;
  /** Chromium: what became of the camera's pictures since it was turned on. */
  readonly stats?: {
    readonly totalFrames: number;
    readonly deliveredFrames: number;
    readonly discardedFrames: number;
  };
};

export type MediaStreamLike = {
  getVideoTracks(): readonly MediaStreamTrackLike[];
};

export type BlobLike = {
  readonly size: number;
  arrayBuffer(): Promise<ArrayBuffer>;
};

export type MediaRecorderEventLike = {
  readonly data?: BlobLike | null;
  readonly timecode?: number;
  readonly timeStamp?: number;
};

export type MediaRecorderLike = {
  readonly state: string;
  readonly mimeType?: string;
  ondataavailable: ((event: MediaRecorderEventLike) => void) | null;
  onerror: ((event: unknown) => void) | null;
  onstop: (() => void) | null;
  start(timeslice?: number): void;
  stop(): void;
};

export type VideoFrameLike = {
  readonly timestamp?: number | null;
  readonly duration?: number | null;
  close(): void;
};

export type VideoEncoderChunkLike = {
  readonly byteLength: number;
  readonly type?: "key" | "delta";
  readonly timestamp?: number | null;
  readonly duration?: number | null;
  copyTo(destination: Uint8Array): void;
};

export type VideoEncoderConfigLike = {
  readonly codec: string;
  readonly width: number;
  readonly height: number;
  readonly bitrate: number;
  readonly framerate: number;
  readonly hardwareAcceleration?: string;
  readonly latencyMode?: string;
};

export type VideoEncoderLike = {
  readonly state?: string;
  readonly encodeQueueSize?: number;
  configure(config: VideoEncoderConfigLike): void;
  encode(
    frame: VideoFrameLike,
    options?: { readonly keyFrame?: boolean },
  ): void;
  flush(): Promise<void>;
  close(): void;
};

export type ReadableStreamReaderLike<T> = {
  read(): Promise<{ readonly done: boolean; readonly value?: T }>;
  cancel(reason?: unknown): Promise<void>;
};

export type MediaStreamTrackProcessorLike = {
  readonly readable: {
    getReader(): ReadableStreamReaderLike<VideoFrameLike>;
  };
};

export type VideoEncoderInitLike = {
  readonly output: (chunk: VideoEncoderChunkLike) => void;
  readonly error: (err: unknown) => void;
};

export type BrowserVideoCaptureFactories = {
  readonly isMediaRecorderTypeSupported?: (mime: string) => boolean;
  readonly createMediaRecorder?: (
    stream: MediaStreamLike,
    options: {
      readonly mimeType: string;
      readonly videoBitsPerSecond?: number;
      readonly audioBitsPerSecond?: number;
      readonly videoKeyFrameIntervalDuration?: number;
    },
  ) => MediaRecorderLike;
  readonly joinTracks?: (
    tracks: readonly MediaStreamTrackLike[],
  ) => MediaStreamLike;
  readonly createTrackProcessor?: (
    track: MediaStreamTrackLike,
  ) => MediaStreamTrackProcessorLike;
  readonly createVideoEncoder?: (
    init: VideoEncoderInitLike,
  ) => VideoEncoderLike;
};

export type BrowserVideoCaptureOptions = {
  readonly tier: "K2" | "K3";
  readonly stream: MediaStreamLike;
  /** Goes into the file beside the picture, and is closed with the capture. K3 only. */
  readonly sound?: SyncSound | null;
  /**
   * The sound has stopped coming, or the recorder waits for it: both can cost picture, so the
   * caller stops this capture and records on without sound. Told once.
   */
  readonly onSoundStalled?: () => void;
  /**
   * The recorder of a smaller picture failed before anything came of it. The one before it
   * is over, so the caller stops this capture and records on with the whole picture.
   */
  readonly onSmallerFailed?: () => void;
  readonly initialRung?: ActiveVideoRungId;
  /** Recorded in the camera's place, and stopped with the capture: `openSmallerPicture`. K3 only. */
  readonly smaller?: MediaStreamTrackLike | null;
  readonly mimeType?: string | null;
  readonly fragmentDurationMs?: number;
  readonly onFragment: (fragment: BrowserVideoFragment) => Promise<void> | void;
  readonly onError?: (error: Error) => void;
  readonly factories?: BrowserVideoCaptureFactories;
};

export type BrowserVideoCaptureSession = {
  readonly tier: "K2" | "K3";
  readonly mimeType: string | null;
  readonly currentRung: () => ActiveVideoRungId;
  /**
   * Records on at *rung*. *between* runs once all that was recorded before has been given
   * to `onFragment`, and before anything of what comes after. Rejects, and records on as it
   * did, when this browser can't.
   */
  readonly reconfigure: (
    rung: ActiveVideoRungId,
    between: () => Promise<void>,
  ) => Promise<void>;
  readonly stop: () => Promise<void>;
};

export const roundSec = (sec: number): number =>
  Math.round(sec * 1_000_000) / 1_000_000 || 0;

export function toError(err: unknown): Error {
  return err instanceof Error ? err : new Error(String(err));
}

export function buildEncoderConfig(
  rung: ActiveVideoRungId,
): VideoEncoderConfigLike {
  const spec = VIDEO_RUNG_SPECS[rung];
  if (!spec || !spec.codecString || spec.width <= 0 || spec.height <= 0) {
    throw new RangeError(`Unsupported active video rung: ${String(rung)}`);
  }
  return {
    codec: spec.codecString,
    width: spec.width,
    height: spec.height,
    bitrate: spec.targetBitrateBps,
    framerate: spec.fps,
    latencyMode: "realtime",
  };
}

export function sanitizeFragmentMs(
  fragmentDurationMs: number | undefined,
): number {
  const ms = fragmentDurationMs ?? DEFAULT_FRAGMENT_DURATION_MS;
  if (!Number.isFinite(ms) || ms <= 0) {
    throw new RangeError("fragmentDurationMs must be a positive finite number");
  }
  return ms;
}

export function resolvePrimaryVideoTrack(
  stream: MediaStreamLike,
): MediaStreamTrackLike {
  const track = stream.getVideoTracks()[0];
  if (!track) {
    throw new Error("MediaStream has no active video track");
  }
  return track;
}
