import type {
  VideoCacheEvictionResponse,
  VideoOtherPreviewsResponse,
  VideoProxyStorageResponse,
} from "../types/api.generated";

const GB = 1024 * 1024 * 1024;
const MB = 1024 * 1024;

const DEFAULT_STORAGE: VideoProxyStorageResponse = {
  visible: true,
  redirected_for_cloud_sync: false,
  cloud_sync_provider: null,
  budget_bytes: 20 * GB,
  volume_total_bytes: 500 * GB,
  volume_free_bytes: 180 * GB,
  total_used_bytes: 2 * GB,
  reclaimable_bytes: 1500 * MB,
  pinned_bytes: 548 * MB,
  over_budget: false,
  entry_count: 12,
  proxies_540p_bytes: 900 * MB,
  proxies_360p_bytes: 300 * MB,
  proxies_1080p_bytes: 600 * MB,
  sprites_bytes: 120 * MB,
  stills_bytes: 128 * MB,
  other_bytes: 0,
  export_pieces_bytes: 0,
  export_pieces_in_use: false,
};

export function videoStorageStatus(
  overrides: Partial<VideoProxyStorageResponse> = {},
): VideoProxyStorageResponse {
  return { ...DEFAULT_STORAGE, ...overrides };
}

/** Previews of other episodes; without overrides there are none. */
export function otherPreviews(
  overrides: Partial<VideoOtherPreviewsResponse> = {},
): VideoOtherPreviewsResponse {
  return {
    episodes: 0,
    bytes: 0,
    freeable_bytes: 0,
    counted_bytes: 0,
    episodes_not_counted: 0,
    ...overrides,
  };
}

export function videoEvictionResult(
  overrides: Partial<VideoCacheEvictionResponse> = {},
): VideoCacheEvictionResponse {
  return {
    evicted_quick_fps: ["old-cam-fp"],
    skipped_active_quick_fps: ["active-cam-fp"],
    skipped_unsafe_entries: [],
    bytes_freed: 1500 * MB,
    bytes_before: 2 * GB,
    bytes_after: 548 * MB,
    budget_bytes: 20 * GB,
    export_pieces_bytes_freed: 0,
    ...overrides,
  };
}
