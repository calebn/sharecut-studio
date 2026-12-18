import { describe, expect, it } from "vitest";
import {
  APPROACHING_CAP_RATIO,
  buildVideoStoragePanelState,
  CLOUD_SYNC_PROVIDERS,
  computeVideoCacheBudget,
  DEFAULT_DISK_CRITICAL_BYTES,
  describeVideoCacheLocation,
  EVICTABLE_CACHE_KINDS,
  FREE_SPACE_PRESETS,
  formatStorageBytes,
  PROTECTED_STORAGE_KINDS,
  planFreeSpaceReclaim,
  VIDEO_CACHE_DISK_FRACTION,
  VIDEO_CACHE_HARD_CAP_BYTES,
  type VideoStorageEntry,
} from "./videoStorageModel";

const KB = 1024;
const MB = 1024 * KB;
const GB = 1024 * MB;

function makeSampleEntries(): readonly VideoStorageEntry[] {
  return [
    {
      id: "cam-a",
      kind: "raw_camera_media",
      byteSize: 12 * GB,
      lastAccessedAtMs: 100,
    },
    {
      id: "exp-1",
      kind: "exports",
      byteSize: 3 * GB,
      lastAccessedAtMs: 200,
    },
    {
      id: "stg-1",
      kind: "recording_staging",
      byteSize: 1 * GB,
      lastAccessedAtMs: 300,
    },
    {
      id: "1080-old",
      kind: "proxy_1080p_local",
      byteSize: 4 * GB,
      lastAccessedAtMs: 1000,
    },
    {
      id: "1080-pinned",
      kind: "proxy_1080p_local",
      byteSize: 2 * GB,
      lastAccessedAtMs: 500,
      pinned: true,
    },
    {
      id: "chunk-old",
      kind: "export_chunk_cache",
      byteSize: 1 * GB,
      lastAccessedAtMs: 1500,
    },
    {
      id: "540-active",
      kind: "proxy_540p",
      byteSize: 2 * GB,
      lastAccessedAtMs: 1200,
      activeInPlayback: true,
    },
    {
      id: "540-idle",
      kind: "proxy_540p",
      byteSize: 2 * GB,
      lastAccessedAtMs: 2000,
    },
    {
      id: "360-idle",
      kind: "proxy_360p",
      byteSize: 512 * MB,
      lastAccessedAtMs: 2500,
    },
    {
      id: "still-1",
      kind: "stills",
      byteSize: 256 * MB,
      lastAccessedAtMs: 3000,
    },
    {
      id: "sprite-1",
      kind: "sprites",
      byteSize: 256 * MB,
      lastAccessedAtMs: 3500,
    },
  ];
}

describe("videoStorageModel constants", () => {
  it("exports canonical #6034 constants and kind tuples", () => {
    expect(VIDEO_CACHE_HARD_CAP_BYTES).toBe(20 * GB);
    expect(VIDEO_CACHE_DISK_FRACTION).toBe(0.1);
    expect(APPROACHING_CAP_RATIO).toBe(0.85);
    expect(DEFAULT_DISK_CRITICAL_BYTES).toBe(2 * GB);
    expect(PROTECTED_STORAGE_KINDS).toEqual([
      "raw_camera_media",
      "exports",
      "recording_staging",
    ]);
    expect(EVICTABLE_CACHE_KINDS).toEqual([
      "proxy_1080p_local",
      "export_chunk_cache",
      "proxy_540p",
      "proxy_360p",
      "stills",
      "sprites",
    ]);
    expect(FREE_SPACE_PRESETS).toEqual([
      "local_1080p_only",
      "export_chunk_cache_only",
      "over_budget_lru",
      "all_rebuildable_cache",
    ]);
    expect(CLOUD_SYNC_PROVIDERS).toEqual([
      "dropbox",
      "icloud",
      "onedrive",
      "google_drive",
      "box",
      "other",
    ]);
  });
});

