import type { OverlayEntryResponse, OverlayListResponse } from "../api";

export function overlayEntry(
  overrides: Partial<OverlayEntryResponse> = {},
): OverlayEntryResponse {
  return {
    id: "ov-1",
    kind: "lower_third",
    start_sec: 2.0,
    end_sec: 6.0,
    duration_sec: 4.0,
    ref: "speaker-1",
    z: 0,
    framing: null,
    media_path: null,
    ...overrides,
  };
}

export function overlayListResponse(
  overrides: Partial<OverlayListResponse> = {},
): OverlayListResponse {
  const overlays = overrides.overlays ?? [overlayEntry()];
  return {
    visible: true,
    overlays,
    total_count: overlays.length,
    counts_by_kind: { lower_third: overlays.length },
    aspect: "16:9",
    width: 1920,
    height: 1080,
    overlays_digest: "digest-overlays-1",
    ...overrides,
  };
}

/** The reply `submitDocumentCommand` gives for an applied overlay command. */
export function overlayCommandReply(
  overrides: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    command: { payload: { result: { changed: true, overlay_id: "ov-1" } } },
    history_head_id: "head-2",
    ...overrides,
  };
}
