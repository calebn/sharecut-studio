import type { CameraImportResult } from "../api";
import type {
  VideoCameraPreflightResponse,
  VideoCameraSyncResponse,
  VideoFolderDiscoveryResponse,
} from "../types/api.generated";

export function videoImportPlan(
  overrides: Partial<VideoCameraPreflightResponse> = {},
): VideoCameraPreflightResponse {
  return {
    ready: true,
    files: [
      {
        path: "cam-a.mp4",
        size_bytes: 2_000_000_000,
        duration_sec: 3725,
        display_width: 3840,
        display_height: 2160,
        codec: "hevc",
        storage_mode: "copy",
        copy_bytes: 2_000_000_000,
        preview_bytes: 900_000_000,
        refusal: null,
      },
    ],
    source_bytes: 2_000_000_000,
    copy_bytes: 2_000_000_000,
    preview_bytes: 900_000_000,
    free_bytes: 50_000_000_000,
    enough_space: true,
    same_time: false,
    ...overrides,
  };
}

export function cameraImportResult(
  overrides: Partial<CameraImportResult> = {},
): CameraImportResult {
  return {
    name: "Host camera",
    files: 1,
    sound: {
      synced: ["Host camera"],
      not_heard: [],
      missing: [],
      changed: [],
      by_timecode: [],
      to_check: [],
    },
    sync_failed: false,
    sync_cancelled: false,
    ...overrides,
  };
}

export function videoCameraSyncResult(
  overrides: Partial<VideoCameraSyncResponse> = {},
): VideoCameraSyncResponse {
  return {
    results: [
      {
        camera_id: "cam-a",
        media_id: "media-a",
        lead_source_id: "mic-1",
        method: "waveform",
        confidence: 0.97,
        offset_sec: 0.12,
        synced: true,
        detail: "Waveform correlation aligned",
      },
    ],
    ...overrides,
  };
}

export function videoFolderDiscoveryResult(
  overrides: Partial<VideoFolderDiscoveryResponse> = {},
): VideoFolderDiscoveryResponse {
  return {
    vendor: "riverside",
    folder: "imports/riverside",
    people: [
      {
        speaker_label: "Alice",
        audio_paths: ["imports/riverside/Alice_audio.wav"],
        video_paths: ["imports/riverside/Alice_video.mp4"],
        chapter_groups: [
          {
            group_key: "single:Alice_video.mp4",
            camera_family: "single",
            file_paths: ["imports/riverside/Alice_video.mp4"],
            file_sizes: [1000],
          },
        ],
        suggested_track_id: "track-alice",
      },
    ],
    unmatched_paths: [],
    scanned_files: 2,
    truncated: false,
    ...overrides,
  };
}
