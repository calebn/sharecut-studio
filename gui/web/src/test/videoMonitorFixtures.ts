import type { ShowPictureRow, ShowTimelines } from "../api";
import type {
  VideoCameraMediaResponse,
  VideoCameraPrepareResponse,
  VideoCameraResponse,
  VideoCameraTimelineResponse,
  VideoManifestResponse,
  VideoStillResponse,
} from "../types/api.generated";

export function videoCameraMedia(
  overrides: Partial<VideoCameraMediaResponse> = {},
): VideoCameraMediaResponse {
  return {
    media_id: "media-a",
    source_id: "source-a",
    kind: "video",
    label: "Camera A",
    display_path: "cameras/cam-a.mp4",
    storage_mode: "linked",
    quick_fp: "fp-cam-a",
    size_bytes: 1_048_576,
    duration_sec: 120,
    width: 1920,
    height: 1080,
    codec: "h264",
    synced: true,
    sync: [
      {
        id: "sync-a",
        lead_source_id: "host-mic",
        offset_sec: 0,
        drift_ppm: 0,
        lip_offset_ms: 0,
        method: "waveform",
        confidence: 0.98,
        confirmed: true,
        synced: true,
      },
    ],
    ...overrides,
  };
}

export function videoCamera(
  overrides: Partial<VideoCameraResponse> = {},
): VideoCameraResponse {
  return {
    camera_id: "cam-a",
    label: "Host camera",
    follows_track_id: "track-host",
    wide: false,
    media: [videoCameraMedia()],
    ...overrides,
  };
}

export function videoManifest(
  overrides: Partial<VideoManifestResponse> = {},
): VideoManifestResponse {
  return {
    schema_version: 1,
    audience: "host",
    quick_fp: "fp-cam-a",
    duration_sec: 120,
    tiers: {
      "540p": [
        {
          index: 0,
          start_sec: 0,
          end_sec: 60,
          byte_size: 512_000,
          asset_key: "proxies/fp-cam-a/540p/0000.mp4",
        },
      ],
      "360p": [
        {
          index: 0,
          start_sec: 0,
          end_sec: 60,
          byte_size: 256_000,
          asset_key: "proxies/fp-cam-a/360p/0000.mp4",
        },
      ],
    },
    sprites: [
      {
        sheet_index: 0,
        byte_size: 64_000,
        asset_key: "sprites/fp-cam-a/0000.jpg",
      },
    ],
    stills: [],
    dropped: 0,
    ...overrides,
  };
}

export function videoStill(
  overrides: Partial<VideoStillResponse> = {},
): VideoStillResponse {
  return {
    quick_fp: "fp-cam-a",
    asset_key: "stills/fp-cam-a/12500.jpg",
    pts_ms: 12500,
    byte_size: 48_000,
    cached: true,
    within_budget: true,
    ...overrides,
  };
}

export function videoPrepareRow(
  overrides: Partial<VideoCameraPrepareResponse> = {},
): VideoCameraPrepareResponse {
  return {
    quick_fp: "fp-cam-a",
    state: "ready",
    done: 3,
    total: 3,
    failed: 0,
    error_code: null,
    dropped: 0,
    missing_file: null,
    ...overrides,
  };
}

/** Show 0-10 and 10-15 from the first file around a cut, a hole, then the second file. */
export function cutTimeline(
  overrides: Partial<VideoCameraTimelineResponse> = {},
): VideoCameraTimelineResponse {
  return {
    camera_id: "cam-a",
    synced: true,
    files: ["fp-cam-a", "fp-cam-a-2"],
    spans: [
      [0, 10, 0, 3, 1],
      [10, 15, 0, 43, 1],
      [20, 30, 1, 0, 1],
    ],
    ...overrides,
  };
}

/** A camera whose file runs with the show, and has a picture from when to when. */
export function timelineWithPicture(
  quickFp: string,
  ...rows: readonly (readonly [number, number])[]
): VideoCameraTimelineResponse {
  return cutTimeline({
    files: [quickFp],
    spans: rows.map(([start, end]) => [start, end, 0, start, 1]),
  });
}

/** The host's answer about the show: each camera's files and what is on screen. */
export function showTimelines(
  cameras: ShowTimelines["cameras"] = {},
  picture: readonly ShowPictureRow[] = [],
  standIns: ShowTimelines["standIns"] = [],
): ShowTimelines {
  return { cameras, picture, standIns };
}
