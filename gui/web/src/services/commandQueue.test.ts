import {
  afterEach,
  beforeEach,
  describe,
  expect,
  expectTypeOf,
  it,
  vi,
} from "vitest";
import { commandLocks } from "../test/commandLocks";
import type { HistoryEntryId } from "../types/project";
import { ApiError } from "../utils/apiError";
import type { DocumentCommandOptions } from "./commandQueue";
import type { QueuedCommand } from "./offlineQueue/offlineStore";

type Admitted<T> = T extends DocumentCommandOptions ? true : false;

it("requires each original identity field for replay while admitting live defaults", () => {
  expectTypeOf<
    [
      Admitted<{}>,
      Admitted<{
        replaying: true;
        client_id: string;
        command_id: string;
        client_seq: number;
      }>,
      Admitted<{ replaying: true; command_id: string; client_seq: number }>,
      Admitted<{ replaying: true; client_id: string; client_seq: number }>,
      Admitted<{ replaying: true; client_id: string; command_id: string }>,
    ]
  >().toEqualTypeOf<[true, true, false, false, false]>();
});

const rows = vi.hoisted(() => [] as QueuedCommand[]);
const applyDocumentResult = vi.hoisted(() => vi.fn());
const refreshDocumentDisplay = vi.hoisted(() => vi.fn());
const postHostDocumentCommand = vi.hoisted(() => vi.fn());
const postGuestDocumentCommand = vi.hoisted(() => vi.fn());
const requestHostDrainLazy = vi.hoisted(() => vi.fn());
const requestGuestDrainLazy = vi.hoisted(() => vi.fn());
const enqueueHostCommand = vi.hoisted(() => vi.fn());
const enqueueCommand = vi.hoisted(() => vi.fn());
const loadHostCommandQueue = vi.hoisted(() => vi.fn());
const loadCommandQueue = vi.hoisted(() => vi.fn());
const removeHostQueuedCommand = vi.hoisted(() => vi.fn());
const removeQueuedCommand = vi.hoisted(() => vi.fn());
const settleHostCommandOutcome = vi.hoisted(() => vi.fn());
const settleGuestCommandOutcome = vi.hoisted(() => vi.fn());

vi.mock("../document/applyDocumentUpdate", () => ({
  applyDocumentResult,
  refreshDocumentDisplay,
}));
vi.mock("../api/documentTransport", () => ({
  postHostDocumentCommand,
  postGuestDocumentCommand,
}));
vi.mock("./offlineQueue/requestDrainLazy", () => ({
  requestHostDrainLazy,
  requestGuestDrainLazy,
}));
vi.mock("./offlineQueue/offlineStore", () => ({
  enqueueHostCommand,
  enqueueCommand,
  loadHostCommandQueue,
  loadCommandQueue,
  removeHostQueuedCommand,
  removeQueuedCommand,
  removeHostQueuedCommands: vi.fn(),
  removeQueuedCommands: vi.fn(),
  settleHostCommandOutcome,
  settleGuestCommandOutcome,
  removeHostConflictsWhere: vi.fn(),
  removeConflictsWhere: vi.fn(),
}));

