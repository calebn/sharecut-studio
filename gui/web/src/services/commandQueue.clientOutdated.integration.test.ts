import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { applyDocumentSnapshot } from "../document/applyDocumentUpdate";
import {
  documentAuthority,
  resetDocumentAuthority,
} from "../document/authorityState";
import { hasDocumentDrafts } from "../document/pendingDrafts";
import { useDawStore } from "../state/dawStore";
import { commandLocks } from "../test/commandLocks";
import { minimalProject } from "../test/fixtures";
import type { ProjectView } from "../types/project";
import { submitQueuedDocumentCommand } from "./commandQueue";
import type {
  OfflineConflict,
  QueuedCommand,
} from "./offlineQueue/offlineStore";

const {
  queues,
  conflicts,
  load,
  remove,
  enqueue,
  settle,
  requestHostDrainLazy,
  requestGuestDrainLazy,
} = vi.hoisted(() => {
  const queues = new Map<string, QueuedCommand[]>();
  const conflicts = new Map<string, OfflineConflict[]>();
  const load = async (key: string) => [...(queues.get(key) ?? [])];
  const remove = async (key: string, id: string) => {
    queues.set(
      key,
      (queues.get(key) ?? []).filter((row) => row.command_id !== id),
    );
  };
  const enqueue = async (key: string, command: QueuedCommand) => {
    const existing = queues.get(key) ?? [];
    const hadPredecessor = existing.some(
      (row) => row.command_id !== command.command_id,
    );
    queues.set(key, [
      ...existing.filter((row) => row.command_id !== command.command_id),
      command,
    ]);
    return { persisted: true, hadPredecessor };
  };
  const settle = async (
    key: string,
    id: string,
    outcome: OfflineConflict | null,
    removeFromQueue: boolean,
  ) => {
    if (removeFromQueue) await remove(key, id);
    if (outcome)
      conflicts.set(key, [
        ...(conflicts.get(key) ?? []).filter(
          (row) => row.command.command_id !== id,
        ),
        outcome,
      ]);
    else
      conflicts.set(
        key,
        (conflicts.get(key) ?? []).filter(
          (row) => row.command.command_id !== id,
        ),
      );
  };
  return {
    queues,
    conflicts,
    load,
    remove,
    enqueue,
    settle,
    requestHostDrainLazy: vi.fn(),
    requestGuestDrainLazy: vi.fn(),
  };
});

vi.mock("./offlineQueue/offlineStore", () => ({
  loadHostCommandQueue: load,
  loadCommandQueue: load,
  enqueueHostCommand: enqueue,
  enqueueCommand: enqueue,
  removeHostQueuedCommand: remove,
  removeQueuedCommand: remove,
  removeHostQueuedCommands: vi.fn(async (key: string, ids: string[]) => {
    queues.set(
      key,
      (queues.get(key) ?? []).filter((row) => !ids.includes(row.command_id)),
    );
  }),
  removeQueuedCommands: vi.fn(async (key: string, ids: string[]) => {
    queues.set(
      key,
      (queues.get(key) ?? []).filter((row) => !ids.includes(row.command_id)),
    );
  }),
  settleHostCommandOutcome: settle,
  settleGuestCommandOutcome: settle,
  removeHostConflictsWhere: vi.fn(async () => {}),
  removeConflictsWhere: vi.fn(async () => {}),
}));
vi.mock("./offlineQueue/requestDrainLazy", () => ({
  requestHostDrainLazy,
  requestGuestDrainLazy,
}));

const F0 = { mtime_ns: 1000, size: 100 };
const F_EXT = { mtime_ns: 2000, size: 110 };
const F1 = { mtime_ns: 3000, size: 120 };
const F2 = { mtime_ns: 4000, size: 130 };

function makeProject(
  path: string,
  opts?: { name?: string; fader_db?: number; muted?: boolean },
): ProjectView {
  const base = minimalProject({ project_path: path });
  return {
    ...base,
    meta: { ...base.meta, name: opts?.name ?? "Original" },
    tracks: [
      {
        id: "host",
        label: "Host",
        role: "dialogue",
        speaker: "Host",
        gain_db: 0,
        fader_db: opts?.fader_db ?? 0,
        muted: opts?.muted ?? false,
        duration_sec: 60,
        fx_count: 0,
        stem_is_fresh: true,
        has_source_audio: true,
        transcribed: false,
      },
    ],
  };
}

