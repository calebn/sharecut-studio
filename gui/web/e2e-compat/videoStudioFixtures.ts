import type { Page, Route } from "@playwright/test";
import type { OverlayEntryResponse } from "../src/api/videoOverlays";
import type { VideoFolderDiscoveryResponse } from "../src/types/api.generated";
import type {
  ProgramFramingView,
  ProgramView,
} from "../src/types/project.generated";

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

export type SocialClipStub = {
  readonly id: string;
  readonly start: number;
  readonly end: number;
  readonly approved?: boolean;
  readonly title_suggestion?: string;
};

export const DEFAULT_STUDIO_PROGRAM: ProgramView = {
  mode: "auto",
  director: {},
  switch_count: 1,
  summary: "2 cameras · 1 shot",
  cameras: STUDIO_CAMERAS.map((cam) => ({
    id: cam.camera_id,
    label: cam.label,
    follows_track_id: cam.follows_track_id,
    wide: cam.wide,
    synced: cam.media.some((m) => m.synced),
    media_ids: cam.media.map((m) => m.media_id),
    synced_media_ids: cam.media.filter((m) => m.synced).map((m) => m.media_id),
    framing: [],
  })),
  shots: [
    {
      id: "shot-1",
      start: 0,
      end: 120,
      cam: "cam-a",
      also: [],
      layout: 1,
      source: "auto",
      reviewed: false,
      reason: "active_speaker",
      locked_by: null,
      held_by_comment: null,
      framing: [],
    },
  ],
  overlays: [],
  unreviewed_ids: ["shot-1"],
  captions: { enabled: true, style_id: "default", max_lines: 2 },
  colors: { text: "#FFFFFF", box: "#0F172A", highlight: "#FFD400" },
  font: "inter",
  outputs: [],
};

/** The studio Program with the first camera framed as given. */
export function framedProgram(
  framing: ProgramFramingView | null,
  overrides: Partial<ProgramView> = {},
): ProgramView {
  return {
    ...DEFAULT_STUDIO_PROGRAM,
    cameras: DEFAULT_STUDIO_PROGRAM.cameras.map((cam, idx) =>
      idx === 0 ? { ...cam, framing: framing ? [framing] : [] } : cam,
    ),
    ...overrides,
  };
}

export type VideoStudioStubOptions = {
  readonly initialOverlays?: readonly StubOverlayEntry[];
  readonly socialClips?: readonly SocialClipStub[];
  readonly programVideo?: ProgramView | null;
  readonly prepareState?: "building" | "ready" | "cancelled";
};

export type OverlayCommandCall = {
  readonly type: string;
  readonly payload: Record<string, unknown>;
};

export type PayloadCall = {
  readonly payload: Record<string, unknown>;
};

export type AutoReframeCall = {
  readonly cameraId: string;
  readonly payload: Record<string, unknown>;
};

export type VideoStudioStubState = {
  readonly overlays: StubOverlayEntry[];
  readonly prepareCalls: PayloadCall[];
  readonly overlayCommandCalls: OverlayCommandCall[];
  readonly folderDiscoverCalls: PayloadCall[];
  readonly exportRenderCalls: PayloadCall[];
  readonly socialClipRenderCalls: PayloadCall[];
  readonly autoReframeCalls: AutoReframeCall[];
  readonly framingCommandCalls: PayloadCall[];
  /** Crops and cameras set for one shot. The stub notes them and changes nothing. */
  readonly shotCommandCalls: OverlayCommandCall[];
  manifestFetchCount: number;
  /** What the stubbed host answers about building previews. */
  prepareState: "building" | "ready" | "cancelled";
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

/** Answers a render route with a job that has already finished with *result*. */
export async function fulfillVideoRenderJob(
  page: Page,
  route: Route,
  result: Record<string, unknown>,
): Promise<void> {
  const job = {
    id: `video-${crypto.randomUUID()}`,
    kind: "video_export",
    project_path: "",
    from_step: null,
    only_step: null,
    status: "ok",
    current: null,
    total: null,
    message: "Video exported",
    error: null,
    elapsed_sec: 1,
    steps: [],
    result,
  };
  await page.route(
    (url) => url.pathname === "/api/pipeline/status",
    (status) =>
      status.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          running: false,
          job,
          jobs: [job],
          running_count: 0,
        }),
      }),
  );
  await route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({ job_id: job.id, job }),
  });
}

