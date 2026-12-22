import { describe, expect, it } from "vitest";
import type { CameraMonitorState } from "../hooks/useVideoMonitor";
import {
  cutTimeline,
  videoCamera,
  videoManifest,
  videoStill,
} from "../test/videoMonitorFixtures";
import type {
  FrameSourceTierReason,
  VideoFrameSourceTier,
} from "./frameSourceTiers";
import {
  buildMonitorAssetUrl,
  computeMonitorVideoSyncAction,
  monitorSlotMediaFramingVars,
  resolveSlotLayersAt,
  resolveSlotSurfaceAt,
  sanitizeMonitorAssetPath,
} from "./monitorSlotMedia";

function makeDecision(
  tier: VideoFrameSourceTier,
  reason: FrameSourceTierReason,
) {
  return {
    tier,
    reason,
    decodesOriginal4K: false as const,
    localOnlyAllowed: tier === "proxy_1080p_local",
  };
}

function makeEntry(
  overrides: Partial<CameraMonitorState> = {},
): CameraMonitorState {
  return {
    camera: videoCamera(),
    quickFp: "fp-cam-a",
    manifest: videoManifest(),
    still: null,
    tierDecision: makeDecision("proxy_540p", "desktop_540p"),
    ...overrides,
  };
}

describe("sanitizeMonitorAssetPath & buildMonitorAssetUrl", () => {
  it("accepts clean relative keys and encodes quick_fp cleanly", () => {
    expect(sanitizeMonitorAssetPath("proxies/fp-cam-a/540p/0000.mp4")).toBe(
      "proxies/fp-cam-a/540p/0000.mp4",
    );
    expect(
      buildMonitorAssetUrl("fp:cam/a".replace("/", "-"), "stills/fp/12500.jpg"),
    ).toBe("/api/video/assets/fp%3Acam-a/stills/fp/12500.jpg");
  });

  it("rejects control chars before trim, traversal, host roots, schemes, and malformed percent escapes", () => {
    const badAssets = [
      "",
      "   ",
      "\nproxies/fp-cam-a/540p/0000.mp4",
      "proxies/\u0000a.mp4",
      "../secret.mp4",
      "proxies/../secret.mp4",
      "./proxies/a.mp4",
      "/proxies/a.mp4",
      "proxies//a.mp4",
      "proxies/a.mp4?token=1",
      "proxies/a.mp4#frag",
      "/Users/caleb/raw.mp4",
      "https://evil.example/a.mp4",
      "javascript:alert(1)",
      "file:///Users/raw.mp4",
      "//evil.example/a.mp4",
      "proxies\\a.mp4",
      "proxies/%zz/a.mp4",
      "proxies/%2e%2e/a.mp4",
      "proxies/%252e%252e/a.mp4",
    ];
    for (const raw of badAssets) {
      expect(sanitizeMonitorAssetPath(raw)).toBeNull();
      expect(buildMonitorAssetUrl("fp-cam-a", raw)).toBeNull();
    }

    expect(buildMonitorAssetUrl("", "proxies/a.mp4")).toBeNull();
    expect(buildMonitorAssetUrl("../bad", "proxies/a.mp4")).toBeNull();
    expect(buildMonitorAssetUrl("fp\nbad", "proxies/a.mp4")).toBeNull();
  });
});

