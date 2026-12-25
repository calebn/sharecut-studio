import { describe, expect, it } from "vitest";
import { selectFrameSourceTier } from "./frameSourceTiers";

const ALL_AVAILABLE = {
  proxy360p: true,
  proxy540p: true,
  proxy1080pLocal: true,
  fullResStill: true,
  spriteScrub: true,
} as const;

describe("selectFrameSourceTier", () => {
  it("never selects 1080p local or decodes 4K on tunnel/share playback", () => {
    const sharePlay = selectFrameSourceTier({
      mode: "playing",
      deviceClass: "desktop",
      isTunnelOrShare: true,
      hasCameraMedia: true,
      hostLocal1080pOptIn: true,
      availableTiers: ALL_AVAILABLE,
    });
    expect(sharePlay.tier).toBe("proxy_360p");
    expect(sharePlay.decodesOriginal4K).toBe(false);
    expect(sharePlay.localOnlyAllowed).toBe(false);

    // Even if 360p is unavailable on share/tunnel, 1080p local stays blocked -> 540p.
    const shareFallback = selectFrameSourceTier({
      mode: "playing",
      deviceClass: "desktop",
      isTunnelOrShare: true,
      hasCameraMedia: true,
      hostLocal1080pOptIn: true,
      availableTiers: { ...ALL_AVAILABLE, proxy360p: false },
    });
    expect(shareFallback.tier).toBe("proxy_540p");
    expect(shareFallback.decodesOriginal4K).toBe(false);
  });

  it("prefers 360p on phones, 540p on desktop by default, and 1080p only with host-local opt-in", () => {
    const phonePlay = selectFrameSourceTier({
      mode: "playing",
      deviceClass: "phone",
      isTunnelOrShare: false,
      hasCameraMedia: true,
      hostLocal1080pOptIn: true,
      availableTiers: ALL_AVAILABLE,
    });
    expect(phonePlay.tier).toBe("proxy_360p");
    expect(phonePlay.localOnlyAllowed).toBe(false);

    const desktopDefault = selectFrameSourceTier({
      mode: "playing",
      deviceClass: "desktop",
      isTunnelOrShare: false,
      hasCameraMedia: true,
      availableTiers: ALL_AVAILABLE,
    });
    expect(desktopDefault.tier).toBe("proxy_540p");
    expect(desktopDefault.decodesOriginal4K).toBe(false);

    const desktopOptIn = selectFrameSourceTier({
      mode: "playing",
      deviceClass: "desktop",
      isTunnelOrShare: false,
      hasCameraMedia: true,
      hostLocal1080pOptIn: true,
      availableTiers: ALL_AVAILABLE,
    });
    expect(desktopOptIn.tier).toBe("proxy_1080p_local");
    expect(desktopOptIn.decodesOriginal4K).toBe(false);
  });

  it("plays grids of five and more from the 360p files, also with 1080p on", () => {
    const tierOf = (tiles: number, proxy360p = true) =>
      selectFrameSourceTier({
        mode: "playing",
        deviceClass: "desktop",
        isTunnelOrShare: false,
        hasCameraMedia: true,
        hostLocal1080pOptIn: true,
        tiles,
        availableTiers: { ...ALL_AVAILABLE, proxy360p },
      }).tier;
    expect(tierOf(4)).toBe("proxy_1080p_local");
    expect(tierOf(5)).toBe("proxy_360p");
    expect(tierOf(9, false)).toBe("proxy_1080p_local");
  });

  it("promotes paused/reframing to full_res_still, scrubbing to sprite_scrub, and handles slates", () => {
    const paused = selectFrameSourceTier({
      mode: "paused",
      deviceClass: "desktop",
      isTunnelOrShare: false,
      hasCameraMedia: true,
      availableTiers: ALL_AVAILABLE,
    });
    expect(paused.tier).toBe("full_res_still");
    expect(paused.stillFallback).toBe("proxy_540p");
    expect(paused.decodesOriginal4K).toBe(true);

    const reframing = selectFrameSourceTier({
      mode: "reframing",
      deviceClass: "desktop",
      isTunnelOrShare: true,
      hasCameraMedia: true,
      availableTiers: ALL_AVAILABLE,
    });
    expect(reframing.tier).toBe("full_res_still");
    expect(reframing.decodesOriginal4K).toBe(true);

    const scrubbing = selectFrameSourceTier({
      mode: "scrubbing",
      deviceClass: "desktop",
      isTunnelOrShare: false,
      hasCameraMedia: true,
      availableTiers: ALL_AVAILABLE,
    });
    expect(scrubbing.tier).toBe("sprite_scrub");
    expect(scrubbing.decodesOriginal4K).toBe(false);

    const noCamera = selectFrameSourceTier({
      mode: "playing",
      deviceClass: "desktop",
      isTunnelOrShare: false,
      hasCameraMedia: false,
      availableTiers: ALL_AVAILABLE,
    });
    expect(noCamera.tier).toBe("no_camera_slate");

    const offlineNoCache = selectFrameSourceTier({
      mode: "playing",
      deviceClass: "desktop",
      isTunnelOrShare: false,
      hasCameraMedia: true,
      online: false,
      availableTiers: {
        proxy360p: false,
        proxy540p: false,
        proxy1080pLocal: false,
        fullResStill: false,
        spriteScrub: false,
      },
    });
    expect(offlineNoCache.tier).toBe("offline_slate");
  });
});
