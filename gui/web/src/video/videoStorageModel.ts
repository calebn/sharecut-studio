/**
 * Pure video cache budget health and cloud-sync cache redirect explainer (`#6034` VID-07, `#6121`).
 * Zero DOM/window/storage dependencies.
 */

export const VIDEO_CACHE_HARD_CAP_BYTES = 20 * 1024 * 1024 * 1024;
export const VIDEO_CACHE_DISK_FRACTION = 0.1;
export const APPROACHING_CAP_RATIO = 0.85;
export const DEFAULT_DISK_CRITICAL_BYTES = 2 * 1024 * 1024 * 1024;
const CRITICAL_DISK_FRACTION = 0.05;

export const CLOUD_SYNC_PROVIDERS = [
  "dropbox",
  "icloud",
  "onedrive",
  "google_drive",
  "box",
  "other",
] as const;
export type VideoStorageStatus =
  "ok" | "approaching_cap" | "over_cap" | "disk_critical";
export type CloudSyncProvider = (typeof CLOUD_SYNC_PROVIDERS)[number];
type VolumeSpec = Readonly<{
  volumeTotalBytes: number;
  volumeFreeBytes: number;
  diskCriticalFreeBytes?: number;
}>;
export type VideoCacheBudgetInput = VolumeSpec &
  Readonly<{ cacheUsedBytes: number; protectedBytes?: number }>;
export type VideoCacheBudget = Readonly<{
  volumeTotalBytes: number;
  volumeFreeBytes: number;
  effectiveBudgetBytes: number;
  formattedEffectiveBudgetBytes: string;
  cacheUsedBytes: number;
  formattedCacheUsedBytes: string;
  protectedBytes: number;
  formattedProtectedBytes: string;
  headroomBytes: number;
  formattedHeadroomBytes: string;
  usageRatio: number;
  diskCriticalFreeBytes: number;
  status: VideoStorageStatus;
}>;
export type VideoCacheLocationInput = Readonly<{
  redirected: boolean;
  projectInCloudSync: boolean;
  cloudProvider: CloudSyncProvider | null;
  cacheDisplayPath: string;
}>;
export type VideoCacheLocationDescription = Readonly<{
  redirected: boolean;
  badge: "Local cache" | "Project folder";
  title: string;
  explanation: string;
  cacheDisplayPath: string;
  providerDisplayName: string | null;
}>;
const PROVIDERS: Record<CloudSyncProvider, string> = {
  dropbox: "Dropbox",
  icloud: "iCloud Drive",
  onedrive: "OneDrive",
  google_drive: "Google Drive",
  box: "Box",
  other: "Cloud-synced folder",
};

function fail(msg: string): never {
  throw new RangeError(msg);
}
function reqObj<T extends Record<string, unknown>>(v: unknown, n: string): T {
  return v !== null && typeof v === "object" && !Array.isArray(v)
    ? (v as T)
    : fail(`${n} must be an object`);
}
function reqBool(v: unknown, n: string): boolean {
  return typeof v === "boolean" ? v : fail(`${n} must be a boolean`);
}
function reqNonNeg(v: unknown, n: string): number {
  if (typeof v !== "number" || !Number.isFinite(v) || v < 0)
    return fail(`${n} must be a finite non-negative number`);
  return v === 0 ? 0 : v;
}
function optNonNeg(v: unknown, n: string, fallback: number): number {
  return v === undefined ? fallback : reqNonNeg(v, n);
}
function reqStr(v: unknown, n: string): string {
  return typeof v === "string" && v.trim().length > 0
    ? v
    : fail(`${n} must be non-empty`);
}
function oneOf<T extends string>(v: unknown, list: readonly T[], n: string): T {
  for (const item of list) if (v === item) return item;
  return fail(`${n} is invalid (${String(v)})`);
}
function safePath(v: unknown, n: string): string {
  const s = reqStr(v, n);
  for (let i = 0; i < s.length; i += 1) {
    const c = s.charCodeAt(i);
    if (c <= 0x1f || (c >= 0x7f && c <= 0x9f))
      return fail(`${n} has control chars`);
  }
  return s;
}
function readVol(raw: Record<string, unknown>) {
  const total = reqNonNeg(raw.volumeTotalBytes, "volumeTotalBytes");
  const free = reqNonNeg(raw.volumeFreeBytes, "volumeFreeBytes");
  if (free > total) fail("volumeFreeBytes must be <= volumeTotalBytes");
  return { total, free };
}