function parseJsonBody(raw: unknown): Record<string, unknown> {
  return typeof raw === "object" && raw !== null && !Array.isArray(raw)
    ? (raw as Record<string, unknown>)
    : {};
}

function strField(
  payload: Record<string, unknown>,
  key: string,
  fallback: string,
): string {
  const val = payload[key];
  return typeof val === "string" && val.length > 0 ? val : fallback;
}

function numField(
  payload: Record<string, unknown>,
  key: string,
  fallback: number,
): number {
  const val = payload[key];
  return typeof val === "number" ? val : fallback;
}

function patchDocumentEnvelope(
  raw: Record<string, unknown>,
  sections: readonly { readonly key: string; readonly value: unknown }[],
): Record<string, unknown> {
  if (sections.length === 0) return raw;
  const patchMap = Object.fromEntries(sections.map((s) => [s.key, s.value]));
  const next: Record<string, unknown> = { ...raw };
  if (typeof raw.project === "object" && raw.project !== null) {
    next.project = { ...(raw.project as Record<string, unknown>), ...patchMap };
  }
  if (typeof raw.patch === "object" && raw.patch !== null) {
    next.patch = { ...(raw.patch as Record<string, unknown>), ...patchMap };
  }
  if (typeof raw.delta === "object" && raw.delta !== null) {
    const delta = raw.delta as Record<string, unknown>;
    if (Array.isArray(delta.operations)) {
      const keys = new Set(sections.map((s) => s.key));
      const ops = delta.operations.filter(
        (op) =>
          !(
            typeof op === "object" &&
            op !== null &&
            keys.has(String((op as Record<string, unknown>).section))
          ),
      );
      for (const { key, value } of sections) {
        ops.push({ type: "replace", section: key, parent: null, value });
      }
      next.delta = { ...delta, operations: ops };
    }
  }
  return next;
}

/** Apply an overlay command to the stubbed list and name the overlay it changed. */
function applyOverlayCommand(
  state: VideoStudioStubState,
  { type, payload }: OverlayCommandCall,
): string {
  if (type === "AddOverlay") {
    const start = numField(payload, "start", 0);
    const end = numField(payload, "end", start);
    const id = `ov-added-${state.overlayCommandCalls.length}`;
    state.overlays.push({
      id,
      kind:
        payload.kind === "broll" || payload.kind === "still"
          ? payload.kind
          : "lower_third",
      start_sec: start,
      end_sec: end,
      duration_sec: end - start,
      ref: strField(payload, "ref", "speaker-1"),
      z: numField(payload, "z", 0),
    });
    return id;
  }
  const id = strField(payload, "overlay_id", "");
  const at = state.overlays.findIndex((item) => item.id === id);
  const existing = state.overlays[at];
  if (!existing) throw new Error(`The stub has no overlay ${id}`);
  if (type === "RemoveOverlay") {
    state.overlays.splice(at, 1);
    return id;
  }
  const start = numField(payload, "start", existing.start_sec);
  const end =
    type === "MoveOverlay"
      ? start + existing.duration_sec
      : numField(payload, "end", existing.end_sec);
  state.overlays[at] = {
    ...existing,
    start_sec: start,
    end_sec: end,
    duration_sec: end - start,
    z: numField(payload, "z", existing.z),
    ref: strField(payload, "ref", existing.ref),
  };
  return id;
}