describe.each(["host", "guest"] as const)(
  "submitLiveHistoryCommand (%s)",
  (side) => {
    const host = side === "host";
    const key = host ? "/tmp/history-unit.json" : "tok-unit";
    const path = host ? key : `share:${key}`;
    const enqueue = host ? enqueueHostCommand : enqueueCommand;
    const load = host ? loadHostCommandQueue : loadCommandQueue;
    const removeOne = host ? removeHostQueuedCommand : removeQueuedCommand;
    const settle = host ? settleHostCommandOutcome : settleGuestCommandOutcome;
    const post = host ? postHostDocumentCommand : postGuestDocumentCommand;
    const drain = host ? requestHostDrainLazy : requestGuestDrainLazy;

    beforeEach(() => {
      rows.length = 0;
      Object.defineProperty(navigator, "locks", {
        configurable: true,
        value: commandLocks(),
      });
      Object.defineProperty(navigator, "onLine", {
        configurable: true,
        value: true,
      });
      sessionStorage.clear();
      vi.resetModules();
      vi.clearAllMocks();

      const add = async (_k: string, cmd: QueuedCommand) => {
        const hadPredecessor = rows.length > 0;
        rows.push(cmd);
        return { persisted: true, hadPredecessor };
      };
      const read = async () => [...rows];
      const drop = async (_k: string, id: string) => {
        const idx = rows.findIndex((item) => item.command_id === id);
        if (idx >= 0) rows.splice(idx, 1);
      };
      const settleImpl = async (
        _k: string,
        id: string,
        _outcome: unknown,
        removeFromQueue: boolean,
      ) => {
        if (removeFromQueue) await drop(_k, id);
      };
      enqueueHostCommand.mockImplementation(add);
      enqueueCommand.mockImplementation(add);
      loadHostCommandQueue.mockImplementation(read);
      loadCommandQueue.mockImplementation(read);
      removeHostQueuedCommand.mockImplementation(drop);
      removeQueuedCommand.mockImplementation(drop);
      settleHostCommandOutcome.mockImplementation(settleImpl);
      settleGuestCommandOutcome.mockImplementation(settleImpl);
    });

    afterEach(() => {
      vi.unstubAllGlobals();
    });

    async function runUndo() {
      const { useDawStore } = await import("../state/dawStore");
      const { minimalProject } = await import("../test/fixtures");
      const authority = await import("../document/authorityState");
      useDawStore.setState({ projectPath: path, project: minimalProject() });
      authority.resetDocumentAuthority(path);
      const { submitLiveHistoryCommand } = await import("./commandQueue");
      return submitLiveHistoryCommand(
        path,
        "UndoHistory",
        {
          expected_head_id: "h1" as HistoryEntryId,
          rerender: false,
        },
        authority.documentScope(),
      );
    }

    it("posts with the side role, settles, applies result, and preserves side cleanup on ok", async () => {
      const replyData = { history_head_id: "h2", server_seq: 5 };
      post.mockResolvedValueOnce({ ok: true, data: replyData });

      await expect(runUndo()).resolves.toEqual(replyData);

      expect(post).toHaveBeenCalledTimes(1);
      expect(post).toHaveBeenCalledWith(
        key,
        expect.objectContaining({
          type: "UndoHistory",
          payload: { expected_head_id: "h1", rerender: false },
          role: host ? "viewer" : "guest",
        }),
      );
      expect(settle).toHaveBeenCalledWith(key, expect.any(String), null, true);
      if (host) {
        expect(removeOne).toHaveBeenCalledWith(key, expect.any(String));
      } else {
        expect(removeOne).not.toHaveBeenCalled();
      }
      expect(applyDocumentResult).toHaveBeenCalledWith(
        replyData,
        expect.objectContaining({ path }),
      );
      expect(rows).toEqual([]);
    });

    it("refuses when an older edit precedes it, requests drain, and removes its reservation", async () => {
      const older: QueuedCommand = {
        command_id: "older-edit",
        client_id: "c1",
        client_seq: 1,
        type: "SetTrackMeta",
        payload: {},
        created_at: 1,
      };
      rows.push(older);

      await expect(runUndo()).rejects.toThrow(
        "Undo and Redo must wait until older edits are sent",
      );

      expect(drain).toHaveBeenCalledWith(key);
      expect(post).not.toHaveBeenCalled();
      expect(removeOne).toHaveBeenCalledWith(key, expect.any(String));
      expect(rows).toEqual([older]);
    });

    it("refuses when local persistence does not keep the history reservation", async () => {
      enqueue.mockResolvedValueOnce({
        persisted: false,
        hadPredecessor: false,
      });

      await expect(runUndo()).rejects.toThrow(
        "Undo and Redo cannot run right now. Reload the project and try again.",
      );

      if (host) expect(load).not.toHaveBeenCalled();
      expect(post).not.toHaveBeenCalled();
      expect(drain).not.toHaveBeenCalled();
      expect(removeOne).toHaveBeenCalledWith(key, expect.any(String));
    });

    it("records an unknown outcome and throws HISTORY_UNKNOWN_REASON on transport failure", async () => {
      post.mockRejectedValueOnce(new TypeError("network down"));

      await expect(runUndo()).rejects.toThrow(
        "Undo or Redo may have been applied. Check History before trying again.",
      );

      expect(settle).toHaveBeenCalledWith(
        key,
        expect.any(String),
        expect.objectContaining({
          kind: "unknown",
          recovery: "inspect-history",
          reason:
            "Undo or Redo may have been applied. Check History before trying again.",
        }),
        true,
      );
      expect(rows).toEqual([]);
    });

    it("handles told, refused, and unavailable server replies", async () => {
      post.mockResolvedValueOnce({
        ok: false,
        status: 409,
        failure: new ApiError("Stale head", "history_stale", 409),
      });
      await expect(runUndo()).rejects.toMatchObject({
        code: "history_stale",
        message: "Stale head",
      });
      expect(settle).toHaveBeenLastCalledWith(
        key,
        expect.any(String),
        null,
        true,
      );

      post.mockResolvedValueOnce({
        ok: false,
        status: 400,
        failure: new ApiError("Cannot undo now", "cannot_undo", 400),
      });
      await expect(runUndo()).rejects.toMatchObject({
        code: "cannot_undo",
        message: "Cannot undo now",
      });
      expect(settle).toHaveBeenLastCalledWith(
        key,
        expect.any(String),
        expect.objectContaining({
          kind: "refused",
          reason: "Cannot undo now",
          recovery: "edit-and-resubmit",
        }),
        true,
      );

      post.mockResolvedValueOnce({
        ok: false,
        status: 404,
        failure: new ApiError("raw /secret/path", "project_not_found", 404),
      });
      await expect(runUndo()).rejects.toThrow();
      const unavailableOutcome = settle.mock.calls.at(-1)?.[2];
      expect(unavailableOutcome).toMatchObject({
        kind: "refused",
        blocksSave: true,
        recovery: "edit-and-resubmit",
      });
      expect(unavailableOutcome.reason).not.toContain("/secret/path");
      expect(rows).toEqual([]);
    });

    it("awaits side.post and resolves with the reply when onDispatched throws", async () => {
      const replyData = { server_seq: 9 };
      post.mockResolvedValueOnce({ ok: true, data: replyData });

      const { useDawStore } = await import("../state/dawStore");
      const { minimalProject } = await import("../test/fixtures");
      useDawStore.setState({ projectPath: path, project: minimalProject() });
      const { submitQueuedDocumentCommand } = await import("./commandQueue");

      await expect(
        submitQueuedDocumentCommand(
          path,
          "TrimClipEdge",
          {
            clip_id: "c1",
            edge: "out",
            source_sec: 4,
            mode: "ripple",
            expected_token: "tok",
          },
          {
            onDispatched: () => {
              throw new Error("redisplay failed");
            },
          },
        ),
      ).resolves.toEqual(replyData);

      expect(post).toHaveBeenCalledTimes(1);
      expect(settle).toHaveBeenCalledWith(key, expect.any(String), null, true);
    });
  },
);