describe("formatStorageBytes", () => {
  it("formats 1024-based B, KB, MB, GB with consistent precision", () => {
    expect(formatStorageBytes(0)).toBe("0 B");
    expect(formatStorageBytes(-0)).toBe("0 B");
    expect(formatStorageBytes(512)).toBe("512 B");
    expect(formatStorageBytes(1023)).toBe("1023 B");
    expect(formatStorageBytes(1024)).toBe("1.0 KB");
    expect(formatStorageBytes(1536)).toBe("1.5 KB");
    expect(formatStorageBytes(1_048_535)).toBe("1.0 MB");
    expect(formatStorageBytes(MB)).toBe("1.0 MB");
    expect(formatStorageBytes(1_073_689_396)).toBe("1.0 GB");
    expect(formatStorageBytes(GB)).toBe("1.0 GB");
    expect(formatStorageBytes(20 * GB)).toBe("20.0 GB");
  });

  it("rejects negative, NaN, Infinity, and non-number inputs", () => {
    for (const bad of [-1, -0.001, Number.NaN, Infinity, -Infinity]) {
      expect(() => formatStorageBytes(bad)).toThrow(RangeError);
    }
    expect(() => formatStorageBytes("1024" as unknown as number)).toThrow(
      RangeError,
    );
  });
});

describe("computeVideoCacheBudget", () => {
  it("applies min(20 GiB, 10%) budget and reports all four statuses", () => {
    const largeOk = computeVideoCacheBudget({
      volumeTotalBytes: 500 * GB,
      volumeFreeBytes: 200 * GB,
      cacheUsedBytes: 5 * GB,
      protectedBytes: 12 * GB,
    });
    expect(largeOk.effectiveBudgetBytes).toBe(20 * GB);
    expect(largeOk.formattedEffectiveBudgetBytes).toBe("20.0 GB");
    expect(largeOk.headroomBytes).toBe(15 * GB);
    expect(largeOk.usageRatio).toBeCloseTo(0.25);
    expect(largeOk.status).toBe("ok");

    const smallApproaching = computeVideoCacheBudget({
      volumeTotalBytes: 100 * GB,
      volumeFreeBytes: 40 * GB,
      cacheUsedBytes: 8.5 * GB,
    });
    expect(smallApproaching.effectiveBudgetBytes).toBe(10 * GB);
    expect(smallApproaching.status).toBe("approaching_cap");

    const overCap = computeVideoCacheBudget({
      volumeTotalBytes: 100 * GB,
      volumeFreeBytes: 40 * GB,
      cacheUsedBytes: 11 * GB,
    });
    expect(overCap.headroomBytes).toBe(0);
    expect(overCap.status).toBe("over_cap");

    const critical = computeVideoCacheBudget({
      volumeTotalBytes: 100 * GB,
      volumeFreeBytes: 1.5 * GB,
      cacheUsedBytes: 11 * GB,
    });
    expect(critical.diskCriticalFreeBytes).toBe(2 * GB);
    expect(critical.status).toBe("disk_critical");
  });

  it("scales default critical threshold on small synthetic volumes while honoring explicit overrides", () => {
    const syntheticHealthy = computeVideoCacheBudget({
      volumeTotalBytes: 1 * GB,
      volumeFreeBytes: 200 * MB,
      cacheUsedBytes: 20 * MB,
    });
    expect(syntheticHealthy.diskCriticalFreeBytes).toBe(
      Math.floor(1 * GB * 0.05),
    );
    expect(syntheticHealthy.status).toBe("ok");

    const syntheticCritical = computeVideoCacheBudget({
      volumeTotalBytes: 1 * GB,
      volumeFreeBytes: 40 * MB,
      cacheUsedBytes: 20 * MB,
    });
    expect(syntheticCritical.status).toBe("disk_critical");

    const explicitCritical = computeVideoCacheBudget({
      volumeTotalBytes: 1 * GB,
      volumeFreeBytes: 300 * MB,
      cacheUsedBytes: 20 * MB,
      diskCriticalFreeBytes: 512 * MB,
    });
    expect(explicitCritical.diskCriticalFreeBytes).toBe(512 * MB);
    expect(explicitCritical.status).toBe("disk_critical");
  });

  it("guards usageRatio against NaN/Infinity when effectiveBudgetBytes is 0", () => {
    const zeroBoth = computeVideoCacheBudget({
      volumeTotalBytes: 0,
      volumeFreeBytes: 0,
      cacheUsedBytes: 0,
    });
    expect(zeroBoth.effectiveBudgetBytes).toBe(0);
    expect(zeroBoth.usageRatio).toBe(0);
    expect(zeroBoth.status).toBe("ok");

    const zeroBudgetNonZeroUsed = computeVideoCacheBudget({
      volumeTotalBytes: 5,
      volumeFreeBytes: 5,
      cacheUsedBytes: 4,
    });
    expect(zeroBudgetNonZeroUsed.effectiveBudgetBytes).toBe(0);
    expect(zeroBudgetNonZeroUsed.usageRatio).toBe(1);
    expect(Number.isFinite(zeroBudgetNonZeroUsed.usageRatio)).toBe(true);
    expect(zeroBudgetNonZeroUsed.status).toBe("over_cap");
  });
});