describe("resolveSlotSurfaceAt", () => {
  it("resolves paused stills from entry.still or nearest manifest.stills", () => {
    const fromCaptured = resolveSlotSurfaceAt(
      makeEntry({
        tierDecision: makeDecision("full_res_still", "paused_full_res_still"),
        still: videoStill({
          quick_fp: "fp-cam-a",
          asset_key: "stills/fp-cam-a/12500.jpg",
          pts_ms: 12500,
        }),
      }),
      12.5,
    );
    expect(fromCaptured).toEqual({
      kind: "still",
      url: "/api/video/assets/fp-cam-a/stills/fp-cam-a/12500.jpg",
      assetKey: "stills/fp-cam-a/12500.jpg",
      ptsMs: 12500,
    });

    const fromManifest = resolveSlotSurfaceAt(
      makeEntry({
        tierDecision: makeDecision("full_res_still", "paused_full_res_still"),
        manifest: videoManifest({
          stills: [
            {
              pts_ms: 2000,
              sha256: "s1",
              byte_size: 1000,
              asset_key: "stills/fp-cam-a/2000.jpg",
            },
            {
              pts_ms: 18000,
              sha256: "s2",
              byte_size: 1000,
              asset_key: "stills/fp-cam-a/18000.jpg",
            },
          ],
        }),
      }),
      17.4,
    );
    expect(fromManifest).toEqual({
      kind: "still",
      url: "/api/video/assets/fp-cam-a/stills/fp-cam-a/18000.jpg",
      assetKey: "stills/fp-cam-a/18000.jpg",
      ptsMs: 18000,
    });
  });

  it("resolves proxy segments with half-open [start, end), matches exact duration end, and returns none out of range", () => {
    const manifest = videoManifest({
      duration_sec: 120,
      tiers: {
        "540p": [
          {
            index: 0,
            start_sec: 0,
            end_sec: 60,
            sha256: "h0",
            byte_size: 1000,
            asset_key: "proxies/fp-cam-a/540p/0000.mp4",
          },
          {
            index: 1,
            start_sec: 60,
            end_sec: 120,
            sha256: "h1",
            byte_size: 1000,
            asset_key: "proxies/fp-cam-a/540p/0001.mp4",
          },
        ],
        "360p": [
          {
            index: 0,
            start_sec: 0,
            end_sec: 120,
            sha256: "h360",
            byte_size: 500,
            asset_key: "proxies/fp-cam-a/360p/0000.mp4",
          },
        ],
        "1080p_local": [
          {
            index: 0,
            start_sec: 0,
            end_sec: 120,
            sha256: "h1080",
            byte_size: 2000,
            asset_key: "proxies/fp-cam-a/1080p/0000.mp4",
          },
        ],
      },
    });
    const entry = makeEntry({ manifest });

    expect(resolveSlotSurfaceAt(entry, 0)).toEqual({
      kind: "video",
      url: "/api/video/assets/fp-cam-a/proxies/fp-cam-a/540p/0000.mp4",
      assetKey: "proxies/fp-cam-a/540p/0000.mp4",
      segmentStartSec: 0,
      segmentEndSec: 60,
      tier: "proxy_540p",
      quickFp: "fp-cam-a",
    });

    // Exact boundary 60.0 enters segment 1 (half-open [0, 60) excluded).
    expect(resolveSlotSurfaceAt(entry, 60)).toEqual({
      kind: "video",
      url: "/api/video/assets/fp-cam-a/proxies/fp-cam-a/540p/0001.mp4",
      assetKey: "proxies/fp-cam-a/540p/0001.mp4",
      segmentStartSec: 60,
      segmentEndSec: 120,
      tier: "proxy_540p",
      quickFp: "fp-cam-a",
    });

    // Exact end of duration resolves final segment cleanly.
    expect(resolveSlotSurfaceAt(entry, 120)).toEqual({
      kind: "video",
      url: "/api/video/assets/fp-cam-a/proxies/fp-cam-a/540p/0001.mp4",
      assetKey: "proxies/fp-cam-a/540p/0001.mp4",
      segmentStartSec: 60,
      segmentEndSec: 120,
      tier: "proxy_540p",
      quickFp: "fp-cam-a",
    });

    // Out-of-range times do NOT fall back to segment 0.
    expect(resolveSlotSurfaceAt(entry, 125)).toEqual({ kind: "none" });
    expect(resolveSlotSurfaceAt(entry, -1)).toEqual({ kind: "none" });

    expect(
      resolveSlotSurfaceAt(
        makeEntry({
          manifest,
          tierDecision: makeDecision("proxy_360p", "phone_or_tunnel_360p"),
        }),
        10,
      ),
    ).toMatchObject({ kind: "video", tier: "proxy_360p" });

    expect(
      resolveSlotSurfaceAt(
        makeEntry({
          manifest,
          tierDecision: makeDecision(
            "proxy_1080p_local",
            "desktop_local_1080p_opt_in",
          ),
        }),
        10,
      ),
    ).toMatchObject({ kind: "video", tier: "proxy_1080p_local" });

    // Canonical backend tier keys ("proxy_360p", "proxy_540p", "proxy_1080p_local")
    const canonicalManifest = videoManifest({
      duration_sec: 60,
      tiers: {
        proxy_540p: [
          {
            index: 0,
            start_sec: 0,
            end_sec: 60,
            sha256: "hc540",
            byte_size: 1000,
            asset_key: "proxies/fp-cam-a/proxy_540p/0000.mp4",
          },
        ],
      },
    });
    expect(
      resolveSlotSurfaceAt(makeEntry({ manifest: canonicalManifest }), 15),
    ).toMatchObject({
      kind: "video",
      tier: "proxy_540p",
      url: "/api/video/assets/fp-cam-a/proxies/fp-cam-a/proxy_540p/0000.mp4",
    });

    // Rejects negative captured still pts_ms and zero-length segment at end_sec
    expect(
      resolveSlotSurfaceAt(
        makeEntry({
          tierDecision: makeDecision("full_res_still", "paused_full_res_still"),
          still: videoStill({ pts_ms: -1 }),
        }),
        0,
      ),
    ).toEqual({ kind: "none" });
    expect(
      resolveSlotSurfaceAt(
        makeEntry({
          manifest: videoManifest({
            duration_sec: 60,
            tiers: {
              proxy_540p: [
                {
                  index: 0,
                  start_sec: 60,
                  end_sec: 60,
                  sha256: "hz",
                  byte_size: 0,
                  asset_key: "proxies/fp-cam-a/proxy_540p/empty.mp4",
                },
              ],
            },
          }),
        }),
        60,
      ),
    ).toEqual({ kind: "none" });
  });

  it("returns none for slate, sprite_scrub, missing quickFp, or unsafe asset paths", () => {
    expect(resolveSlotSurfaceAt(undefined, 0)).toEqual({ kind: "none" });
    expect(
      resolveSlotSurfaceAt(
        makeEntry({
          tierDecision: makeDecision("no_camera_slate", "no_camera_media"),
        }),
        5,
      ),
    ).toEqual({ kind: "none" });
    expect(
      resolveSlotSurfaceAt(
        makeEntry({
          tierDecision: makeDecision(
            "offline_slate",
            "offline_no_cached_source",
          ),
        }),
        5,
      ),
    ).toEqual({ kind: "none" });
    expect(
      resolveSlotSurfaceAt(
        makeEntry({
          tierDecision: makeDecision("sprite_scrub", "fast_scrub_sprites"),
        }),
        5,
      ),
    ).toEqual({ kind: "none" });
    expect(
      resolveSlotSurfaceAt(
        makeEntry({
          quickFp: null,
          manifest: videoManifest({ quick_fp: "" }),
        }),
        5,
      ),
    ).toEqual({ kind: "none" });
    expect(
      resolveSlotSurfaceAt(
        makeEntry({
          manifest: videoManifest({
            tiers: {
              "540p": [
                {
                  index: 0,
                  start_sec: 0,
                  end_sec: 60,
                  sha256: "h0",
                  byte_size: 1000,
                  asset_key: "../escape.mp4",
                },
              ],
            },
          }),
        }),
        5,
      ),
    ).toEqual({ kind: "none" });
  });
});

