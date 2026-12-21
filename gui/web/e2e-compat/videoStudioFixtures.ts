import type { Page } from "@playwright/test";
import type { OverlayEntryResponse } from "../src/api/videoOverlays";

export const TINY_PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=",
  "base64",
);

export const STUDIO_CAMERAS = [
  {
    camera_id: "cam-a",
    label: "Host camera",
    follows_track_id: "track-0",
    wide: false,
    media: [
      {
        media_id: "media-a",
        source_id: "src-a",
        kind: "video",
        label: "Camera A",
        display_path: "cameras/cam-a.mp4",
        storage_mode: "linked",
        quick_fp: "fp-cam-a",
        size_bytes: 1_048_576,
        duration_sec: 120,
        width: 1920,
        height: 1080,
        rotation: 0,
        display_width: 1920,
        display_height: 1080,
        codec: "h264",
        synced: true,
        sync: [
          {
            id: "sync-a",
            lead_source_id: "host-mic",
            offset_sec: 0,
            drift_ppm: 0,
            lip_offset_ms: 0,
            method: "waveform",
            confidence: 0.98,
            confirmed: true,
            synced: true,
          },
        ],
      },
    ],
  },
  {
    camera_id: "cam-b",
    label: "Guest camera",
    follows_track_id: "track-1",
    wide: true,
    media: [
      {
        media_id: "media-b",
        source_id: "src-b",
        kind: "video",
        label: "Camera B",
        display_path: "cameras/cam-b.mp4",
        storage_mode: "linked",
        quick_fp: "fp-cam-b",
        size_bytes: 1_048_576,
        duration_sec: 120,
        width: 1920,
        height: 1080,
        rotation: 90,
        display_width: 1080,
        display_height: 1920,
        codec: "h264",
        synced: true,
        sync: [
          {
            id: "sync-b",
            lead_source_id: "host-mic",
            offset_sec: 0,
            drift_ppm: 0,
            lip_offset_ms: 0,
            method: "waveform",
            confidence: 0.95,
            confirmed: true,
            synced: true,
          },
        ],
      },
    ],
  },
] as const;

export type StubOverlayEntry = OverlayEntryResponse & {
  readonly fade_sec?: number;
  readonly display_name?: string;
  readonly subtitle?: string;
  readonly alignment?: "left" | "center" | "right";
};

export type VideoStudioStubOptions = {
  readonly initialOverlays?: readonly StubOverlayEntry[];
};

export type ProxyBuildCall = {
  readonly quickFp: string;
  readonly payload: Record<string, unknown>;
};

export type OverlayPatchCall = {
  readonly overlayId: string;
  readonly payload: Record<string, unknown>;
};

export type VideoStudioStubState = {
  readonly overlays: StubOverlayEntry[];
  readonly proxyBuildCalls: ProxyBuildCall[];
  readonly overlayPatchCalls: OverlayPatchCall[];
  manifestFetchCount: number;
};

export function makeManifest(quickFp: string) {
  return {
    schema_version: 1,
    audience: "host",
    quick_fp: quickFp,
    duration_sec: 120,
    tiers: {
      proxy_540p: [
        {
          index: 0,
          start_sec: 0,
          end_sec: 120,
          sha256: "abc123",
          byte_size: 512_000,
          asset_key: `proxies/${quickFp}/540p/0000.mp4`,
        },
      ],
      proxy_360p: [
        {
          index: 0,
          start_sec: 0,
          end_sec: 120,
          sha256: "def456",
          byte_size: 256_000,
          asset_key: `proxies/${quickFp}/360p/0000.mp4`,
        },
      ],
    },
    sprites: [
      {
        sheet_index: 0,
        sha256: "spr000",
        byte_size: 64_000,
        asset_key: `sprites/${quickFp}/0000.jpg`,
      },
    ],
    stills: [
      {
        pts_ms: 0,
        sha256: "stl000",
        byte_size: 48_000,
        asset_key: `stills/${quickFp}/0000.jpg`,
      },
    ],
    manifest_version: "v1",
  };
}

function countsByKind(
  overlays: readonly StubOverlayEntry[],
): Record<"lower_third" | "broll" | "still", number> {
  let lower_third = 0;
  let broll = 0;
  let still = 0;
  for (const overlay of overlays) {
    if (overlay.kind === "lower_third") lower_third += 1;
    else if (overlay.kind === "broll") broll += 1;
    else if (overlay.kind === "still") still += 1;
  }
  return { lower_third, broll, still };
}

function parseJsonBody(raw: unknown): Record<string, unknown> {
  return typeof raw === "object" && raw !== null && !Array.isArray(raw)
    ? (raw as Record<string, unknown>)
    : {};
}

