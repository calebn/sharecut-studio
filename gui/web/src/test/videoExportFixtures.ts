import type {
  SocialVideoClipRenderResponse,
  VideoExportRenderResponse,
} from "../api";
import type {
  EncoderCandidateResponse,
  ProjectChunkExportPlanResponse,
  SocialVideoClipPlanResponse,
  VideoExportReadinessResponse,
  VideoHandoffExportResponse,
} from "../types/api.generated";

export function encoderCandidate(
  overrides: Partial<EncoderCandidateResponse> = {},
): EncoderCandidateResponse {
  return {
    tier: "hw",
    codec: "h264",
    encoder_name: "h264_videotoolbox",
    max_pixels: 3840 * 2160,
    ...overrides,
  };
}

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

export function videoExportPlanResult(
  overrides: Partial<ProjectChunkExportPlanResponse> = {},
): ProjectChunkExportPlanResponse {
  const activeEncoder = encoderCandidate();
  const entry0 = {
    index: 0,
    start_sec: 0,
    end_sec: 60,
    frame_count: 1800,
    chunk_hash: "chunk-hash-0",
    cache_hit: true,
    artifact_relpath: "cache/video_chunks/chunk-0.mp4",
  };
  const entry1 = {
    index: 1,
    start_sec: 60,
    end_sec: 120.5,
    frame_count: 1815,
    chunk_hash: "chunk-hash-1",
    cache_hit: false,
    artifact_relpath: "cache/video_chunks/chunk-1.mp4",
  };
  return {
    preset_id: "youtube_1080p",
    width: 1920,
    height: 1080,
    fps: { num: 30, den: 1, fps: 30 },
    duration_sec: 120.5,
    encoder_ladder: [activeEncoder],
    active_encoder: activeEncoder,
    chunks: [
      {
        index: 0,
        start_sec: 0,
        end_sec: 60,
        frame_count: 1800,
        shot_spans: [],
        overlays: [],
        captions_digest: "captions-0",
        preset_id: "youtube_1080p",
        width: 1920,
        height: 1080,
        fps: { num: 30, den: 1, fps: 30 },
      },
    ],
    render_plan: {
      preset_id: "youtube_1080p",
      encoder: activeEncoder,
      entries: [entry0, entry1],
      cache_hits: [entry0],
      chunks_to_render: [entry1],
    },
    total_chunks: 2,
    cached_chunks: 1,
    chunks_to_render: 1,
    ...overrides,
  };
}

export function socialVideoClipPlanResult(
  overrides: Partial<SocialVideoClipPlanResponse> = {},
): SocialVideoClipPlanResponse {
  const activeEncoder = encoderCandidate();
  return {
    clip_id: "clip-1",
    preset_id: "social_vertical",
    start_sec: 12,
    end_sec: 42,
    duration_sec: 30,
    video_relpath: "export/social/clip-1.mp4",
    sidecar_relpath: "export/social/clip-1.json",
    sidecar_written: true,
    plan: {
      clip_id: "clip-1",
      video_relpath: "export/social/clip-1.mp4",
      sidecar_relpath: "export/social/clip-1.json",
      sidecar: {
        schema_version: 1,
        clip_id: "clip-1",
        video_relpath: "export/social/clip-1.mp4",
        preset_id: "social_vertical",
        aspect: "9:16",
        width: 1080,
        height: 1920,
        duration_sec: 30,
        master_audio_sha256: "master-sha256",
        subplan_hash: "subplan-sha256",
        encoder: activeEncoder,
        captions_format: "burned_in",
      },
    },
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
