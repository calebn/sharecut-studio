import type {
  BucketLifecycleRuleSummaryResponse,
  CompleteMultipartPartResponse,
  MultipartPartPlanResponse,
  MultipartSessionQuotaResponse,
  RecordingBucketEvaluationResponse,
  RecordingMultipartPlanResponse,
} from "../types/api.generated";
import { apiFetch } from "./http";

export type {
  BucketLifecycleRuleSummaryResponse,
  CompleteMultipartPartResponse,
  MultipartPartPlanResponse,
  MultipartSessionQuotaResponse,
  RecordingBucketEvaluationResponse,
  RecordingMultipartPlanResponse,
} from "../types/api.generated";

export type MultipartMediaKind = RecordingMultipartPlanResponse["media_kind"];
export type MultipartChecksumMode =
  RecordingMultipartPlanResponse["checksum_mode"];
export type ObjectStoreProviderKind =
  RecordingBucketEvaluationResponse["provider"];
export type BucketLifecycleStatusKind =
  RecordingBucketEvaluationResponse["lifecycle_status"];

export type UploadedPartInput = {
  readonly part_number: number;
  readonly size_bytes: number;
  readonly etag: string;
  readonly checksum?: string | null;
  readonly checksum_mode?: MultipartChecksumMode | null;
};

export type PlanVideoMultipartUploadOptions = {
  readonly projectPath: string;
  readonly sessionId: string;
  readonly participantId: string;
  readonly takeId: string;
  readonly segmentIndex: number;
  readonly ext?: string;
  readonly prefix?: string;
  readonly totalBytes: number;
  readonly projectedSessionBytes: number;
  readonly committedBytes?: number;
  readonly inFlightBytes?: number;
  readonly mediaKind?: MultipartMediaKind;
  readonly bucketSupportsSha256?: boolean;
  readonly partSizeBytes?: number;
  readonly maxSegmentBytes?: number | null;
  readonly uploadedParts?: readonly UploadedPartInput[];
  readonly expectedChecksums?: Readonly<Record<string, string>> | null;
  readonly enforceQuota?: boolean;
  readonly signal?: AbortSignal;
};

export type BucketPartLimitsInput = {
  readonly maxPartCount: number;
  readonly minPartSizeBytes: number;
  readonly maxPartSizeBytes: number;
};

export type EvaluateVideoRecordingBucketOptions = {
  readonly projectPath: string;
  readonly provider: ObjectStoreProviderKind;
  readonly supportsMultipart: boolean;
  readonly supportsSha256Checksum: boolean;
  readonly supportsContentMd5: boolean;
  readonly corsAllowedMethods: readonly string[];
  readonly corsExposeHeaders: readonly string[];
  readonly corsAllowedOrigins: readonly string[];
  readonly existingLifecycleRules?:
    | readonly Readonly<Record<string, unknown>>[]
    | Readonly<Record<string, unknown>>
    | null;
  readonly partLimits?: BucketPartLimitsInput | null;
  readonly prefix?: string;
  readonly abortIncompleteDays?: number;
  readonly expireDays?: number;
  readonly signal?: AbortSignal;
};

const PLAN_PATH = "/api/video/multipart/plan";
const BUCKET_EVALUATE_PATH = "/api/video/multipart/bucket/evaluate";
const DEFAULT_PART_SIZE_BYTES = 16 * 1024 * 1024;
const PART_KEY_RE = /^[1-9][0-9]{0,5}$/;
const MEDIA_KINDS = new Set<string>(["video", "audio"]);
const CHECKSUM_MODES = new Set<string>(["sha256", "content_md5"]);
const PROVIDERS = new Set<string>(["s3", "r2", "minio", "custom"]);
const LIFECYCLE_STATUSES = new Set<string>(["up_to_date", "needs_update"]);

function requireProjectPath(projectPath: string): string {
  const clean = projectPath.trim();
  if (!clean) {
    throw new Error("An open episode path is required.");
  }
  return clean;
}