export async function enableVideoCapabilityAndStubApi(
  page: Page,
  options: VideoStudioStubOptions = {},
): Promise<VideoStudioStubState> {
  const state: VideoStudioStubState = {
    overlays: [...(options.initialOverlays ?? [])],
    proxyBuildCalls: [],
    overlayPatchCalls: [],
    manifestFetchCount: 0,
  };

  await page.route(
    (url) => url.pathname === "/api/bootstrap/status",
    async (route) => {
      const response = await route.fetch();
      const raw = (await response.json()) as {
        readonly host?: Record<string, unknown>;
      } & Record<string, unknown>;
      await route.fulfill({
        response,
        contentType: "application/json",
        body: JSON.stringify({
          ...raw,
          host: { ...(raw.host ?? {}), video: true },
        }),
      });
    },
  );

  await page.route("**/api/video/**", async (route) => {
    const request = route.request();
    const method = request.method();
    const url = new URL(request.url());
    const pathname = url.pathname;

    if (pathname === "/api/video/cameras") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ visible: true, cameras: STUDIO_CAMERAS }),
      });
      return;
    }

    if (pathname.startsWith("/api/video/manifest/")) {
      const encodedFp = pathname.slice("/api/video/manifest/".length);
      const quickFp = decodeURIComponent(encodedFp) || "fp-cam-a";
      state.manifestFetchCount += 1;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(makeManifest(quickFp)),
      });
      return;
    }

    if (
      method === "POST" &&
      pathname.startsWith("/api/video/proxies/") &&
      pathname.endsWith("/build")
    ) {
      const encodedFp = pathname.slice(
        "/api/video/proxies/".length,
        -"/build".length,
      );
      const quickFp = decodeURIComponent(encodedFp) || "fp-cam-a";
      const payload = parseJsonBody(request.postDataJSON());
      state.proxyBuildCalls.push({ quickFp, payload });
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          quick_fp: quickFp,
          outcomes: [
            {
              asset_key: `proxies/${quickFp}/540p/0000.mp4`,
              kind: "proxy_540p",
              tier: "540p",
              status: "built",
              byte_size: 512_000,
            },
          ],
          built: 1,
          cached: 0,
          failed: 0,
          cancelled: false,
          redirected_for_cloud_sync: false,
        }),
      });
      return;
    }

    if (pathname.startsWith("/api/video/still/")) {
      const encodedFp = pathname.slice("/api/video/still/".length);
      const quickFp = decodeURIComponent(encodedFp) || "fp-cam-a";
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          quick_fp: quickFp,
          asset_key: `stills/${quickFp}/0.jpg`,
          pts_ms: 0,
          byte_size: 48_000,
          cached: true,
          within_budget: true,
        }),
      });
      return;
    }

    if (pathname.startsWith("/api/video/assets/")) {
      if (pathname.endsWith(".mp4")) {
        await route.fulfill({ status: 204, body: "" });
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: "image/png",
        body: TINY_PNG,
      });
      return;
    }

    if (method === "GET" && pathname === "/api/video/overlays") {
      const digest =
        state.overlays.length === 0 && state.overlayPatchCalls.length === 0
          ? "empty"
          : `digest-${state.overlayPatchCalls.length}-${state.overlays.length}`;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          visible: true,
          overlays: state.overlays,
          total_count: state.overlays.length,
          counts_by_kind: countsByKind(state.overlays),
          aspect: "16:9",
          width: 1920,
          height: 1080,
          overlays_digest: digest,
          brand_template: {
            name: "Default",
            font_family: "IBM Plex Sans",
            primary_color: "#ff6d48",
            secondary_color: "#1e1c1a",
            text_color: "#f1efe8",
            background_color: "#181614",
            background_opacity: 0.85,
            corner_radius_px: 8,
            lower_third_duration_sec: 4,
            caption_style_preset: "default",
          },
        }),
      });
      return;
    }

    if (method === "PATCH" && pathname.startsWith("/api/video/overlays/")) {
      const encodedId = pathname.slice("/api/video/overlays/".length);
      const overlayId = decodeURIComponent(encodedId);
      const payload = parseJsonBody(request.postDataJSON());
      state.overlayPatchCalls.push({ overlayId, payload });
      const idx = state.overlays.findIndex((item) => item.id === overlayId);
      if (idx < 0) {
        await route.fulfill({
          status: 404,
          contentType: "application/json",
          body: JSON.stringify({ detail: `Overlay ${overlayId} not found.` }),
        });
        return;
      }
      const existing = state.overlays[idx];
      const nextStart =
        typeof payload.move_to_sec === "number"
          ? payload.move_to_sec
          : typeof payload.start_sec === "number"
            ? payload.start_sec
            : existing.start_sec;
      const nextEnd =
        typeof payload.move_to_sec === "number"
          ? nextStart + (existing.end_sec - existing.start_sec)
          : typeof payload.end_sec === "number"
            ? payload.end_sec
            : existing.end_sec;
      const nextZ = typeof payload.z === "number" ? payload.z : existing.z;
      const nextRef =
        typeof payload.ref === "string" ? payload.ref : existing.ref;
      const nextMediaPath =
        typeof payload.media_path === "string"
          ? payload.media_path
          : existing.media_path;
      const updated: StubOverlayEntry = {
        ...existing,
        start_sec: nextStart,
        end_sec: nextEnd,
        duration_sec: nextEnd - nextStart,
        z: nextZ,
        ref: nextRef,
        ...(nextMediaPath !== undefined ? { media_path: nextMediaPath } : {}),
      };
      state.overlays[idx] = updated;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          operation: "update",
          overlay_id: overlayId,
          overlay: updated,
          overlays: state.overlays,
          total_count: state.overlays.length,
          overlays_digest: `updated-${state.overlayPatchCalls.length}`,
          registered_source_id: null,
        }),
      });
      return;
    }

    if (pathname === "/api/video/export/readiness") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          visible: true,
          preset_id: "youtube_1080p",
          status: "ready",
          blockers: [],
          warnings: [],
          master_audio_present: true,
          unsynced_cameras: 0,
          missing_media_count: 0,
          estimated_output_bytes: 256_000_000,
          required_disk_bytes: 512_000_000,
          available_disk_bytes: 10_000_000_000,
          encoder_tier: "openh264",
          encoder_name: "libopenh264",
          duration_sec: 120,
        }),
      });
      return;
    }

    if (pathname === "/api/video/storage") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          visible: true,
          total_bytes: 1_024_000,
          budget_bytes: 2_000_000_000,
          cache_dir: "video_cache",
          buckets: [],
        }),
      });
      return;
    }

    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ visible: false }),
    });
  });

  return state;
}