describe("resolveSlotSurfaceAt", () => {
  const segment = (fp: string, index: number) => ({
    index,
    start_sec: index * 30,
    end_sec: index * 30 + 30,
    sha256: `${fp}-${index}`,
    byte_size: 1,
    asset_key: `proxies/${fp}/540p/000${index}.mp4`,
  });
  const manifestOf = (fp: string) =>
    videoManifest({
      quick_fp: fp,
      tiers: { "540p": [segment(fp, 0), segment(fp, 1)] },
    });
  const entry: CameraMonitorState = {
    camera: videoCamera(),
    quickFp: "fp-cam-a",
    manifest: manifestOf("fp-cam-a"),
    still: null,
    tierDecision: makeDecision("proxy_540p", "desktop_540p"),
    timeline: cutTimeline(),
  };

  it.each([
    [5, "proxies/fp-cam-a/540p/0000.mp4"],
    [12, "proxies/fp-cam-a/540p/0001.mp4"],
  ])("shows the file second the edit reads at %s", (showSec, assetKey) => {
    expect(resolveSlotSurfaceAt(entry, showSec)).toMatchObject({
      kind: "video",
      assetKey,
    });
  });

  it("shows nothing in a hole, before the timing is in, or from another file", () => {
    const none = { kind: "none" };
    expect(resolveSlotSurfaceAt(entry, 17)).toEqual(none);
    expect(resolveSlotSurfaceAt({ ...entry, timeline: null }, 5)).toEqual(none);
    expect(resolveSlotSurfaceAt(entry, 25)).toEqual(none);
    expect(resolveSlotSurfaceAt(undefined, 5)).toEqual(none);
  });

  it("runs the file with the show where no timing is given", () => {
    expect(
      resolveSlotSurfaceAt({ ...entry, timeline: undefined }, 40),
    ).toMatchObject({ assetKey: "proxies/fp-cam-a/540p/0001.mp4" });
  });
});

