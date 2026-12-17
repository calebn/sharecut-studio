import { vi } from "vitest";
import type {
  ExportArchiveEntry,
  ExportedFileEntry,
} from "../api/exportedFiles";
import type { DeliverExportStatus } from "../api/exportStatus";
import { READY } from "../stages/deliver/feedFixture";
import type { FeedView } from "../types/feedView";
import type {
  LoudnessId,
  PipelineConfigResponse,
  PipelineJobSnapshot,
} from "../types/pipeline";
import type { HostShareRow } from "../types/shares";
import { at } from "./at";
import { EXPORT_PRESETS } from "./exportPresets";

export const EXPORT_PATH = "/tmp/ep/episode.sharecut";

const EXPORT_CONFIG = {
  config: {
    export: {
      wav: true,
      formats: [{ ext: "mp3", codec: "libmp3lame", bitrate_kbps: 128 }],
    },
    master: { integrated_lufs: -16, true_peak_db: -1.5 },
  },
} as unknown as PipelineConfigResponse;

export const EXPORT_STARTED: PipelineJobSnapshot = {
  id: "x1",
  project_path: EXPORT_PATH,
  from_step: null,
  only_step: null,
  kind: "export",
  status: "running",
  current: 1,
  total: 2,
  message: "Writing deliverables…",
  error: null,
  elapsed_sec: 12,
  steps: [],
};

export function exportEvidence(
  target: LoudnessId | null,
  basis = target ?? "default",
) {
  const lufs = { broadcast: -23, podcast: -16, streaming: -14 };
  return {
    version: 1,
    basis,
    target,
    master_target: {
      integrated_lufs: target === null ? -16 : lufs[target],
      true_peak_db: -1.5,
      lra: 11,
    },
    qc_limits: { lufs_tolerance_lu: 0.5, true_peak_tolerance_db: 0.3 },
    audio_formats: ["wav", "mp3"],
  };
}

export const EXPORT_FINISHED: PipelineJobSnapshot = {
  ...EXPORT_STARTED,
  status: "ok",
  current: 2,
  result: {
    paths: ["/tmp/ep/export/ep.wav", "/tmp/ep/export/ep.mp3"],
    applied_settings: exportEvidence(null),
    master: { measured: { integrated_lufs: -16.1, true_peak_db: -1.6 } },
  },
};

export const BOUNCE_STARTED: PipelineJobSnapshot = {
  ...EXPORT_STARTED,
  id: "b1",
  kind: "bounce",
  message: "Bouncing…",
};

export const BOUNCE_FINISHED: PipelineJobSnapshot = {
  ...BOUNCE_STARTED,
  status: "ok",
  current: 2,
  result: { paths: ["/tmp/ep/export/bounces/ep.wav"] },
};

export const EXPORT_MODEL_NEEDED: PipelineJobSnapshot = {
  ...EXPORT_STARTED,
  status: "error",
  error: "needs RNNoise",
  error_code: "model_needed",
  error_model: {
    id: "rnnoise",
    variant: null,
    label: "Noise reduction (RNNoise)",
    purpose: "noise reduction",
    size: "~0.3 MB",
    sizeBytes: null,
    state: "missing",
  },
} as unknown as PipelineJobSnapshot;

class FakeEventSource {
  static readonly CLOSED = 2;
  static all: FakeEventSource[] = [];
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  readyState = 1;
  url: string;
  constructor(url: string) {
    this.url = url;
    FakeEventSource.all.push(this);
  }
  close() {
    this.readyState = FakeEventSource.CLOSED;
  }
}

type Answer = { status?: number; body?: unknown; code?: string };

