import fs from "node:fs";
import path from "node:path";
import type { Page, Route } from "@playwright/test";
import { repoRoot } from "../e2e/env";
import type { ProgramView } from "../src/types/project.generated";

export const CAMERA_COUNT = 9;
const PIECE_BOUNDARY_SEC = 2;

const TINY_PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=",
  "base64",
);
const SEGMENT_MP4 = fs.readFileSync(
  path.join(repoRoot, "tests/fixtures/video_segments/plain_2s.mp4"),
);

function makeCamera(num: number) {
  const id = `cam-${num}`;
  return {
    camera_id: id,
    label: `Camera ${num}`,
    follows_track_id: num <= 2 ? `track-${num - 1}` : "",
    wide: num === CAMERA_COUNT,
    media: [
      {
        media_id: `media-${num}`,
        source_id: `src-${num}`,
        kind: "video",
        label: `Angle ${num}`,
        display_path: `cameras/${id}.mp4`,
        storage_mode: "linked",
        quick_fp: `fp-cam-${num}`,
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
            id: `sync-${num}`,
            lead_source_id: "host-mic",
            offset_sec: 0,
            drift_ppm: 0,
            lip_offset_ms: 0,
            method: "waveform",
            confidence: 0.96,
            confirmed: true,
            synced: true,
          },
        ],
      },
    ],
  };
}

const NINE_CAMERAS = Array.from({ length: CAMERA_COUNT }, (_, idx) =>
  makeCamera(idx + 1),
);

export function buildGridProgram(shotCountCameras: number): ProgramView {
  const ids = NINE_CAMERAS.slice(0, shotCountCameras).map(
    (cam) => cam.camera_id,
  );
  return {
    mode: "auto",
    director: {},
    switch_count: 1,
    summary: `${NINE_CAMERAS.length} cameras · 1 shot`,
    cameras: NINE_CAMERAS.map((cam) => ({
      id: cam.camera_id,
      label: cam.label,
      follows_track_id: cam.follows_track_id,
      wide: cam.wide,
      synced: true,
      media_ids: cam.media.map((m) => m.media_id),
      synced_media_ids: cam.media.map((m) => m.media_id),
      proposed_starts: {},
      framing: [],
    })),
    shots: [
      {
        id: "shot-grid",
        start: 0,
        end: 120,
        cam: ids[0] ?? "cam-1",
        also: ids.slice(1),
        layout: shotCountCameras,
        source: "auto",
        reviewed: false,
        reason: "active_speaker",
        locked_by: null,
        held_by_comment: null,
        framing: [],
      },
    ],
    overlays: [],
    unreviewed_ids: ["shot-grid"],
    captions: { enabled: false, style_id: "default", max_lines: 2 },
    colors: { text: "#FFFFFF", box: "#0F172A", highlight: "#FFD400" },
    font: "inter",
    outputs: [],
  };
}

function makeSegmentedManifest(quickFp: string) {
  const spans: readonly [number, number][] = [
    [0, PIECE_BOUNDARY_SEC],
    [PIECE_BOUNDARY_SEC, PIECE_BOUNDARY_SEC * 2],
    [PIECE_BOUNDARY_SEC * 2, 120],
  ];
  const makeSegments = (tier: "540p" | "360p") =>
    spans.map(([start_sec, end_sec], index) => ({
      index,
      start_sec,
      end_sec,
      byte_size: SEGMENT_MP4.length,
      asset_key: `proxies/${quickFp}/${tier}/000${index}.mp4`,
    }));
  return {
    schema_version: 1,
    audience: "host",
    quick_fp: quickFp,
    duration_sec: 120,
    tiers: {
      proxy_540p: makeSegments("540p"),
      proxy_360p: makeSegments("360p"),
    },
    sprites: [
      {
        sheet_index: 0,
        byte_size: TINY_PNG.length,
        asset_key: `sprites/${quickFp}/0000.jpg`,
      },
    ],
    stills: [
      {
        pts_ms: 0,
        byte_size: TINY_PNG.length,
        asset_key: `stills/${quickFp}/0000.jpg`,
      },
    ],
    dropped: 0,
  };
}

function fulfillJson(route: Route, data: unknown) {
  return route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify(data),
  });
}

function parseJsonBody(raw: unknown): Record<string, unknown> {
  return typeof raw === "object" && raw !== null && !Array.isArray(raw)
    ? (raw as Record<string, unknown>)
    : {};
}

function patchVideoInEnvelope(
  raw: Record<string, unknown>,
  programVideo: ProgramView | null,
): Record<string, unknown> {
  const next: Record<string, unknown> = { ...raw };
  for (const key of ["project", "patch"] as const) {
    if (typeof raw[key] === "object" && raw[key] !== null) {
      next[key] = { ...parseJsonBody(raw[key]), video: programVideo };
    }
  }
  const delta = parseJsonBody(raw.delta);
  if (Array.isArray(delta.operations)) {
    const ops = delta.operations.filter(
      (op) => String(parseJsonBody(op).section) !== "video",
    );
    ops.push({
      type: "replace",
      section: "video",
      parent: null,
      value: programVideo,
    });
    next.delta = { ...delta, operations: ops };
  }
  return next;
}