describe("a slot that plays at 1080p", () => {
  it("plays the smaller file where the 1080p one is not built yet", () => {
    const { tiers } = videoManifest();
    const [first] = tiers["540p"] ?? [];
    if (!first) throw new Error("the fixture lists a 540p file");
    const large = { ...first, asset_key: "proxies/fp-cam-a/1080p/0000.mp4" };
    const later = { ...first, index: 1, start_sec: 60, end_sec: 120 };
    const entry: CameraMonitorState = {
      camera: videoCamera(),
      quickFp: "fp-cam-a",
      manifest: videoManifest({
        tiers: { "1080p_local": [large], "540p": [first, later] },
      }),
      still: null,
      tierDecision: makeDecision(
        "proxy_1080p_local",
        "desktop_local_1080p_opt_in",
      ),
    };
    const tierAt = (sec: number) => {
      const surface = resolveSlotSurfaceAt(entry, sec);
      return surface.kind === "video" ? surface.tier : surface.kind;
    };
    expect(tierAt(30)).toBe("proxy_1080p_local");
    expect(tierAt(90)).toBe("proxy_540p");
    expect(tierAt(500)).toBe("none");
  });
});

describe("a paused slot", () => {
  const paused = (
    stillFallback: VideoFrameSourceTier | undefined,
    tiers = videoManifest().tiers,
  ): CameraMonitorState => ({
    camera: videoCamera(),
    quickFp: "fp-cam-a",
    manifest: videoManifest({
      tiers,
      stills: [
        {
          pts_ms: 2000,
          sha256: "s",
          byte_size: 1,
          asset_key: "stills/fp-cam-a/2000.jpg",
        },
      ],
    }),
    still: videoStill({
      asset_key: "stills/fp-cam-a/9000.jpg",
      pts_ms: 9000,
    }),
    tierDecision: {
      ...makeDecision("full_res_still", "paused_full_res_still"),
      stillFallback,
    },
  });

  it.each([
    [2.0004, "stills/fp-cam-a/2000.jpg"],
    // Perhaps another frame.
    [2.01, "proxies/fp-cam-a/540p/0000.mp4"],
    [1.99, "proxies/fp-cam-a/540p/0000.mp4"],
    [9, "stills/fp-cam-a/9000.jpg"],
    // No still of this frame: the playback file has it.
    [5, "proxies/fp-cam-a/540p/0000.mp4"],
  ])("shows the frame at %s", (sec, assetKey) => {
    expect(resolveSlotSurfaceAt(paused("proxy_540p"), sec)).toMatchObject({
      assetKey,
    });
  });

  it("keeps the playback file under a still, and alone once the still fails", () => {
    const entry = paused("proxy_540p");
    const { video, still } = resolveSlotLayersAt(entry, 9);
    expect(video?.assetKey).toBe("proxies/fp-cam-a/540p/0000.mp4");
    expect(still?.assetKey).toBe("stills/fp-cam-a/9000.jpg");
    expect(resolveSlotLayersAt(entry, 9, [still?.url ?? ""])).toEqual({
      video,
      still: null,
    });
  });

  it("shows the closest still while there is no playback file here", () => {
    for (const entry of [paused("proxy_540p", {}), paused(undefined)]) {
      expect(resolveSlotSurfaceAt(entry, 5)).toMatchObject({
        assetKey: "stills/fp-cam-a/2000.jpg",
      });
    }
  });
});

