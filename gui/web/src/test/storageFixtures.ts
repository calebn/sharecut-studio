import type {
  StorageBucketResponse,
  StoragePanelResponse,
} from "../api/projectStorage";

const GB = 1024 * 1024 * 1024;
const tally = (count = 0, bytes = 0) => ({ count, bytes });

export const STUDIO_BUCKET: StorageBucketResponse = {
  name: "studio",
  bucket: "long-way-round",
  endpoint_url: "https://account.r2.cloudflarestorage.com",
  region: "auto",
  has_key: true,
};

type Overrides = Partial<Omit<StoragePanelResponse, "status">> & {
  status?: Partial<Omit<StoragePanelResponse["status"], "files">>;
  files?: Partial<StoragePanelResponse["status"]["files"]>;
};

/** A project that keeps originals here and in `studio`, two of six still to copy. */
export function storagePanel({
  status,
  files,
  ...rest
}: Overrides = {}): StoragePanelResponse {
  return {
    status: {
      stored_mode: "hybrid",
      effective_mode: "hybrid",
      target: "byo",
      byo_profile: "studio",
      workspace_id: null,
      warnings: [],
      reason: null,
      ...status,
      files: {
        here: tally(2, 1.2 * GB),
        copied: tally(4, 2 * GB),
        changed: tally(),
        failed: tally(),
        cloud_only: tally(),
        missing: tally(),
        outside: tally(),
        kept_for_picture: tally(),
        freeable_bytes: 2 * GB,
        last_checked_at: null,
        ...files,
      },
    },
    problems: [],
    free_bytes: 40 * GB,
    freeable_count: 4,
    buckets: [STUDIO_BUCKET],
    secrets_file: null,
    can_manage_keys: true,
    recording_open: false,
    job: null,
    other_copy: null,
    ...rest,
  };
}

/** A project that was never connected: Local, no buckets. */
export function localPanel(overrides: Overrides = {}): StoragePanelResponse {
  return storagePanel({
    buckets: [],
    ...overrides,
    status: {
      stored_mode: "local",
      effective_mode: "local",
      target: null,
      byo_profile: null,
      ...overrides.status,
    },
    files: { here: tally(6, 3.2 * GB), copied: tally(), ...overrides.files },
  });
}
