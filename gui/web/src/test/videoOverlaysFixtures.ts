import type {
  BrandTemplateResponse,
  OverlayEntryResponse,
  OverlayLayoutPlanResponse,
  OverlayListResponse,
  OverlayMutationResponse,
  OverlayRippleResponse,
} from "../api";

export function brandTemplateResponse(
  overrides: Partial<BrandTemplateResponse> = {},
): BrandTemplateResponse {
  return {
    name: "Studio Brand",
    font_family: "Inter",
    primary_color: "var(--color-accent)",
    secondary_color: "var(--color-bg-surface)",
    text_color: "var(--color-text-primary)",
    background_color: "var(--color-bg-elevated)",
    background_opacity: 0.9,
    caption_style_preset: "clean",
    corner_radius_px: 12,
    lower_third_duration_sec: 4.0,
    ...overrides,
  };
}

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
    brand_template: brandTemplateResponse(),
    ...overrides,
  };
}

export function overlayMutationResponse(
  overrides: Partial<OverlayMutationResponse> = {},
): OverlayMutationResponse {
  const entry =
    overrides.overlay === undefined ? overlayEntry() : overrides.overlay;
  const overlays = overrides.overlays ?? (entry !== null ? [entry] : []);
  return {
    operation: "add",
    overlay_id: entry?.id ?? "ov-1",
    overlay: entry,
    overlays,
    total_count: overlays.length,
    overlays_digest: "digest-overlays-2",
    registered_source_id: null,
    ...overrides,
  };
}

export function overlayLayoutPlanResponse(
  overrides: Partial<OverlayLayoutPlanResponse> = {},
): OverlayLayoutPlanResponse {
  return {
    t_sec: 3.0,
    aspect: "16:9",
    width: 1920,
    height: 1080,
    phone_single_row: false,
    active_count: 1,
    items: [
      {
        overlay_id: "ov-1",
        kind: "lower_third",
        ref: "speaker-1",
        row: 0,
        start_sec: 2.0,
        end_sec: 6.0,
        z_index: 0,
        alpha: 1.0,
        rect: { x: 96, y: 820, width: 844, height: 118 },
        display_name: "Ada Lovelace",
        subtitle: "Host",
      },
    ],
    overlays_digest: "digest-overlays-1",
    brand_template: brandTemplateResponse(),
    ...overrides,
  };
}

export function overlayRippleResponse(
  overrides: Partial<OverlayRippleResponse> = {},
): OverlayRippleResponse {
  const overlays = overrides.overlays ?? [
    overlayEntry({ start_sec: 1.0, end_sec: 5.0 }),
  ];
  return {
    coordinate_space: "sequential",
    edit_count: 1,
    removed_ids: [],
    remaining_count: overlays.length,
    overlays,
    overlays_digest: "digest-overlays-3",
    ...overrides,
  };
}