describe("computeMonitorVideoSyncAction", () => {
  it("starts inside the file, follows its rate, and never seeks past the stretch", () => {
    const stretch = {
      lipOffsetMs: 0,
      segmentStartSec: 4,
      segmentEndSec: 11,
      mediaStartSec: 3,
      mediaRate: 0.5,
      isPlaying: true,
      fps: 30,
    };
    const onTime = computeMonitorVideoSyncAction({
      ...stretch,
      audioSec: 6,
      actualLocalSec: 4,
    });
    expect(onTime).toMatchObject({
      localTargetSec: 4,
      playbackRate: 0.5,
      seekToSec: null,
    });
    const after = computeMonitorVideoSyncAction({
      ...stretch,
      audioSec: 30,
      actualLocalSec: 0,
    });
    expect(after.seekToSec).toBe(6.5);
  });

  it("holds one frame at rate 0 while the audio plays", () => {
    const held = computeMonitorVideoSyncAction({
      audioSec: 4.2,
      lipOffsetMs: 0,
      segmentStartSec: 4,
      segmentEndSec: 4.3,
      mediaStartSec: 9.5,
      mediaRate: 0,
      actualLocalSec: 2,
      isPlaying: true,
    });
    expect(held).toMatchObject({
      shouldPlay: false,
      playbackRate: 1,
      seekToSec: 9.5,
    });
  });

  it("applies lip offset, segment-local subtraction, hold deadband, rate nudge, and hard seek", () => {
    // Target: 72.5 + 0.1 = 72.6 => segmentStartSec 60 => localTargetSec 12.6
    const hold = computeMonitorVideoSyncAction({
      audioSec: 72.5,
      lipOffsetMs: 100,
      segmentStartSec: 60,
      segmentEndSec: 120,
      actualLocalSec: 12.605, // 0.15 frames at 30fps <= 0.5 frames
      isPlaying: true,
      fps: 30,
    });
    expect(hold).toMatchObject({
      action: "hold",
      shouldPlay: true,
      playbackRate: 1,
      seekToSec: null,
    });
    expect(hold.localTargetSec).toBeCloseTo(12.6, 9);

    // 1.5 frames behind -> rate nudge within [0.97, 1.03]
    const nudge = computeMonitorVideoSyncAction({
      audioSec: 72.5,
      lipOffsetMs: 100,
      segmentStartSec: 60,
      segmentEndSec: 120,
      actualLocalSec: 12.55,
      isPlaying: true,
      fps: 30,
    });
    expect(nudge.action).toBe("nudge_rate");
    expect(nudge.shouldPlay).toBe(true);
    expect(nudge.playbackRate).toBeGreaterThan(1);
    expect(nudge.playbackRate).toBeLessThanOrEqual(1.03);
    expect(nudge.seekToSec).toBeNull();

    // >3 frames off -> hard seek
    const seek = computeMonitorVideoSyncAction({
      audioSec: 72.5,
      lipOffsetMs: 100,
      segmentStartSec: 60,
      segmentEndSec: 120,
      actualLocalSec: 10,
      isPlaying: true,
      fps: 30,
    });
    expect(seek).toMatchObject({
      action: "hard_seek",
      shouldPlay: true,
      playbackRate: 1,
    });
    expect(seek.seekToSec).toBeCloseTo(12.6, 9);
    expect(seek.localTargetSec).toBeCloseTo(12.6, 9);
  });

  it("pauses and keeps playbackRate=1 when audio is paused", () => {
    const paused = computeMonitorVideoSyncAction({
      audioSec: 15,
      lipOffsetMs: 0,
      segmentStartSec: 0,
      segmentEndSec: 60,
      actualLocalSec: 4,
      isPlaying: false,
      fps: 30,
    });
    expect(paused).toEqual({
      action: "hard_seek",
      shouldPlay: false,
      playbackRate: 1,
      seekToSec: 15,
      localTargetSec: 15,
    });
  });

  it("maps framing_default and sourceUv into CSS box placement vars or undefined when absent", () => {
    expect(monitorSlotMediaFramingVars(undefined)).toBeUndefined();
    expect(monitorSlotMediaFramingVars(null)).toBeUndefined();

    expect(monitorSlotMediaFramingVars({ cx: 0.5, cy: 0.5, zoom: 1 })).toEqual({
      "--slot-media-left": "0.0000%",
      "--slot-media-top": "0.0000%",
      "--slot-media-width": "100.0000%",
      "--slot-media-height": "100.0000%",
    });

    // Centers crop window [0, 0.5] x [0.5, 1] around focal point (0.25, 0.75) at 2x zoom.
    expect(
      monitorSlotMediaFramingVars({ cx: 0.25, cy: 0.75, zoom: 2 }),
    ).toEqual({
      "--slot-media-left": "0.0000%",
      "--slot-media-top": "-100.0000%",
      "--slot-media-width": "200.0000%",
      "--slot-media-height": "200.0000%",
    });

    // Interior pan (0.6, 0.4) at 2x zoom places crop [0.35, 0.85] x [0.15, 0.65] cleanly.
    expect(monitorSlotMediaFramingVars({ cx: 0.6, cy: 0.4, zoom: 2 })).toEqual({
      "--slot-media-left": "-70.0000%",
      "--slot-media-top": "-30.0000%",
      "--slot-media-width": "200.0000%",
      "--slot-media-height": "200.0000%",
    });

    // Out-of-range coordinates and zoom clamp to [0, 1] and [1, MAX_ZOOM] without revealing margins.
    expect(
      monitorSlotMediaFramingVars({ cx: -0.5, cy: 1.5, zoom: 10 }),
    ).toEqual({
      "--slot-media-left": "0.0000%",
      "--slot-media-top": "-300.0000%",
      "--slot-media-width": "400.0000%",
      "--slot-media-height": "400.0000%",
    });

    expect(
      monitorSlotMediaFramingVars({ cx: 0.25, cy: 0.75, zoom: 0.5 }),
    ).toEqual({
      "--slot-media-left": "0.0000%",
      "--slot-media-top": "0.0000%",
      "--slot-media-width": "100.0000%",
      "--slot-media-height": "100.0000%",
    });

    expect(
      monitorSlotMediaFramingVars({
        cx: Number.NaN,
        cy: Number.POSITIVE_INFINITY,
        zoom: Number.NEGATIVE_INFINITY,
      }),
    ).toEqual({
      "--slot-media-left": "0.0000%",
      "--slot-media-top": "0.0000%",
      "--slot-media-width": "100.0000%",
      "--slot-media-height": "100.0000%",
    });

    // Honors compositor-planned aspect-aware sourceUv (e.g. 16:9 camera in 8:9 split slot at 1.6x zoom).
    expect(
      monitorSlotMediaFramingVars(
        { cx: 0.32, cy: 0.68, zoom: 1.6 },
        { u0: 0.16375, u1: 0.47625, v0: 0.3675, v1: 0.9925 },
      ),
    ).toEqual({
      "--slot-media-left": "-52.4000%",
      "--slot-media-top": "-58.8000%",
      "--slot-media-width": "320.0000%",
      "--slot-media-height": "160.0000%",
    });
  });
});