export function fakeExportServer() {
  const server = {
    config: EXPORT_CONFIG as unknown,
    configAnswer: null as Answer | null,
    startAnswer: null as Answer | null,
    holdStart: null as Promise<void> | null,
    holdConfig: null as Promise<void> | null,
    cancelAnswer: null as Answer | null,
    started: EXPORT_STARTED,
    settled: null as PipelineJobSnapshot | null,
    configRequests: [] as string[],
    settingsRequests: [] as {
      body: unknown;
      signal: AbortSignal | null | undefined;
    }[],
    readSettings: async (body: { target?: LoudnessId }) =>
      json(null, {
        status: "available",
        settings: exportEvidence(body.target ?? null),
      }),
    exportRequests: [] as { path: string; formats: unknown }[],
    bounceRequests: [] as Record<string, unknown>[],
    bounceAnswer: null as Answer | null,
    cancelRequests: [] as { job_id: string | null }[],
    shares: [] as HostShareRow[],
    files: [] as ExportedFileEntry[],
    archive: null as ExportArchiveEntry | null,
    folder: null as string | null,
    lastExportedAt: null as string | null,
    fileRequests: [] as string[],
    fileAnswer: null as Answer | null,
    holdFiles: null as Promise<void> | null,
    revealRequests: [] as { path: string; id: string }[],
    revealAnswer: null as Answer | null,
    holdReveal: null as Promise<void> | null,
    feed: READY as FeedView,
    shareListRequests: 0,
    shareRequests: [] as Record<string, unknown>[],
    shareAnswer: null as Answer | null,
    /** Warnings the created link carries, as the server reports them. */
    shareWarnings: undefined as HostShareRow["warnings"],
    revokeRequests: [] as string[],
    /** The body of every revoke, in order: `restorable` rides here. */
    revokeBodies: [] as Record<string, unknown>[],
    /** The undo window a restorable revoke answers, in ms. */
    restoreMs: 10_000,
    /** Tokens and room ids a restore was asked for, in order. */
    restoreRequests: [] as string[],
    restoreAnswer: null as Answer | null,
    listenUpdateRequests: [] as string[],
    listenUpdateAnswer: null as Answer | null,
    listenUndoRequests: [] as string[],
    listenUndoAnswer: null as Answer | null,
    exportStatus: {
      exporting: false,
      marker_only_exporting: false,
      currency: "current",
      export_id: "exp-1",
      finished_at: "10:40",
      applied_settings: null,
      configured_settings: null,
      configured_unavailable_code: null,
      master_qc: null,
    } as DeliverExportStatus,
    settle(job: PipelineJobSnapshot) {
      server.settled = job;
      for (const source of FakeEventSource.all) {
        if (source.readyState !== FakeEventSource.CLOSED) {
          source.onmessage?.({ data: JSON.stringify({ job }) } as MessageEvent);
        }
      }
    },
    reopen() {
      server.settled = null;
    },
    watchers: () =>
      FakeEventSource.all.filter((s) => s.readyState !== FakeEventSource.CLOSED)
        .length,
  };
  FakeEventSource.all = [];
  const json = (answer: Answer | null, fallback: unknown) =>
    new Response(JSON.stringify(answer?.body ?? fallback), {
      status: answer?.status ?? 200,
      headers: {
        "Content-Type": "application/json",
        ...(answer?.code ? { "X-Sharecut-Error-Code": answer.code } : {}),
      },
    });
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url =
        typeof input === "string"
          ? input
          : input instanceof URL
            ? input.href
            : input.url;
      const body =
        typeof init?.body === "string" ? JSON.parse(init.body) : null;
      if (url.includes("/api/shares")) {
        const method = init?.method ?? "GET";
        const listenOp =
          /\/api\/shares\/([^/]+)\/(listen-update|listen-undo)/.exec(url);
        if (listenOp) {
          const token = decodeURIComponent(at(listenOp, 1));
          const op = at(listenOp, 2);
          if (op === "listen-update") {
            server.listenUpdateRequests.push(token);
            if (server.listenUpdateAnswer)
              return json(server.listenUpdateAnswer, {});
            const prevRow = server.shares.find((row) => row.token === token);
            const prevVid = prevRow?.review_version_id ?? "v1";
            const nextVid = `v-${server.listenUpdateRequests.length + 1}`;
            const updated: HostShareRow = {
              ...(prevRow ?? {
                token,
                url: `http://127.0.0.1:8765/r/${token}`,
                kind: "review",
                docs_role: "viewer",
                mcp_url: null,
                usable: true,
                invite_closed: null,
              }),
              follow_latest: false,
              deliver_listen: true,
              tracked: true,
              older: false,
              review_version_id: nextVid,
              review_version_label: "11:05",
            };
            server.shares = server.shares.map((r) =>
              r.token === token ? updated : r,
            );
            return json(null, {
              share: updated,
              previous_version_id: prevVid,
              review_version_id: nextVid,
              restorable_until: new Date(
                Date.now() + server.restoreMs,
              ).toISOString(),
              restore_ms: server.restoreMs,
              changed: prevVid !== nextVid,
            });
          }
          server.listenUndoRequests.push(token);
          if (server.listenUndoAnswer) return json(server.listenUndoAnswer, {});
          const curRow = server.shares.find((row) => row.token === token);
          const restored: HostShareRow = {
            ...(curRow ?? {
              token,
              url: `http://127.0.0.1:8765/r/${token}`,
              kind: "review",
              docs_role: "viewer",
              mcp_url: null,
              usable: true,
              invite_closed: null,
            }),
            older: true,
            review_version_id: "v1",
            review_version_label: "10:40",
          };
          server.shares = server.shares.map((r) =>
            r.token === token ? restored : r,
          );
          return json(null, {
            restored: true,
            token,
            review_version_id: "v1",
            share: restored,
          });
        }
        const target =
          /\/api\/shares\/(?:(rooms)\/)?([^/]+)\/(revoke|restore)/.exec(url);
        if (target) {
          const [, rooms, , action] = target;
          const id = decodeURIComponent(at(target, 2));
          const matches = (row: HostShareRow) =>
            rooms ? row.session_id === id : row.token === id;
          if (action === "restore") {
            server.restoreRequests.push(id);
            if (server.restoreAnswer) return json(server.restoreAnswer, {});
            server.shares = server.shares.map((row) =>
              matches(row) ? { ...row, usable: true, revoked: false } : row,
            );
            return json(null, rooms ? { session_id: id } : { token: id });
          }
          server.revokeRequests.push(id);
          server.revokeBodies.push(body);
          server.shares = server.shares.map((row) =>
            matches(row) ? { ...row, usable: false, revoked: true } : row,
          );
          const window = body?.restorable
            ? {
                restorable_until: new Date(
                  Date.now() + server.restoreMs,
                ).toISOString(),
                restore_ms: server.restoreMs,
              }
            : {};
          return json(
            null,
            rooms
              ? { session_id: id, revoked: [], ...window }
              : { revoked: true, token: id, ...window },
          );
        }
        if (method === "POST") {
          server.shareRequests.push(body);
          if (server.shareAnswer) return json(server.shareAnswer, {});
          const token = `made-link-${server.shareRequests.length}`;
          const isListen = Boolean(body?.listen);
          const row: HostShareRow = {
            token,
            url: `http://127.0.0.1:8765/r/${token}`,
            kind: "review",
            docs_role: isListen ? "viewer" : (body?.role ?? "commenter"),
            mcp_url:
              !isListen && body?.with_mcp
                ? `http://127.0.0.1:8765/mcp/${token}/mcp`
                : null,
            usable: true,
            invite_closed: null,
            review_version_id: isListen ? "v1" : undefined,
            review_version_label: isListen ? "10:40" : "Share mix",
            follow_latest: isListen ? false : !body?.freeze,
            ...(isListen
              ? { deliver_listen: true, tracked: true, older: false }
              : {}),
            ...(server.shareWarnings ? { warnings: server.shareWarnings } : {}),
          };
          server.shares = [...server.shares, row];
          return json(null, { share: row });
        }
        server.shareListRequests += 1;
        return json(null, {
          shares: server.shares,
          public_origin: "http://127.0.0.1:8765",
        });
      }
      if (url.includes("/api/pipeline/config")) {
        server.configRequests.push(
          decodeURIComponent(url.split("path=")[1] ?? ""),
        );
        await server.holdConfig;
        return json(server.configAnswer, {
          export_presets: EXPORT_PRESETS,
          ...(server.config as object),
        });
      }
      if (url.includes("/api/export/files/reveal")) {
        server.revealRequests.push(body);
        await server.holdReveal;
        return json(server.revealAnswer, { revealed: true });
      }
      if (url.includes("/api/export/files")) {
        server.fileRequests.push(
          decodeURIComponent(url.split("path=")[1] ?? "").split("&")[0] ?? "",
        );
        await server.holdFiles;
        return json(server.fileAnswer, {
          files: server.files,
          archive: server.archive,
          folder: server.folder,
          last_exported_at: server.lastExportedAt,
        });
      }
      if (
        new URL(url, window.location.origin).pathname ===
        "/api/export/deliverables/status"
      ) {
        return json(null, server.exportStatus);
      }
      if (
        new URL(url, window.location.origin).pathname ===
        "/api/export/deliverables/settings"
      ) {
        server.settingsRequests.push({ body, signal: init?.signal });
        return server.readSettings(body);
      }
      if (url.includes("/api/export/deliverables")) {
        server.exportRequests.push(body);
        await server.holdStart;
        return json(server.startAnswer, { job: server.started });
      }
      if (url.includes("/api/export/bounce")) {
        server.bounceRequests.push(body);
        return json(server.bounceAnswer, { job: BOUNCE_STARTED });
      }
      if (url.includes("/api/pipeline/cancel")) {
        server.cancelRequests.push(body);
        return json(server.cancelAnswer, { job: server.started });
      }
      if (url.includes("/api/feed/grounded-copy")) {
        return json(null, {
          show_notes: [],
          clip_copy: [],
          link_callouts_detected: [],
          approved_clips: [],
          notes_pinned: false,
          intro_pinned: false,
        });
      }
      if (url.includes("/api/feed") || url.endsWith("/feed")) {
        return json(null, { view: server.feed, itemXml: "<item/>" });
      }
      if (url.includes("/api/pipeline/status")) {
        return json(null, {
          running: server.settled === null,
          job: server.settled ?? server.started,
          jobs: [],
        });
      }
      return new Response("not found", { status: 404 });
    }),
  );
  return server;
}