describe("buildVideoStoragePanelState", () => {
  it("enforces audio-only sovereignty when !hasVideo and zero bytes exist", () => {
    const panel = buildVideoStoragePanelState({
      hasVideo: false,
      volumeTotalBytes: 256 * GB,
      volumeFreeBytes: 120 * GB,
      entries: [],
    });
    expect(panel.visible).toBe(false);
    expect(panel.rows).toEqual([]);
    expect(panel.evictableRows).toEqual([]);
    expect(panel.protectedRows).toEqual([]);
    expect(panel.reclaimableTotalBytes).toBe(0);
    expect(panel.formattedReclaimableTotalBytes).toBe("0 B");
  });

  it("surfaces leftover video cache even when !hasVideo", () => {
    const panel = buildVideoStoragePanelState({
      hasVideo: false,
      volumeTotalBytes: 256 * GB,
      volumeFreeBytes: 120 * GB,
      entries: [{ id: "leftover", kind: "sprites", byteSize: 64 * MB }],
    });
    expect(panel.visible).toBe(true);
    expect(panel.reclaimableTotalBytes).toBe(64 * MB);
    expect(panel.formattedReclaimableTotalBytes).toBe("64.0 MB");
  });

  it("orders evictable rows before protected rows and keeps protected reclaimableBytes at 0", () => {
    const panel = buildVideoStoragePanelState({
      hasVideo: true,
      volumeTotalBytes: 200 * GB,
      volumeFreeBytes: 80 * GB,
      entries: makeSampleEntries(),
      location: {
        redirected: true,
        projectInCloudSync: true,
        cloudProvider: "dropbox",
        cacheDisplayPath: "~/Library/Caches/ShareCut/video/ep-1",
      },
    });

    expect(panel.visible).toBe(true);
    expect(panel.rows.map((r) => r.kind)).toEqual([
      ...EVICTABLE_CACHE_KINDS,
      ...PROTECTED_STORAGE_KINDS,
    ]);
    for (const row of panel.evictableRows) {
      expect(row.protected).toBe(false);
    }
    for (const row of panel.protectedRows) {
      expect(row.protected).toBe(true);
      expect(row.reclaimableBytes).toBe(0);
      expect(row.formattedReclaimableBytes).toBe("0 B");
    }

    const row1080 = panel.rows.find((r) => r.kind === "proxy_1080p_local");
    expect(row1080?.bytes).toBe(6 * GB);
    expect(row1080?.reclaimableBytes).toBe(4 * GB);
    expect(row1080?.pinnedOrActiveBytes).toBe(2 * GB);

    expect(panel.protectedBytes).toBe(16 * GB);
    expect(panel.cacheUsedBytes).toBe(12 * GB);
    expect(panel.reclaimableTotalBytes).toBe(8 * GB);
    expect(panel.formattedReclaimableTotalBytes).toBe("8.0 GB");
    expect(panel.location?.badge).toBe("Local cache");
  });
});