function requireNonEmpty(value: string, label: string): string {
  const clean = value.trim();
  if (!clean) {
    throw new Error(`A ${label} is required.`);
  }
  return clean;
}

function requireNonNegInt(value: number, label: string): number {
  if (!Number.isSafeInteger(value) || value < 0) {
    throw new Error(`${label} must be zero or a positive whole number.`);
  }
  return value;
}

function requirePositiveInt(value: number, label: string): number {
  if (!Number.isSafeInteger(value) || value < 1) {
    throw new Error(`${label} must be a positive whole number.`);
  }
  return value;
}

function withProjectPath(base: string, cleanPath: string): string {
  return `${base}?path=${encodeURIComponent(cleanPath)}`;
}

function isRecord(body: unknown): body is Record<string, unknown> {
  return typeof body === "object" && body !== null && !Array.isArray(body);
}

function isNonNegInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value);
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((v) => typeof v === "string");
}

function isValidPartPlan(value: unknown): value is MultipartPartPlanResponse {
  return (
    isRecord(value) &&
    isNonNegInt(value.part_number) &&
    value.part_number >= 1 &&
    isNonNegInt(value.start_byte) &&
    isNonNegInt(value.end_byte_inclusive) &&
    isNonNegInt(value.size_bytes)
  );
}

function isValidCompletePart(
  value: unknown,
): value is CompleteMultipartPartResponse {
  return (
    isRecord(value) &&
    isNonNegInt(value.part_number) &&
    value.part_number >= 1 &&
    typeof value.etag === "string" &&
    (value.checksum_sha256 === undefined ||
      value.checksum_sha256 === null ||
      typeof value.checksum_sha256 === "string")
  );
}

function isValidQuota(value: unknown): value is MultipartSessionQuotaResponse {
  return (
    isRecord(value) &&
    typeof value.allowed === "boolean" &&
    typeof value.reason === "string" &&
    typeof value.media_kind === "string" &&
    MEDIA_KINDS.has(value.media_kind) &&
    (value.quota_bytes === undefined ||
      value.quota_bytes === null ||
      isNonNegInt(value.quota_bytes)) &&
    isNonNegInt(value.used_bytes) &&
    isNonNegInt(value.candidate_bytes) &&
    (value.remaining_bytes === undefined ||
      value.remaining_bytes === null ||
      isInt(value.remaining_bytes))
  );
}

function isValidLifecycleRuleSummary(
  value: unknown,
): value is BucketLifecycleRuleSummaryResponse {
  return (
    isRecord(value) &&
    typeof value.rule_id === "string" &&
    typeof value.status === "string" &&
    typeof value.prefix === "string" &&
    (value.days_after_initiation === undefined ||
      value.days_after_initiation === null ||
      isNonNegInt(value.days_after_initiation)) &&
    (value.expiration_days === undefined ||
      value.expiration_days === null ||
      isNonNegInt(value.expiration_days))
  );
}

function parseMultipartPlanResponse(
  body: unknown,
): RecordingMultipartPlanResponse {
  if (
    !isRecord(body) ||
    typeof body.object_key !== "string" ||
    typeof body.media_kind !== "string" ||
    !MEDIA_KINDS.has(body.media_kind) ||
    typeof body.checksum_mode !== "string" ||
    !CHECKSUM_MODES.has(body.checksum_mode) ||
    !isNonNegInt(body.total_bytes) ||
    !isNonNegInt(body.part_size_bytes) ||
    !isNonNegInt(body.part_count) ||
    !isValidQuota(body.quota) ||
    !Array.isArray(body.parts) ||
    !body.parts.every(isValidPartPlan) ||
    !Array.isArray(body.missing_parts) ||
    !body.missing_parts.every(isValidPartPlan) ||
    typeof body.ready_to_complete !== "boolean" ||
    !Array.isArray(body.complete_manifest) ||
    !body.complete_manifest.every(isValidCompletePart)
  ) {
    throw new Error("The multipart upload plan response was unreadable.");
  }
  return body as unknown as RecordingMultipartPlanResponse;
}