export function formatStorageBytes(bytes: number): string {
  const safe = reqNonNeg(bytes, "bytes");
  if (safe < 1024) return `${Math.floor(safe)} B`;
  const units = ["KB", "MB", "GB"] as const;
  let value = safe / 1024;
  let idx = 0;
  while (
    (value >= 1024 || Math.round(value * 10) >= 10240) &&
    idx < units.length - 1
  ) {
    value /= 1024;
    idx += 1;
  }
  return `${value.toFixed(1)} ${units[idx]}`;
}

function buildBudget(
  total: number,
  free: number,
  used: number,
  prot: number,
  rawCrit: unknown,
): VideoCacheBudget {
  const critCap = Math.floor(total * CRITICAL_DISK_FRACTION);
  const critDefault = Math.min(DEFAULT_DISK_CRITICAL_BYTES, critCap);
  const crit = optNonNeg(rawCrit, "diskCriticalFreeBytes", critDefault);
  const tenPct = Math.floor(total * VIDEO_CACHE_DISK_FRACTION);
  const cap = Math.min(VIDEO_CACHE_HARD_CAP_BYTES, tenPct);
  const headroom = Math.max(0, cap - used);
  const ratio = cap === 0 ? (used === 0 ? 0 : 1) : used / cap;
  let status: VideoStorageStatus = "ok";
  if (crit > 0 && free <= crit) status = "disk_critical";
  else if (used > cap) status = "over_cap";
  else if (cap > 0 && ratio >= APPROACHING_CAP_RATIO)
    status = "approaching_cap";
  return {
    volumeTotalBytes: total,
    volumeFreeBytes: free,
    effectiveBudgetBytes: cap,
    formattedEffectiveBudgetBytes: formatStorageBytes(cap),
    cacheUsedBytes: used,
    formattedCacheUsedBytes: formatStorageBytes(used),
    protectedBytes: prot,
    formattedProtectedBytes: formatStorageBytes(prot),
    headroomBytes: headroom,
    formattedHeadroomBytes: formatStorageBytes(headroom),
    usageRatio: ratio,
    diskCriticalFreeBytes: crit,
    status,
  };
}

export function computeVideoCacheBudget(
  input: VideoCacheBudgetInput,
): VideoCacheBudget {
  const raw = reqObj<Record<string, unknown>>(input, "input");
  const { total, free } = readVol(raw);
  const used = reqNonNeg(raw.cacheUsedBytes, "cacheUsedBytes");
  const prot = optNonNeg(raw.protectedBytes, "protectedBytes", 0);
  return buildBudget(total, free, used, prot, raw.diskCriticalFreeBytes);
}

export function describeVideoCacheLocation(
  input: VideoCacheLocationInput,
): VideoCacheLocationDescription {
  const raw = reqObj<Record<string, unknown>>(input, "location");
  const redirected = reqBool(raw.redirected, "redirected");
  const inCloud = reqBool(raw.projectInCloudSync, "projectInCloudSync");
  const provider =
    raw.cloudProvider === null
      ? null
      : oneOf(raw.cloudProvider, CLOUD_SYNC_PROVIDERS, "cloudProvider");
  const cacheDisplayPath = safePath(raw.cacheDisplayPath, "cacheDisplayPath");
  const providerDisplayName = provider === null ? null : PROVIDERS[provider];
  const place =
    provider !== null && provider !== "other"
      ? PROVIDERS[provider]
      : "a cloud-synced folder";
  const explanation = redirected
    ? inCloud
      ? `Your project is in ${place}, so video caches stay on this computer to avoid syncing gigabytes of temporary files.`
      : "Video caches stay on this computer outside the project folder so temporary files stay local."
    : inCloud
      ? `Your project is in ${place} and video caches stay inside your project folder.`
      : "Video caches stay inside your project folder and can be cleared anytime without touching camera media or exports.";
  return {
    redirected,
    badge: redirected ? "Local cache" : "Project folder",
    title: redirected ? "Kept on this computer" : "Stored with your project",
    explanation,
    cacheDisplayPath,
    providerDisplayName,
  };
}