describe("planFreeSpaceReclaim", () => {
  it("supports local_1080p_only, export_chunk_cache_only, and all_rebuildable_cache presets", () => {
    const entries = makeSampleEntries();

    const p1080 = planFreeSpaceReclaim({
      entries,
      volumeTotalBytes: 200 * GB,
      volumeFreeBytes: 50 * GB,
      preset: "local_1080p_only",
    });
    expect(p1080.selectedEntryIds).toEqual(["1080-old"]);
    expect(p1080.reclaimableBytes).toBe(4 * GB);
    expect(p1080.protectedBytesTouched).toBe(0);
    expect(p1080.skippedProtectedCount).toBe(3);
    expect(p1080.skippedPinnedOrActiveCount).toBe(1);

    const pChunk = planFreeSpaceReclaim({
      entries,
      volumeTotalBytes: 200 * GB,
      volumeFreeBytes: 50 * GB,
      preset: "export_chunk_cache_only",
    });
    expect(pChunk.selectedEntryIds).toEqual(["chunk-old"]);
    expect(pChunk.reclaimableBytes).toBe(1 * GB);
    expect(pChunk.skippedPinnedOrActiveCount).toBe(0);

    const pAll = planFreeSpaceReclaim({
      entries,
      volumeTotalBytes: 200 * GB,
      volumeFreeBytes: 50 * GB,
      preset: "all_rebuildable_cache",
    });
    expect(pAll.selectedEntryIds).toEqual([
      "1080-old",
      "chunk-old",
      "540-idle",
      "360-idle",
      "still-1",
      "sprite-1",
    ]);
    expect(pAll.reclaimableBytes).toBe(8 * GB);
    expect(pAll.projectedCacheUsedBytes).toBe(4 * GB);
    expect(pAll.projectedFreeDiskBytes).toBe(58 * GB);
    expect(pAll.protectedBytesTouched).toBe(0);
    expect(pAll.skippedPinnedOrActiveCount).toBe(2);
  });

  it("evicts strictly by LRU + id tie-breaker down to keepBudgetBytes in over_budget_lru", () => {
    const entries: readonly VideoStorageEntry[] = [
      {
        id: "b-tie",
        kind: "proxy_540p",
        byteSize: 2 * GB,
        lastAccessedAtMs: 500,
      },
      {
        id: "a-tie",
        kind: "proxy_540p",
        byteSize: 2 * GB,
        lastAccessedAtMs: 500,
      },
      {
        id: "pinned-oldest",
        kind: "proxy_540p",
        byteSize: 2 * GB,
        lastAccessedAtMs: 100,
        pinned: true,
      },
      {
        id: "active-old",
        kind: "proxy_360p",
        byteSize: 2 * GB,
        lastAccessedAtMs: 200,
        activeInPlayback: true,
      },
      {
        id: "raw-1",
        kind: "raw_camera_media",
        byteSize: 10 * GB,
        lastAccessedAtMs: 10,
      },
      {
        id: "newest",
        kind: "sprites",
        byteSize: 2 * GB,
        lastAccessedAtMs: 900,
      },
    ];
    const plan = planFreeSpaceReclaim({
      entries,
      volumeTotalBytes: 100 * GB,
      volumeFreeBytes: 30 * GB,
      preset: "over_budget_lru",
      keepBudgetBytes: 7 * GB,
    });
    expect(plan.cacheUsedBeforeBytes).toBe(10 * GB);
    expect(plan.selectedEntryIds).toEqual(["a-tie", "b-tie"]);
    expect(plan.projectedCacheUsedBytes).toBe(6 * GB);
    expect(plan.protectedBytesTouched).toBe(0);
    expect(plan.skippedProtectedCount).toBe(1);
    expect(plan.skippedPinnedOrActiveCount).toBe(2);
  });

  it("supports explicit targetKinds and rejects any protected kind with RangeError", () => {
    const custom = planFreeSpaceReclaim({
      entries: makeSampleEntries(),
      volumeTotalBytes: 200 * GB,
      volumeFreeBytes: 50 * GB,
      targetKinds: ["stills", "sprites", "stills"],
    });
    expect(custom.preset).toBeNull();
    expect(custom.targetKinds).toEqual(["stills", "sprites"]);
    expect(custom.selectedEntryIds).toEqual(["still-1", "sprite-1"]);
    expect(custom.reclaimableBytes).toBe(512 * MB);

    for (const protectedKind of PROTECTED_STORAGE_KINDS) {
      expect(() =>
        planFreeSpaceReclaim({
          entries: makeSampleEntries(),
          volumeTotalBytes: 200 * GB,
          volumeFreeBytes: 50 * GB,
          targetKinds: [
            protectedKind as unknown as (typeof EVICTABLE_CACHE_KINDS)[number],
          ],
        }),
      ).toThrow(RangeError);
    }

    for (const conflicting of [
      "local_1080p_only",
      "export_chunk_cache_only",
      "all_rebuildable_cache",
    ] as const) {
      expect(() =>
        planFreeSpaceReclaim({
          entries: makeSampleEntries(),
          volumeTotalBytes: 200 * GB,
          volumeFreeBytes: 50 * GB,
          preset: conflicting,
          targetKinds: ["sprites"],
        }),
      ).toThrow(RangeError);
    }

    const filteredLru = planFreeSpaceReclaim({
      entries: makeSampleEntries(),
      volumeTotalBytes: 200 * GB,
      volumeFreeBytes: 50 * GB,
      preset: "over_budget_lru",
      targetKinds: ["proxy_1080p_local", "export_chunk_cache"],
      keepBudgetBytes: 9 * GB,
    });
    expect(filteredLru.preset).toBe("over_budget_lru");
    expect(filteredLru.selectedEntryIds).toEqual(["1080-old"]);
    expect(filteredLru.projectedCacheUsedBytes).toBe(8 * GB);
  });
});