function parseBucketEvaluationResponse(
  body: unknown,
): RecordingBucketEvaluationResponse {
  if (
    !isRecord(body) ||
    typeof body.provider !== "string" ||
    !PROVIDERS.has(body.provider) ||
    typeof body.ready !== "boolean" ||
    (body.checksum_mode !== undefined &&
      body.checksum_mode !== null &&
      (typeof body.checksum_mode !== "string" ||
        !CHECKSUM_MODES.has(body.checksum_mode))) ||
    typeof body.cors_ok !== "boolean" ||
    typeof body.lifecycle_ok !== "boolean" ||
    typeof body.part_size_ok !== "boolean" ||
    !isStringArray(body.blockers) ||
    !isStringArray(body.warnings) ||
    typeof body.lifecycle_status !== "string" ||
    !LIFECYCLE_STATUSES.has(body.lifecycle_status) ||
    typeof body.lifecycle_prefix !== "string" ||
    !isStringArray(body.missing_rule_ids) ||
    !isStringArray(body.drifted_rule_ids) ||
    !isNonNegInt(body.preserved_rule_count) ||
    !Array.isArray(body.expected_rules) ||
    !body.expected_rules.every(isValidLifecycleRuleSummary) ||
    !isStringArray(body.merged_rule_ids) ||
    !isNonNegInt(body.merged_rules_count)
  ) {
    throw new Error("The bucket evaluation response was unreadable.");
  }
  return body as unknown as RecordingBucketEvaluationResponse;
}

function validateExpectedChecksums(
  raw: Readonly<Record<string, string>> | null | undefined,
): Record<string, string> | null {
  if (raw == null) return null;
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(raw)) {
    if (!PART_KEY_RE.test(key)) {
      throw new Error(
        "Expected checksum part numbers must be canonical positive ASCII integers.",
      );
    }
    if (typeof value !== "string" || !value.trim()) {
      throw new Error(
        `Checksum digest for part ${key} must be a non-empty string.`,
      );
    }
    out[key] = value.trim();
  }
  return out;
}

/**
 * Computes a resumable multipart upload plan, object key, quota check, and
 * checksum mode for one recording segment via `POST /api/video/multipart/plan`.
 */
