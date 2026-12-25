import { describe, expect, it } from "vitest";
import {
  APPROACHING_CAP_RATIO,
  CLOUD_SYNC_PROVIDERS,
  computeVideoCacheBudget,
  DEFAULT_DISK_CRITICAL_BYTES,
  describeVideoCacheLocation,
  formatStorageBytes,
  VIDEO_CACHE_DISK_FRACTION,
  VIDEO_CACHE_HARD_CAP_BYTES,
} from "./videoStorageModel";

const KB = 1024;
const MB = 1024 * KB;
const GB = 1024 * MB;

describe("videoStorageModel constants", () => {
  it("exports canonical #6034 constants and kind tuples", () => {
    expect(VIDEO_CACHE_HARD_CAP_BYTES).toBe(20 * GB);
    expect(VIDEO_CACHE_DISK_FRACTION).toBe(0.1);
    expect(APPROACHING_CAP_RATIO).toBe(0.85);
    expect(DEFAULT_DISK_CRITICAL_BYTES).toBe(2 * GB);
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