describe("describeVideoCacheLocation", () => {
  it("produces exact Dropbox copy and handles all cloud providers and local project folders", () => {
    const dropbox = describeVideoCacheLocation({
      redirected: true,
      projectInCloudSync: true,
      cloudProvider: "dropbox",
      cacheDisplayPath: "~/Library/Caches/ShareCut/video/ep-1",
    });
    expect(dropbox).toEqual({
      redirected: true,
      badge: "Local cache",
      title: "Kept on this computer",
      explanation:
        "Your project is in Dropbox, so video caches stay on this computer to avoid syncing gigabytes of temporary files.",
      cacheDisplayPath: "~/Library/Caches/ShareCut/video/ep-1",
      providerDisplayName: "Dropbox",
    });

    const expectedNames: Record<(typeof CLOUD_SYNC_PROVIDERS)[number], string> =
      {
        dropbox: "Dropbox",
        icloud: "iCloud Drive",
        onedrive: "OneDrive",
        google_drive: "Google Drive",
        box: "Box",
        other: "Cloud-synced folder",
      };
    for (const provider of CLOUD_SYNC_PROVIDERS) {
      const desc = describeVideoCacheLocation({
        redirected: true,
        projectInCloudSync: true,
        cloudProvider: provider,
        cacheDisplayPath: "cache/video/ep-1",
      });
      expect(desc.badge).toBe("Local cache");
      expect(desc.providerDisplayName).toBe(expectedNames[provider]);
    }

    const local = describeVideoCacheLocation({
      redirected: false,
      projectInCloudSync: false,
      cloudProvider: null,
      cacheDisplayPath: "project/.sharecut/video",
    });
    expect(local.badge).toBe("Project folder");
    expect(local.title).toBe("Stored with your project");
    expect(local.providerDisplayName).toBeNull();

    const redirectedNonCloud = describeVideoCacheLocation({
      redirected: true,
      projectInCloudSync: false,
      cloudProvider: null,
      cacheDisplayPath: "~/Library/Caches/ShareCut/video/ep-1",
    });
    expect(redirectedNonCloud.badge).toBe("Local cache");
    expect(redirectedNonCloud.title).toBe("Kept on this computer");
    expect(redirectedNonCloud.explanation).toBe(
      "Video caches stay on this computer outside the project folder so temporary files stay local.",
    );
    expect(redirectedNonCloud.providerDisplayName).toBeNull();

    const unredirectedCloud = describeVideoCacheLocation({
      redirected: false,
      projectInCloudSync: true,
      cloudProvider: "dropbox",
      cacheDisplayPath: "Dropbox/Shows/ep-1/.sharecut/video",
    });
    expect(unredirectedCloud.badge).toBe("Project folder");
    expect(unredirectedCloud.title).toBe("Stored with your project");
    expect(unredirectedCloud.explanation).toBe(
      "Your project is in Dropbox and video caches stay inside your project folder.",
    );
    expect(unredirectedCloud.providerDisplayName).toBe("Dropbox");
  });
});