function outdatedResponse() {
  return new Response(
    JSON.stringify({
      detail: {
        detail: "The project changed on disk since your view loaded.",
        conflict: true,
        code: "client_outdated",
      },
    }),
    {
      status: 409,
      headers: {
        "Content-Type": "application/json",
        "X-Sharecut-Error-Code": "client_outdated",
      },
    },
  );
}

function jsonResponse(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function parseJsonBody(init?: RequestInit): Record<string, unknown> {
  if (typeof init?.body !== "string") {
    throw new Error("Expected a JSON command body string");
  }
  return JSON.parse(init.body) as Record<string, unknown>;
}

describe.each(["host", "guest"] as const)(
  "expected_file and 409 client_outdated (%s)",
  (side) => {
    const host = side === "host";
    const key = host ? "/projects/outdated.episode.sharecut" : "tok-outdated";
    const path = host ? key : `share:${key}`;
    const drainMock = host ? requestHostDrainLazy : requestGuestDrainLazy;

    beforeEach(() => {
      queues.clear();
      conflicts.clear();
      requestHostDrainLazy.mockReset();
      requestGuestDrainLazy.mockReset();
      sessionStorage.clear();
      Object.defineProperty(navigator, "locks", {
        configurable: true,
        value: commandLocks(),
      });
      Object.defineProperty(navigator, "onLine", {
        configurable: true,
        value: true,
      });
      resetDocumentAuthority(path);
      useDawStore.setState({
        projectPath: path,
        project: null,
        guestMode: host ? null : "edit",
      });
      applyDocumentSnapshot({
        server_seq: 1,
        state_token: "a".repeat(64),
        file: F0,
        project: makeProject(path, { name: "Initial" }),
      });
    });

    afterEach(() => {
      vi.unstubAllGlobals();
      resetDocumentAuthority();
    });

    it("attaches fresh expected_file at POST time (not in IndexedDB) and pipelined Command 2 sends Command 1's updated file", async () => {
      const posted: Array<Record<string, unknown>> = [];
      let releaseFirst!: () => void;
      const firstInFlight = new Promise<void>((resolve) => {
        releaseFirst = resolve;
      });
      let postCount = 0;

      vi.stubGlobal(
        "fetch",
        vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
          const body = parseJsonBody(init);
          posted.push(body);
          postCount += 1;
          if (postCount === 1) {
            await firstInFlight;
            return jsonResponse({
              ok: true,
              type: "Applied",
              command: { command_id: body.command_id, type: body.type },
              server_seq: 2,
              snapshot: {
                server_seq: 2,
                state_token: "b".repeat(64),
                file_before: F0,
                file: F1,
                project: makeProject(path, { fader_db: -3 }),
              },
            });
          }
          return jsonResponse({
            ok: true,
            type: "Applied",
            command: { command_id: body.command_id, type: body.type },
            server_seq: 3,
            snapshot: {
              server_seq: 3,
              state_token: "c".repeat(64),
              file_before: F1,
              file: F2,
              project: makeProject(path, { fader_db: -3, muted: true }),
            },
          });
        }),
      );

      const first = submitQueuedDocumentCommand(path, "SetTrackFader", {
        track_id: "host",
        fader_db: -3,
      });
      const second = submitQueuedDocumentCommand(path, "SetTrackMute", {
        track_id: "host",
        muted: true,
      });

      await vi.waitFor(() => expect(posted).toHaveLength(1));
      // IndexedDB queued rows must never store expected_file.
      for (const row of queues.get(key) ?? []) {
        expect("expected_file" in row).toBe(false);
      }

      releaseFirst();
      await Promise.all([first, second]);

      expect(posted).toHaveLength(2);
      expect(posted[0]?.expected_file).toEqual(F0);
      expect(posted[1]?.expected_file).toEqual(F1);
      expect(documentAuthority.file).toEqual(F2);
    });

    it("reloads authority on 409 client_outdated while keeping BOTH queued commands and pendingDrafts alive, then lands both", async () => {
      const posted: Array<Record<string, unknown>> = [];
      let stateFetches = 0;
      let releaseFirstPost!: () => void;
      const firstPostGate = new Promise<void>((resolve) => {
        releaseFirstPost = resolve;
      });
      const captured: { overlaid: ProjectView | null } = { overlaid: null };

      vi.stubGlobal(
        "fetch",
        vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
          if (init?.method !== "POST") {
            stateFetches += 1;
            return jsonResponse({
              server_seq: 1,
              state_token: "e".repeat(64),
              file: F_EXT,
              project: makeProject(path, { name: "External Update" }),
            });
          }
          const body = parseJsonBody(init);
          posted.push(body);
          if (posted.length === 1) {
            await firstPostGate;
            return outdatedResponse();
          }
          if (posted.length === 2) {
            // Right after reload and before Command 1 lands, BOTH drafts must
            // still be overlaid on top of the freshly reloaded external project!
            captured.overlaid = useDawStore.getState().project;
            expect(queues.get(key)?.length).toBe(2);
            return jsonResponse({
              ok: true,
              type: "Applied",
              command: { command_id: body.command_id, type: body.type },
              server_seq: 2,
              snapshot: {
                server_seq: 2,
                state_token: "1".repeat(64),
                file_before: F_EXT,
                file: F1,
                project: makeProject(path, {
                  name: "External Update",
                  fader_db: -6,
                }),
              },
            });
          }
          return jsonResponse({
            ok: true,
            type: "Applied",
            command: { command_id: body.command_id, type: body.type },
            server_seq: 3,
            snapshot: {
              server_seq: 3,
              state_token: "2".repeat(64),
              file_before: F1,
              file: F2,
              project: makeProject(path, {
                name: "External Update",
                fader_db: -6,
                muted: true,
              }),
            },
          });
        }),
      );

      const first = submitQueuedDocumentCommand(path, "SetTrackFader", {
        track_id: "host",
        fader_db: -6,
      });
      const second = submitQueuedDocumentCommand(path, "SetTrackMute", {
        track_id: "host",
        muted: true,
      });

      await vi.waitFor(() => expect(posted).toHaveLength(1));
      await vi.waitFor(() => expect(queues.get(key)?.length).toBe(2));
      releaseFirstPost();

      await Promise.all([first, second]);

      expect(stateFetches).toBe(1);
      expect(posted).toHaveLength(3);
      expect(posted[0]?.expected_file).toEqual(F0);
      expect(posted[1]?.expected_file).toEqual(F_EXT);
      expect(posted[1]?.command_id).toBe(posted[0]?.command_id);
      expect(posted[2]?.expected_file).toEqual(F1);

      // During reload before C1 landed, the external rename AND both local drafts were visible.
      expect(captured.overlaid?.meta.name).toBe("External Update");
      expect(captured.overlaid?.tracks[0]?.fader_db).toBe(-6);
      expect(captured.overlaid?.tracks[0]?.muted).toBe(true);

      // After both land, queue is empty, conflicts are empty, and final state has all three changes.
      expect(queues.get(key) ?? []).toEqual([]);
      expect(conflicts.get(key) ?? []).toEqual([]);
      expect(useDawStore.getState().project?.meta.name).toBe("External Update");
      expect(useDawStore.getState().project?.tracks[0]?.fader_db).toBe(-6);
      expect(useDawStore.getState().project?.tracks[0]?.muted).toBe(true);
      expect(documentAuthority.file).toEqual(F2);
      expect(hasDocumentDrafts()).toBe(false);
    });

    it("stops after 1 inline retry on repeated 409 client_outdated, keeping command queued and draft intact", async () => {
      const posted: Array<Record<string, unknown>> = [];
      let stateFetches = 0;

      vi.stubGlobal(
        "fetch",
        vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
          if (init?.method !== "POST") {
            stateFetches += 1;
            return jsonResponse({
              server_seq: 1,
              state_token: "e".repeat(64),
              file: F_EXT,
              project: makeProject(path, { name: "External Moving" }),
            });
          }
          posted.push(parseJsonBody(init));
          return outdatedResponse();
        }),
      );

      const result = await submitQueuedDocumentCommand(path, "SetTrackFader", {
        track_id: "host",
        fader_db: -9,
      });

      expect(result.queued).toBe(true);
      expect(stateFetches).toBe(1);
      expect(posted).toHaveLength(2);
      expect(posted[0]?.expected_file).toEqual(F0);
      expect(posted[1]?.expected_file).toEqual(F_EXT);
      expect(queues.get(key)).toHaveLength(1);
      expect(conflicts.get(key) ?? []).toEqual([]);
      expect(drainMock).toHaveBeenCalledTimes(1);
      expect(hasDocumentDrafts()).toBe(true);
      expect(useDawStore.getState().project?.meta.name).toBe("External Moving");
      expect(useDawStore.getState().project?.tracks[0]?.fader_db).toBe(-9);
    });
  },
);