export async function enableVideoCapabilityAndStubApi(
  page: Page,
  options: VideoStudioStubOptions = {},
): Promise<VideoStudioStubState> {
  const state: VideoStudioStubState = {
    overlays: [...(options.initialOverlays ?? [])],
    prepareCalls: [],
    overlayCommandCalls: [],
    folderDiscoverCalls: [],
    exportRenderCalls: [],
    socialClipRenderCalls: [],
    autoReframeCalls: [],
    framingCommandCalls: [],
    shotCommandCalls: [],
    manifestFetchCount: 0,
    prepareState: options.prepareState ?? "ready",
  };

  const videoSection: { readonly key: string; value: unknown } = {
    key: "video",
    value:
      options.programVideo === undefined
        ? DEFAULT_STUDIO_PROGRAM
        : options.programVideo,
  };
  const docSections: { readonly key: string; readonly value: unknown }[] = [
    videoSection,
    ...(options.socialClips !== undefined
      ? [{ key: "social_clips", value: options.socialClips }]
      : []),
  ];
  let documentState: Record<string, unknown> = {};
  await page.route(
    (url) => url.pathname === "/api/document/state",
    async (route) => {
      try {
        const response = await route.fetch();
        const raw = parseJsonBody(await response.json());
        documentState = raw;
        await route.fulfill({
          response,
          contentType: "application/json",
          body: JSON.stringify(patchDocumentEnvelope(raw, docSections)),
        });
      } catch {
        await route.abort().catch(() => undefined);
      }
    },
  );

  await page.routeWebSocket(
    (url) => url.pathname === "/api/host/ws",
    (ws) => {
      const server = ws.connectToServer();
      server.onMessage((message) => {
        if (typeof message !== "string") {
          ws.send(message);
          return;
        }
        const frame = parseJsonBody(JSON.parse(message));
        if (
          frame.plane !== "document" ||
          (frame.type !== "Snapshot" && frame.type !== "Applied")
        ) {
          ws.send(message);
          return;
        }
        const raw = parseJsonBody(frame.snapshot);
        const { server_seq, state_token } = raw;
        documentState = { ...documentState, server_seq, state_token };
        const snapshot = patchDocumentEnvelope(raw, docSections);
        ws.send(JSON.stringify({ ...frame, snapshot }));
      });
    },
  );

  await page.route(
    (url) => url.pathname === "/api/bootstrap/status",
    async (route) => {
      try {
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
      } catch {
        await route.abort().catch(() => undefined);
      }
    },
  );

  await page.route(
    (url) => url.pathname === "/api/document/command",
    async (route) => {
      const body = parseJsonBody(route.request().postDataJSON());
      const type = strField(body, "type", "");
      if (type === "SetCameraFraming") {
        const payload = parseJsonBody(body.payload);
        state.framingCommandCalls.push({ payload });
        videoSection.value = framedProgram(
          (payload.framing ?? null) as ProgramFramingView | null,
        );
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            command: { type, payload: { result: { changed: true } } },
            snapshot: patchDocumentEnvelope(documentState, docSections),
          }),
        });
        return;
      }
      if (type === "SetShotFraming" || type === "SetShotAngle") {
        const payload = parseJsonBody(body.payload);
        state.shotCommandCalls.push({ type, payload });
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            command: { type, payload: { result: { changed: true } } },
          }),
        });
        return;
      }
      if (!type.endsWith("Overlay")) {
        await route.fallback();
        return;
      }
      const call = { type, payload: parseJsonBody(body.payload) };
      state.overlayCommandCalls.push(call);
      const overlay_id = applyOverlayCommand(state, call);
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          command: { type, payload: { result: { changed: true, overlay_id } } },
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

    if (pathname === "/api/video/timeline") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          cameras: [],
          picture: (videoSection.value as ProgramView | null)?.shots.map(
            (shot) => [shot.start, shot.end, shot.cam, shot.also],
          ),
        }),
      });
      return;
    }

    if (
      method === "POST" &&
      pathname === "/api/video/cameras/discover-folder"
    ) {
      const payload = parseJsonBody(request.postDataJSON());
      state.folderDiscoverCalls.push({ payload });
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          vendor: "riverside",
          folder: strField(payload, "folder_path", "imports/riverside"),
          people: [
            {
              speaker_label: "Alice",
              audio_paths: ["imports/riverside/Alice_audio.wav"],
              video_paths: ["imports/riverside/Alice_video.mp4"],
              chapter_groups: [
                {
                  group_key: "single:Alice_video.mp4",
                  camera_family: "single",
                  file_paths: ["imports/riverside/Alice_video.mp4"],
                  file_sizes: [1024],
                },
              ],
              suggested_track_id: "guest",
            },
            {
              speaker_label: "Bob",
              audio_paths: ["imports/riverside/Bob_audio.wav"],
              video_paths: [],
              chapter_groups: [],
              suggested_track_id: null,
            },
          ],
          unmatched_paths: [],
          scanned_files: 3,
          truncated: false,
        } satisfies VideoFolderDiscoveryResponse),
      });
      return;
    }

    if (
      method === "POST" &&
      pathname.startsWith("/api/video/cameras/") &&
      pathname.endsWith("/auto-reframe")
    ) {
      const encodedId = pathname.slice(
        "/api/video/cameras/".length,
        -"/auto-reframe".length,
      );
      const cameraId = decodeURIComponent(encodedId) || "cam-a";
      const payload = parseJsonBody(request.postDataJSON());
      state.autoReframeCalls.push({ cameraId, payload });
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          camera_id: cameraId,
          aspect: strField(payload, "aspect", "9:16"),
          cx: 0.42,
          cy: 0.31,
          zoom: 1.35,
          source: "face_detection",
          pixel_crop: { x: 420, y: 0, width: 608, height: 1080 },
          sampled_frames: 24,
          face_frames: 22,
          face_count_median: 1,
          split_recommended: false,
          outlier_count: 0,
          confidence: 0.94,
        }),
      });
      return;
    }

    if (
      method === "GET" &&
      pathname.startsWith("/api/video/cameras/") &&
      pathname.endsWith("/segments/continuity")
    ) {
      const encodedId = pathname.slice(
        "/api/video/cameras/".length,
        -"/segments/continuity".length,
      );
      const cameraId = decodeURIComponent(encodedId) || "cam-a";
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          visible: true,
          take_id: "take-1",
          camera_id: cameraId,
          spans: [
            {
              segment_index: 0,
              media_id: "seg-m-0",
              rung_id: "1080p30",
              width: 1920,
              height: 1080,
              fps: 30,
              timeline_start_sec: 0,
              timeline_end_sec: 300,
              is_rung_transition: false,
              gap_before_sec: 0,
            },
          ],
          rung_sequence: ["1080p30"],
          rung_transition_count: 0,
          missing_segment_indices: [],
          has_gaps: false,
          total_playable_duration_sec: 300,
          remux_required: false,
        }),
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

    if (pathname.startsWith("/api/video/prepare")) {
      if (pathname.endsWith("/cancel")) {
        state.prepareState = "cancelled";
      } else if (method === "POST") {
        const payload = parseJsonBody(request.postDataJSON());
        state.prepareCalls.push({ payload });
        if (payload.retry === true) state.prepareState = "building";
      }
      const total = 12;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          cameras: [
            {
              quick_fp: "fp-cam-a",
              state: state.prepareState,
              done: state.prepareState === "ready" ? total : 3,
              total,
              failed: 0,
              error_code: null,
            },
          ],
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
          asset_key: `stills/${quickFp}/0000.jpg`,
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
          overlays_digest: `digest-${state.overlayCommandCalls.length}`,
        }),
      });
      return;
    }

    if (pathname === "/api/video/captions/cues") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          cues: [
            { start_sec: 0, end_sec: 120, lines: ["Welcome"], margin_v: 0 },
          ],
        }),
      });
      return;
    }

    // Overlays and captions come as pictures of the whole frame.
    if (pathname.endsWith("/picture")) {
      await route.fulfill({
        status: 200,
        contentType: "image/png",
        body: TINY_PNG,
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

    if (method === "POST" && pathname === "/api/video/export/render") {
      const payload = parseJsonBody(request.postDataJSON());
      state.exportRenderCalls.push({ payload });
      await fulfillVideoRenderJob(page, route, {
        preset_id: strField(payload, "preset_id", "youtube_1080p"),
        output_relpath: "export/youtube_1080p.mp4",
        total_chunks: 2,
        cache_hits: 1,
        chunks_rendered: 1,
        encoder_tier: "openh264",
        encoder_used: "libopenh264",
        plan_digest: "plan-digest-sha256",
        bytes_written: 102_400,
        duration_sec: 120.5,
        master_audio_muxed: true,
        warnings: [],
      });
      return;
    }

    if (
      method === "POST" &&
      pathname === "/api/video/export/social-clip/render"
    ) {
      const payload = parseJsonBody(request.postDataJSON());
      state.socialClipRenderCalls.push({ payload });
      const clipId = strField(payload, "clip_id", "clip-1");
      await fulfillVideoRenderJob(page, route, {
        clip_id: clipId,
        preset_id: strField(payload, "preset_id", "social_vertical"),
        video_relpath: `export/clips/${clipId}.mp4`,
        sidecar_relpath:
          payload.write_sidecar === false
            ? null
            : `export/clips/${clipId}.json`,
        captions_burned_in: Boolean(payload.burn_captions),
        encoder_used: "libopenh264",
        plan_digest: "clip-digest-sha256",
        bytes_written: 32_768,
        duration_sec: 30,
        master_audio_muxed: true,
        warnings: [],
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
