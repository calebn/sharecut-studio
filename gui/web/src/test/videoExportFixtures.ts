import type {
  SocialVideoClipRenderResponse,
  SocialVideoClipsRenderResponse,
  VideoExportRenderResponse,
} from "../api";
import type {
  VideoExportReadinessResponse,
  VideoHandoffExportResponse,
} from "../types/api.generated";

export function videoExportReadiness(
  overrides: Partial<VideoExportReadinessResponse> = {},
): VideoExportReadinessResponse {
  return {
    visible: true,
    preset_id: "youtube_1080p",
    status: "ready",
    blockers: [],
    warnings: [],
    master_audio_present: true,
    unsynced_cameras: 0,
    missing_media_count: 0,
    estimated_output_bytes: 256 * 1024 * 1024,
    required_disk_bytes: 512 * 1024 * 1024,
    available_disk_bytes: 20 * 1024 * 1024 * 1024,
    encoder_tier: "hw",
    encoder_name: "h264_videotoolbox",
    duration_sec: 120.5,
    ...overrides,
  };
}

export function videoHandoffResult(
  overrides: Partial<VideoHandoffExportResponse> = {},
): VideoHandoffExportResponse {
  return {
    format: "otio",
    output_relpath: "export/timeline.otio",
    handoff_digest: "sha256:handoff-abc123",
    bytes_written: 18432,
    video_clip_count: 4,
    audio_clip_count: 2,
    marker_count: 3,
    duration_sec: 120.5,
    ...overrides,
  };
}

export function videoExportRenderResult(
  overrides: Partial<VideoExportRenderResponse> = {},
): VideoExportRenderResponse {
  return {
    preset_id: "youtube_1080p",
    output_relpath: "export/youtube_1080p.mp4",
    total_chunks: 2,
    cache_hits: 1,
    chunks_rendered: 1,
    encoder_tier: "hw",
    encoder_used: "h264_videotoolbox",
    plan_digest: "plan-digest-sha256",
    bytes_written: 102400,
    duration_sec: 120.5,
    master_audio_muxed: true,
    warnings: [],
    ...overrides,
  };
}

export function socialVideoClipRenderResult(
  overrides: Partial<SocialVideoClipRenderResponse> = {},
): SocialVideoClipRenderResponse {
  return {
    clip_id: "clip-1",
    preset_id: "social_vertical",
    video_relpath: "export/clips/clip-1.mp4",
    sidecar_relpath: "export/clips/clip-1.json",
    captions_burned_in: true,
    encoder_used: "h264_videotoolbox",
    plan_digest: "clip-digest-sha256",
    bytes_written: 32768,
    duration_sec: 30,
    master_audio_muxed: true,
    warnings: [],
    ...overrides,
  };
}

export function socialVideoClipsRenderResult(
  overrides: Partial<SocialVideoClipsRenderResponse> = {},
): SocialVideoClipsRenderResponse {
  const summary = overrides.summary ?? "Exported 2 clips.";
  return {
    summary,
    notice: summary,
    cancelled: false,
    clips: [
      {
        video_relpath: "export/clips/Tea-time.mp4",
        bytes_written: 4 * 1024 * 1024,
        duration_sec: 32,
      },
      {
        video_relpath: "export/clips/A-dog.mp4",
        bytes_written: 6 * 1024 * 1024,
        duration_sec: 41,
      },
    ],
    warnings: [],
    ...overrides,
  };
}