export async function planVideoMultipartUpload(
  options: PlanVideoMultipartUploadOptions,
): Promise<RecordingMultipartPlanResponse> {
  const cleanPath = requireProjectPath(options.projectPath);
  const sessionId = requireNonEmpty(options.sessionId, "session ID");
  const participantId = requireNonEmpty(
    options.participantId,
    "participant ID",
  );
  const takeId = requireNonEmpty(options.takeId, "take ID");
  const segmentIndex = requireNonNegInt(options.segmentIndex, "Segment index");
  const totalBytes = requirePositiveInt(options.totalBytes, "Segment bytes");
  const projectedSessionBytes = requireNonNegInt(
    options.projectedSessionBytes,
    "Projected session bytes",
  );
  const committedBytes = requireNonNegInt(
    options.committedBytes ?? 0,
    "Committed bytes",
  );
  const inFlightBytes = requireNonNegInt(
    options.inFlightBytes ?? 0,
    "In-flight bytes",
  );
  const mediaKind = options.mediaKind ?? "video";
  if (!MEDIA_KINDS.has(mediaKind)) {
    throw new Error("Media kind must be video or audio.");
  }
  const partSizeBytes = requirePositiveInt(
    options.partSizeBytes ?? DEFAULT_PART_SIZE_BYTES,
    "Part size bytes",
  );
  const maxSegmentBytes =
    options.maxSegmentBytes != null
      ? requirePositiveInt(options.maxSegmentBytes, "Max segment bytes")
      : null;
  const expectedChecksums = validateExpectedChecksums(
    options.expectedChecksums,
  );
  const uploadedParts = (options.uploadedParts ?? []).map((part) => {
    const partNumber = requirePositiveInt(part.part_number, "Part number");
    const sizeBytes = requireNonNegInt(part.size_bytes, "Part size bytes");
    const etag = requireNonEmpty(part.etag, "part ETag");
    if (part.checksum_mode != null && !CHECKSUM_MODES.has(part.checksum_mode)) {
      throw new Error("Uploaded part checksum mode is invalid.");
    }
    return {
      part_number: partNumber,
      size_bytes: sizeBytes,
      etag,
      checksum: part.checksum ?? null,
      checksum_mode: part.checksum_mode ?? null,
    };
  });

  const payload = {
    session_id: sessionId,
    participant_id: participantId,
    take_id: takeId,
    segment_index: segmentIndex,
    ext: options.ext ?? "mp4",
    prefix: options.prefix ?? "rec-uploads/",
    total_bytes: totalBytes,
    projected_session_bytes: projectedSessionBytes,
    committed_bytes: committedBytes,
    in_flight_bytes: inFlightBytes,
    media_kind: mediaKind,
    bucket_supports_sha256: options.bucketSupportsSha256 ?? true,
    part_size_bytes: partSizeBytes,
    max_segment_bytes: maxSegmentBytes,
    uploaded_parts: uploadedParts,
    expected_checksums: expectedChecksums,
    enforce_quota: options.enforceQuota ?? true,
  };

  const res = await apiFetch(
    cleanPath,
    { host: withProjectPath(PLAN_PATH, cleanPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  return parseMultipartPlanResponse(body);
}

/**
 * Evaluates bucket capabilities, CORS ETag headers, and lifecycle rule diff
 * (`abortIncompleteDays`, `expireDays`) without any credentials via
 * `POST /api/video/multipart/bucket/evaluate`.
 */
export async function evaluateVideoRecordingBucket(
  options: EvaluateVideoRecordingBucketOptions,
): Promise<RecordingBucketEvaluationResponse> {
  const cleanPath = requireProjectPath(options.projectPath);
  if (!PROVIDERS.has(options.provider)) {
    throw new Error("Provider must be s3, r2, minio, or custom.");
  }
  const abortIncompleteDays = requirePositiveInt(
    options.abortIncompleteDays ?? 3,
    "Abort incomplete days",
  );
  const expireDays = requirePositiveInt(
    options.expireDays ?? 14,
    "Expire days",
  );
  const partLimits = options.partLimits
    ? {
        max_part_count: requirePositiveInt(
          options.partLimits.maxPartCount,
          "Max part count",
        ),
        min_part_size_bytes: requirePositiveInt(
          options.partLimits.minPartSizeBytes,
          "Min part size bytes",
        ),
        max_part_size_bytes: requirePositiveInt(
          options.partLimits.maxPartSizeBytes,
          "Max part size bytes",
        ),
      }
    : null;

  const payload = {
    provider: options.provider,
    supports_multipart: Boolean(options.supportsMultipart),
    supports_sha256_checksum: Boolean(options.supportsSha256Checksum),
    supports_content_md5: Boolean(options.supportsContentMd5),
    cors_allowed_methods: [...options.corsAllowedMethods],
    cors_expose_headers: [...options.corsExposeHeaders],
    cors_allowed_origins: [...options.corsAllowedOrigins],
    existing_lifecycle_rules: options.existingLifecycleRules ?? null,
    part_limits: partLimits,
    prefix: options.prefix ?? "rec-uploads/",
    abort_incomplete_days: abortIncompleteDays,
    expire_days: expireDays,
  };

  const res = await apiFetch(
    cleanPath,
    { host: withProjectPath(BUCKET_EVALUATE_PATH, cleanPath) },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: options.signal,
    },
  );
  const body: unknown = await res.json();
  return parseBucketEvaluationResponse(body);
}