export type NineCameraStub = {
  readonly assetRequests: string[];
};

export async function stubNineCameraVideoStudio(
  page: Page,
  programVideo: ProgramView | null,
): Promise<NineCameraStub> {
  const stub: NineCameraStub = { assetRequests: [] };

  await page.route(
    (url) => url.pathname === "/api/bootstrap/status",
    async (route) => {
      try {
        const response = await route.fetch();
        const raw = parseJsonBody(await response.json());
        const host = parseJsonBody(raw.host);
        await route.fulfill({
          response,
          contentType: "application/json",
          body: JSON.stringify({ ...raw, host: { ...host, video: true } }),
        });
      } catch {
        await route.abort().catch(() => undefined);
      }
    },
  );

  if (programVideo !== null) {
    await page.route(
      (url) => url.pathname === "/api/document/state",
      async (route) => {
        try {
          const response = await route.fetch();
          const raw = parseJsonBody(await response.json());
          await route.fulfill({
            response,
            contentType: "application/json",
            body: JSON.stringify(patchVideoInEnvelope(raw, programVideo)),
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
          ws.send(
            JSON.stringify({
              ...frame,
              snapshot: patchVideoInEnvelope(raw, programVideo),
            }),
          );
        });
      },
    );
  }

  await page.route("**/api/video/**", async (route) => {
    const url = new URL(route.request().url());
    const { pathname } = url;

    if (pathname === "/api/video/cameras") {
      return fulfillJson(route, { visible: true, cameras: NINE_CAMERAS });
    }

    if (pathname === "/api/video/timeline") {
      return fulfillJson(route, {
        visible: true,
        cameras: NINE_CAMERAS.map((cam) => ({
          camera_id: cam.camera_id,
          synced: true,
          files: [cam.media[0]!.quick_fp],
          spans: [[0, 120, 0, 0, 1]],
        })),
        picture: programVideo
          ? programVideo.shots.map((shot) => [
              shot.start,
              shot.end,
              shot.cam,
              shot.also,
            ])
          : [],
      });
    }

    if (pathname.startsWith("/api/video/manifest/")) {
      const quickFp =
        decodeURIComponent(pathname.slice("/api/video/manifest/".length)) ||
        "fp-cam-1";
      return fulfillJson(route, makeSegmentedManifest(quickFp));
    }

    if (pathname.startsWith("/api/video/prepare")) {
      return fulfillJson(route, {
        cameras: NINE_CAMERAS.map((cam) => ({
          quick_fp: cam.media[0]!.quick_fp,
          state: "ready",
          done: 6,
          total: 6,
          failed: 0,
          error_code: null,
        })),
      });
    }

    if (pathname.startsWith("/api/video/still/")) {
      const quickFp =
        decodeURIComponent(pathname.slice("/api/video/still/".length)) ||
        "fp-cam-1";
      return fulfillJson(route, {
        quick_fp: quickFp,
        asset_key: `stills/${quickFp}/0000.jpg`,
        pts_ms: 0,
        byte_size: TINY_PNG.length,
        cached: true,
        within_budget: true,
      });
    }

    if (pathname.startsWith("/api/video/assets/")) {
      stub.assetRequests.push(pathname);
      if (pathname.endsWith(".mp4")) {
        const range = route.request().headers()["range"];
        if (range) {
          const match = /^bytes=(\d+)-(\d*)$/.exec(range);
          const start = match ? Number(match[1]) : 0;
          const end =
            match && match[2]
              ? Math.min(SEGMENT_MP4.length - 1, Number(match[2]))
              : SEGMENT_MP4.length - 1;
          const slice = SEGMENT_MP4.subarray(start, end + 1);
          return route.fulfill({
            status: 206,
            headers: {
              "Accept-Ranges": "bytes",
              "Content-Range": `bytes ${start}-${end}/${SEGMENT_MP4.length}`,
              "Content-Length": String(slice.length),
              "Content-Type": "video/mp4",
            },
            body: slice,
          });
        }
        return route.fulfill({
          status: 200,
          headers: {
            "Accept-Ranges": "bytes",
            "Content-Length": String(SEGMENT_MP4.length),
            "Content-Type": "video/mp4",
          },
          body: SEGMENT_MP4,
        });
      }
      return route.fulfill({
        status: 200,
        contentType: "image/png",
        body: TINY_PNG,
      });
    }

    if (pathname === "/api/video/overlays") {
      return fulfillJson(route, {
        visible: true,
        overlays: [],
        total_count: 0,
        counts_by_kind: { lower_third: 0, broll: 0, still: 0 },
        aspect: "16:9",
        width: 1920,
        height: 1080,
        overlays_digest: "empty",
      });
    }

    return fulfillJson(route, { visible: false });
  });

  return stub;
}
