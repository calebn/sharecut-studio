import type {
  AutoReframeResponse,
  CaptionsConfigResponse,
  ReframeUpdateResponse,
  RenderedCaptionsResponse,
} from "../types/api.generated";

export function reframeUpdate(
  overrides: Partial<ReframeUpdateResponse> = {},
): ReframeUpdateResponse {
  return {
    target_kind: "camera",
    target_id: "cam-a",
    aspect: "9:16",
    cx: 0.5,
    cy: 0.42,
    zoom: 1.25,
    cleared: false,
    ...overrides,
  };
}

export function autoReframeResult(
  overrides: Partial<AutoReframeResponse> = {},
): AutoReframeResponse {
  return {
    camera_id: "cam-a",
    aspect: "9:16",
    cx: 0.48,
    cy: 0.36,
    zoom: 1.2,
    source: "face_pass",
    pixel_crop: { x: 420, y: 0, width: 608, height: 1080 },
    sampled_frames: 24,
    face_frames: 22,
    face_count_median: 1,
    split_recommended: false,
    outlier_count: 1,
    confidence: 0.94,
    applied: false,
    ...overrides,
  };
}

export function captionsConfig(
  overrides: Partial<CaptionsConfigResponse> = {},
): CaptionsConfigResponse {
  return {
    enabled: true,
    style_id: "default",
    max_lines: 2,
    ...overrides,
  };
}

export function renderedCaptions(
  overrides: Partial<RenderedCaptionsResponse> = {},
): RenderedCaptionsResponse {
  return {
    fmt: "ass",
    aspect: "9:16",
    width: 1080,
    height: 1920,
    highlight_active_word: false,
    cue_count: 14,
    word_count: 68,
    captions_digest: "deadbeef1234",
    text: "[Script Info]\nTitle: ShareCut Captions\n",
    ...overrides,
  };
}
