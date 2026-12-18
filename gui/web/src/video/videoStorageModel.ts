/**
 * Pure video storage breakdown, budget health, free-space reclaim planner,
 * and cloud-sync cache redirect explainer (`#6034` VID-07, `#6121`).
 * Zero DOM/window/storage dependencies.
 */

export const VIDEO_CACHE_HARD_CAP_BYTES = 20 * 1024 * 1024 * 1024;
export const VIDEO_CACHE_DISK_FRACTION = 0.1;
export const APPROACHING_CAP_RATIO = 0.85;
export const DEFAULT_DISK_CRITICAL_BYTES = 2 * 1024 * 1024 * 1024;
const CRITICAL_DISK_FRACTION = 0.05;

export const PROTECTED_STORAGE_KINDS = [
  "raw_camera_media",
  "exports",
  "recording_staging",
] as const;

export const EVICTABLE_CACHE_KINDS = [
  "proxy_1080p_local",
  "export_chunk_cache",
  "proxy_540p",
  "proxy_360p",
  "stills",
  "sprites",
] as const;

const ALL_KINDS: readonly VideoStorageKind[] = (
  EVICTABLE_CACHE_KINDS as readonly VideoStorageKind[]
).concat(PROTECTED_STORAGE_KINDS);

export const FREE_SPACE_PRESETS = [
  "local_1080p_only",
  "export_chunk_cache_only",
  "over_budget_lru",
  "all_rebuildable_cache",
] as const;

export const CLOUD_SYNC_PROVIDERS = [
  "dropbox",
  "icloud",
  "onedrive",
  "google_drive",
  "box",
  "other",
] as const;

export type ProtectedStorageKind = (typeof PROTECTED_STORAGE_KINDS)[number];
export type EvictableCacheKind = (typeof EVICTABLE_CACHE_KINDS)[number];
export type VideoStorageKind = ProtectedStorageKind | EvictableCacheKind;
export type VideoStorageStatus =
  | "ok"
  | "approaching_cap"
  | "over_cap"
  | "disk_critical";
export type FreeSpacePreset = (typeof FREE_SPACE_PRESETS)[number];
export type CloudSyncProvider = (typeof CLOUD_SYNC_PROVIDERS)[number];