describe("runtime RangeError validation", () => {
  it("rejects malformed containers, duplicate IDs, volume mismatches, control chars, and prototype keys", () => {
    expect(() =>
      computeVideoCacheBudget(
        null as unknown as Parameters<typeof computeVideoCacheBudget>[0],
      ),
    ).toThrow(RangeError);
    expect(() =>
      computeVideoCacheBudget(
        [] as unknown as Parameters<typeof computeVideoCacheBudget>[0],
      ),
    ).toThrow(RangeError);
    expect(() =>
      computeVideoCacheBudget({
        volumeTotalBytes: 10 * GB,
        volumeFreeBytes: 11 * GB,
        cacheUsedBytes: 0,
      }),
    ).toThrow(RangeError);

    expect(() =>
      buildVideoStoragePanelState({
        hasVideo: true,
        volumeTotalBytes: 100 * GB,
        volumeFreeBytes: 50 * GB,
        entries: [
          { id: "dup", kind: "sprites", byteSize: 100 },
          { id: "dup", kind: "stills", byteSize: 200 },
        ],
      }),
    ).toThrow(RangeError);

    expect(() =>
      buildVideoStoragePanelState({
        hasVideo: true,
        volumeTotalBytes: 100 * GB,
        volumeFreeBytes: 50 * GB,
        entries: [
          {
            id: "bad-kind",
            kind: "toString" as unknown as VideoStorageEntry["kind"],
            byteSize: 100,
          },
        ],
      }),
    ).toThrow(RangeError);

    expect(() =>
      planFreeSpaceReclaim({
        entries: makeSampleEntries(),
        volumeTotalBytes: 100 * GB,
        volumeFreeBytes: 50 * GB,
        preset: "constructor" as unknown as (typeof FREE_SPACE_PRESETS)[number],
      }),
    ).toThrow(RangeError);

    expect(() =>
      planFreeSpaceReclaim({
        entries: makeSampleEntries(),
        volumeTotalBytes: 100 * GB,
        volumeFreeBytes: 50 * GB,
        targetKinds: [],
      }),
    ).toThrow(RangeError);

    expect(() =>
      describeVideoCacheLocation({
        redirected: true,
        projectInCloudSync: true,
        cloudProvider:
          "__proto__" as unknown as (typeof CLOUD_SYNC_PROVIDERS)[number],
        cacheDisplayPath: "cache/video",
      }),
    ).toThrow(RangeError);

    expect(() =>
      describeVideoCacheLocation({
        redirected: true,
        projectInCloudSync: true,
        cloudProvider: "dropbox",
        cacheDisplayPath: "cache/\u0007video",
      }),
    ).toThrow(RangeError);
    expect(() =>
      describeVideoCacheLocation({
        redirected: true,
        projectInCloudSync: true,
        cloudProvider: "dropbox",
        cacheDisplayPath: "cache/\u0085video",
      }),
    ).toThrow(RangeError);
  });
});