export type VideoStorageEntry = Readonly<{
  id: string;
  kind: VideoStorageKind;
  byteSize: number;
  lastAccessedAtMs?: number;
  pinned?: boolean;
  activeInPlayback?: boolean;
}>;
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
export type VideoStorageBreakdownRow = Readonly<{
  kind: VideoStorageKind;
  label: string;
  description: string;
  protected: boolean;
  bytes: number;
  formattedBytes: string;
  reclaimableBytes: number;
  formattedReclaimableBytes: string;
  entryCount: number;
  pinnedOrActiveBytes: number;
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
export type VideoStoragePanelInput = VolumeSpec &
  Readonly<{
    hasVideo: boolean;
    entries?: readonly VideoStorageEntry[];
    location?: VideoCacheLocationInput | null;
  }>;
export type VideoStoragePanelState = Readonly<{
  visible: boolean;
  hasVideo: boolean;
  budget: VideoCacheBudget;
  rows: readonly VideoStorageBreakdownRow[];
  evictableRows: readonly VideoStorageBreakdownRow[];
  protectedRows: readonly VideoStorageBreakdownRow[];
  cacheUsedBytes: number;
  formattedCacheUsedBytes: string;
  protectedBytes: number;
  formattedProtectedBytes: string;
  totalTrackedBytes: number;
  formattedTotalTrackedBytes: string;
  reclaimableTotalBytes: number;
  formattedReclaimableTotalBytes: string;
  location: VideoCacheLocationDescription | null;
}>;
export type FreeSpaceReclaimInput = VolumeSpec &
  Readonly<{
    entries: readonly VideoStorageEntry[];
    preset?: FreeSpacePreset;
    targetKinds?: readonly EvictableCacheKind[];
    keepBudgetBytes?: number;
  }>;
export type FreeSpaceReclaimPlan = Readonly<{
  preset: FreeSpacePreset | null;
  targetKinds: readonly EvictableCacheKind[];
  targetBudgetBytes: number;
  selectedEntryIds: readonly string[];
  reclaimableBytes: number;
  formattedReclaimableBytes: string;
  cacheUsedBeforeBytes: number;
  projectedCacheUsedBytes: number;
  formattedProjectedCacheUsedBytes: string;
  projectedFreeDiskBytes: number;
  formattedProjectedFreeDiskBytes: string;
  protectedBytesTouched: 0;
  skippedProtectedCount: number;
  skippedPinnedOrActiveCount: number;
  rebuildNote: string;
}>;
type ParsedEntry = Required<VideoStorageEntry>;

const KIND_COPY: Record<VideoStorageKind, readonly [string, string]> = {
  proxy_1080p_local: ["1080p local proxies", "On-device copies; rebuildable."],
  export_chunk_cache: ["Export chunk cache", "Temporary export renders."],
  proxy_540p: ["540p edit proxies", "Desktop proxies; rebuildable."],
  proxy_360p: ["360p lightweight proxies", "Mobile and review proxies."],
  stills: ["Paused frame stills", "Paused and reframing frames."],
  sprites: ["Scrubbing sprites", "Timeline scrubbing strips."],
  raw_camera_media: ["Original camera media", "Protected; never cleared."],
  exports: ["Video exports", "Protected; never cleared."],
  recording_staging: ["Recording staging", "Protected; never cleared."],
};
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
function reqArr<T>(v: unknown, n: string): readonly T[] {
  return Array.isArray(v) ? (v as readonly T[]) : fail(`${n} must be an array`);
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
function isProtected(kind: VideoStorageKind): kind is ProtectedStorageKind {
  return PROTECTED_STORAGE_KINDS.includes(kind as ProtectedStorageKind);
}
function readVol(raw: Record<string, unknown>) {
  const total = reqNonNeg(raw.volumeTotalBytes, "volumeTotalBytes");
  const free = reqNonNeg(raw.volumeFreeBytes, "volumeFreeBytes");
  if (free > total) fail("volumeFreeBytes must be <= volumeTotalBytes");
  return { total, free };
}
function parseEntries(raw: unknown): readonly ParsedEntry[] {
  const seen = new Set<string>();
  return reqArr<unknown>(raw, "entries").map((item, i) => {
    const o = reqObj<Record<string, unknown>>(item, `entries[${i}]`);
    const id = reqStr(o.id, `entries[${i}].id`);
    if (seen.has(id)) fail(`duplicate storage entry id: ${id}`);
    seen.add(id);
    return {
      id,
      kind: oneOf(o.kind, ALL_KINDS, `entries[${i}].kind`),
      byteSize: reqNonNeg(o.byteSize, `entries[${i}].byteSize`),
      lastAccessedAtMs: optNonNeg(o.lastAccessedAtMs, "lastAccessedAtMs", 0),
      pinned: o.pinned === undefined ? false : reqBool(o.pinned, "pinned"),
      activeInPlayback:
        o.activeInPlayback === undefined
          ? false
          : reqBool(o.activeInPlayback, "activeInPlayback"),
    };
  });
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

function buildRow(
  kind: VideoStorageKind,
  entries: readonly ParsedEntry[],
): VideoStorageBreakdownRow {
  const prot = isProtected(kind);
  let bytes = 0;
  let reclaimable = 0;
  let pinnedOrActiveBytes = 0;
  let entryCount = 0;
  for (const e of entries) {
    if (e.kind !== kind) continue;
    entryCount += 1;
    bytes += e.byteSize;
    if (!prot) {
      if (e.pinned || e.activeInPlayback) pinnedOrActiveBytes += e.byteSize;
      else reclaimable += e.byteSize;
    }
  }
  const [label, description] = KIND_COPY[kind];
  const reclaim = prot ? 0 : reclaimable;
  return {
    kind,
    label,
    description,
    protected: prot,
    bytes,
    formattedBytes: formatStorageBytes(bytes),
    reclaimableBytes: reclaim,
    formattedReclaimableBytes: formatStorageBytes(reclaim),
    entryCount,
    pinnedOrActiveBytes: prot ? 0 : pinnedOrActiveBytes,
  };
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

export function buildVideoStoragePanelState(
  input: VideoStoragePanelInput,
): VideoStoragePanelState {
  const raw = reqObj<Record<string, unknown>>(input, "input");
  const hasVideo = reqBool(raw.hasVideo, "hasVideo");
  const { total, free } = readVol(raw);
  const entries = raw.entries === undefined ? [] : parseEntries(raw.entries);
  const location =
    raw.location === undefined || raw.location === null
      ? null
      : describeVideoCacheLocation(raw.location as VideoCacheLocationInput);
  let used = 0;
  let prot = 0;
  for (const e of entries) {
    if (isProtected(e.kind)) prot += e.byteSize;
    else used += e.byteSize;
  }
  const budget = buildBudget(
    total,
    free,
    used,
    prot,
    raw.diskCriticalFreeBytes,
  );
  const visible = hasVideo || used > 0 || prot > 0;
  const evictableRows = visible
    ? EVICTABLE_CACHE_KINDS.map((k) => buildRow(k, entries))
    : [];
  const protectedRows = visible
    ? PROTECTED_STORAGE_KINDS.map((k) => buildRow(k, entries))
    : [];
  const reclaim = evictableRows.reduce((s, r) => s + r.reclaimableBytes, 0);
  return {
    visible,
    hasVideo,
    budget,
    rows: visible ? [...evictableRows, ...protectedRows] : [],
    evictableRows,
    protectedRows,
    cacheUsedBytes: used,
    formattedCacheUsedBytes: formatStorageBytes(used),
    protectedBytes: prot,
    formattedProtectedBytes: formatStorageBytes(prot),
    totalTrackedBytes: used + prot,
    formattedTotalTrackedBytes: formatStorageBytes(used + prot),
    reclaimableTotalBytes: reclaim,
    formattedReclaimableTotalBytes: formatStorageBytes(reclaim),
    location,
  };
}

function resolveTargets(
  preset: FreeSpacePreset | null,
  rawTargets: unknown,
): readonly EvictableCacheKind[] {
  if (rawTargets !== undefined) {
    const arr = reqArr<unknown>(rawTargets, "targetKinds");
    if (arr.length === 0) fail("targetKinds must be a non-empty array");
    const unique: EvictableCacheKind[] = [];
    for (let i = 0; i < arr.length; i += 1) {
      const k = oneOf(arr[i], ALL_KINDS, `targetKinds[${i}]`);
      if (isProtected(k)) fail(`cannot reclaim protected storage kind: ${k}`);
      if (!unique.includes(k)) unique.push(k);
    }
    return unique;
  }
  if (preset === "local_1080p_only") return ["proxy_1080p_local"];
  if (preset === "export_chunk_cache_only") return ["export_chunk_cache"];
  return [...EVICTABLE_CACHE_KINDS];
}

function rebuildNoteFor(
  preset: FreeSpacePreset | null,
  explicit: boolean,
): string {
  if (!explicit && preset === "local_1080p_only")
    return "Clears local 1080p proxies only. Playback continues using 540p or 360p proxies, and original camera media and exports stay untouched.";
  if (!explicit && preset === "export_chunk_cache_only")
    return "Clears temporary export chunk cache files only. Completed exports and original camera media stay untouched, and future exports rebuild chunks as needed.";
  if (!explicit && preset === "over_budget_lru")
    return "Clears the oldest unused cache files until video cache fits within budget. Original camera media, exports, and recording staging stay untouched.";
  return "Clears selected rebuildable video cache files only. Original camera media, exports, and recording staging stay untouched, and caches rebuild automatically if needed.";
}

export function planFreeSpaceReclaim(
  input: FreeSpaceReclaimInput,
): FreeSpaceReclaimPlan {
  const raw = reqObj<Record<string, unknown>>(input, "input");
  const entries = parseEntries(raw.entries);
  const { total, free } = readVol(raw);
  const explicit = raw.targetKinds !== undefined;
  const vp =
    raw.preset === undefined
      ? undefined
      : oneOf(raw.preset, FREE_SPACE_PRESETS, "preset");
  if (explicit && vp !== undefined && vp !== "over_budget_lru") {
    fail(`preset ${vp} cannot be combined with targetKinds`);
  }
  const preset: FreeSpacePreset | null = explicit
    ? vp === "over_budget_lru"
      ? "over_budget_lru"
      : null
    : (vp ?? "over_budget_lru");
  const targetKinds = resolveTargets(preset, raw.targetKinds);
  let before = 0;
  let skippedProt = 0;
  let skippedLock = 0;
  const eligible: ParsedEntry[] = [];
  for (const e of entries) {
    if (isProtected(e.kind)) {
      skippedProt += 1;
      continue;
    }
    before += e.byteSize;
    if (!targetKinds.includes(e.kind)) continue;
    if (e.pinned || e.activeInPlayback) skippedLock += 1;
    else eligible.push(e);
  }
  eligible.sort(
    (a, b) =>
      a.lastAccessedAtMs - b.lastAccessedAtMs || a.id.localeCompare(b.id),
  );
  const budget = buildBudget(total, free, before, 0, raw.diskCriticalFreeBytes);
  const keepBudget = optNonNeg(
    raw.keepBudgetBytes,
    "keepBudgetBytes",
    budget.effectiveBudgetBytes,
  );
  const selectedEntryIds: string[] = [];
  let reclaim = 0;
  let after = before;
  for (const e of eligible) {
    if (preset === "over_budget_lru" && after <= keepBudget) break;
    selectedEntryIds.push(e.id);
    reclaim += e.byteSize;
    after = Math.max(0, after - e.byteSize);
  }
  const freeAfter = Math.min(total, free + reclaim);
  const f = formatStorageBytes;
  return {
    preset,
    targetKinds,
    targetBudgetBytes: keepBudget,
    selectedEntryIds,
    reclaimableBytes: reclaim,
    formattedReclaimableBytes: f(reclaim),
    cacheUsedBeforeBytes: before,
    projectedCacheUsedBytes: after,
    formattedProjectedCacheUsedBytes: f(after),
    projectedFreeDiskBytes: freeAfter,
    formattedProjectedFreeDiskBytes: f(freeAfter),
    protectedBytesTouched: 0,
    skippedProtectedCount: skippedProt,
    skippedPinnedOrActiveCount: skippedLock,
    rebuildNote: rebuildNoteFor(preset, explicit),
  };
}
