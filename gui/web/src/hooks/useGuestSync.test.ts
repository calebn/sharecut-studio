import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  pollSnapshotAlreadyApplied,
  resetDocumentSeqForTests,
} from "../document/cursor";
import { currentServerClockOffsetMs } from "../presence/clock";
import { useDawStore } from "../state/dawStore";
import { at } from "../test/at";
import { FakeWebSocket } from "../test/fakeWebSocket";
import { minimalProject } from "../test/fixtures";
import type { SessionState } from "../types/session";
import {
  isSharingPausedKey,
  rememberSharingPaused,
} from "../utils/pausedShares";
import { useGuestSync } from "./useGuestSync";

const loadProject = vi.fn();
const loadProjectMeta = vi.fn();
const reportLinkDoubt = vi.fn();

vi.mock("../api", () => ({
  loadProjectMeta: (...args: unknown[]) => loadProjectMeta(...args),
  reportLinkDoubt: (...args: unknown[]) => reportLinkDoubt(...args),
}));

vi.mock("../api/project", () => ({
  loadDocumentState: (...args: unknown[]) => loadProject(...args),
}));

vi.mock("../services/offlineQueue/offlineStore", () => ({
  mergeOfflineSnapshot: vi.fn(async () => undefined),
  loadCommandQueue: vi.fn(async () => []),
}));

vi.mock("../services/offlineQueue/drainOfflineQueue", () => ({
  drainOfflineQueue: vi.fn(async () => undefined),
}));

describe("useGuestSync", () => {
  beforeEach(() => {
    FakeWebSocket.reset();
    resetDocumentSeqForTests();
    loadProject.mockReset();
    loadProjectMeta.mockReset();
    reportLinkDoubt.mockReset();
    loadProjectMeta.mockResolvedValue({ mtime_ns: 1, size: 1, server_seq: 0 });
    loadProject.mockResolvedValue({ server_seq: 0, project: minimalProject() });
    useDawStore.getState().hydrate("share:tok123", minimalProject());
    useDawStore.getState().setActivityJob(null);
    vi.stubGlobal("WebSocket", FakeWebSocket as unknown as typeof WebSocket);
    vi.stubGlobal("window", {
      location: { protocol: "http:", host: "localhost:8765" },
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      setInterval: vi.fn(() => 1),
      clearInterval: vi.fn(),
      setTimeout: vi.fn(() => 1),
      clearTimeout: vi.fn(),
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("connects to the guest daw ws and demuxes session vs document", async () => {
    const apply = vi.fn();
    const setProject = vi.fn();

    renderHook(() => useGuestSync("share:tok123", apply, setProject, true));

    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(at(FakeWebSocket.instances, 0).url).toContain(
      "/api/review/tok123/daw/ws",
    );
    expect(at(FakeWebSocket.instances, 0).url).toContain("client_id=");
    expect(at(FakeWebSocket.instances, 0).url).toContain("name=");

    const sessionSnap = {
      type: "Snapshot",
      plane: "session",
      snapshot: {
        playhead_sec: 1.5,
        server_seq: 2,
        is_playing: true,
      } as SessionState,
    };
    await act(async () => {
      at(FakeWebSocket.instances, 0).emit(sessionSnap);
    });
    expect(apply).toHaveBeenCalledWith(
      expect.objectContaining({ playhead_sec: 1.5 }),
    );
    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        type: "Applied",
        plane: "session",
        prev_seq: 2,
        server_seq: 3,
        command: { type: "SetPlayhead", role: "agent", client_id: "a1" },
        snapshot: {
          server_seq: 3,
          last_command_id: "cmd-3",
          origin: "agent",
          last_role: "agent",
          playhead_sec: 2.5,
        },
      });
    });
    expect(apply).toHaveBeenLastCalledWith(
      expect.objectContaining({ playhead_sec: 2.5, is_playing: true }),
    );

    const nextProject = minimalProject({
      meta: { name: "ep2", workspace_dir: "/tmp/test" },
    });
    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        type: "Applied",
        plane: "document",
        snapshot: {
          server_seq: 5,
          project: nextProject,
        },
      });
    });
    expect(useDawStore.getState().project?.meta.name).toBe("ep2");
  });

  it("uses the newly committed receiver without reconnecting the guest socket", async () => {
    const previous = vi.fn();
    const current = vi.fn();
    const setProject = vi.fn();
    const { rerender } = renderHook(
      ({ apply }) => useGuestSync("share:tok123", apply, setProject),
      { initialProps: { apply: previous } },
    );
    const socket = at(FakeWebSocket.instances, 0);
    const url = socket.url;
    rerender({ apply: current });
    await act(async () => {
      socket.emit({
        type: "Snapshot",
        plane: "session",
        snapshot: { server_seq: 2, playhead_sec: 4.5 },
      });
    });
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(socket.url).toBe(url);
    expect(previous).not.toHaveBeenCalled();
    expect(current).toHaveBeenCalledWith(
      expect.objectContaining({ playhead_sec: 4.5 }),
    );
  });

  it("reconnects once when an Applied delta has a sequence gap", async () => {
    const apply = vi.fn();
    renderHook(() => useGuestSync("share:tok123", apply, vi.fn(), true));
    const socket = at(FakeWebSocket.instances, 0);
    await act(async () => {
      socket.emit({
        type: "Snapshot",
        plane: "session",
        snapshot: {
          playhead_sec: 1,
          is_playing: false,
          server_seq: 1,
          last_command_id: "cmd-1",
          origin: "viewer",
          last_role: "viewer",
        } as SessionState,
      });
    });
    apply.mockClear();
    const gap = {
      type: "Applied",
      plane: "session",
      prev_seq: 2,
      server_seq: 3,
      snapshot: {
        server_seq: 3,
        last_command_id: "cmd-3",
        origin: "agent",
        last_role: "agent",
        playhead_sec: 3,
      },
    };
    await act(async () => {
      socket.deliver(gap);
      socket.deliver(gap);
      const { flushInbound } = await import("../sync/inboundQueue");
      flushInbound();
    });
    expect(socket.closed).toBe(true);
    expect(apply).not.toHaveBeenCalled();
    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it("restores agent authority from the guest hello after a gap reconnect", async () => {
    const retry = vi.mocked(window.setTimeout);
    const apply = vi.fn();
    renderHook(() => useGuestSync("share:tok123", apply, vi.fn(), true));
    const first = at(FakeWebSocket.instances, 0);
    await act(async () => {
      first.emit({
        type: "Snapshot",
        plane: "session",
        snapshot: {
          server_seq: 1,
          last_command_id: "cmd-1",
          origin: "viewer",
          last_role: "viewer",
          playhead_sec: 1,
          is_playing: false,
        },
      });
    });
    apply.mockClear();
    await act(async () => {
      first.emit({
        type: "Applied",
        plane: "session",
        prev_seq: 2,
        server_seq: 3,
        command: {
          role: "agent",
          type: "SetPlayhead",
          client_id: "agent",
          command_id: "agent-cmd",
        },
        snapshot: {
          server_seq: 3,
          last_command_id: "agent-cmd",
          last_client_id: "agent",
          origin: "agent",
          last_role: "agent",
          playhead_sec: 3,
        },
      });
    });
    expect(first.closed).toBe(true);
    const reconnect = retry.mock.calls.find(
      (call) => typeof call[1] === "number" && call[1] >= 250 && call[1] <= 500,
    )?.[0];
    expect(reconnect).toBeTypeOf("function");
    await act(async () => {
      (reconnect as () => void)();
    });
    const second = at(FakeWebSocket.instances, 1);
    expect(second).toBeDefined();
    await act(async () => {
      second.emit({
        type: "Snapshot",
        plane: "session",
        snapshot: {
          server_seq: 3,
          last_command_id: "viewer-cmd",
          last_client_id: "viewer",
          origin: "viewer",
          last_role: "viewer",
          playhead_sec: 3,
          is_playing: false,
        },
      });
    });
    expect(apply).toHaveBeenCalledWith(
      expect.objectContaining({
        server_seq: 3,
        last_command_id: "agent-cmd",
        last_client_id: "agent",
        origin: "agent",
        last_role: "agent",
      }),
    );
  });

  it("applies Presence clients roster", async () => {
    renderHook(() => useGuestSync("share:tok", vi.fn(), vi.fn(), true));
    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        type: "Presence",
        plane: "session",
        clients: [{ client_id: "g1", role: "viewer", label: "Guest" }],
      });
    });
    expect(useDawStore.getState().sessionClients).toEqual({
      g1: { client_id: "g1", role: "viewer", label: "Guest" },
    });
  });

  it("adopts the server session client ID and reconnects with the original connection ID", async () => {
    renderHook(() => useGuestSync("share:tok123", vi.fn(), vi.fn(), true));
    expect(useDawStore.getState().localClientId).toBeNull();
    const url = at(FakeWebSocket.instances, 0).url;
    expect(url).toContain("client_id=");
    expect(url).not.toContain("guest-");
    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        type: "Snapshot",
        plane: "session",
        client_id: "guest-tok123-viewerabc",
        snapshot: { playhead_sec: 0, server_seq: 1 } as SessionState,
      });
    });
    expect(useDawStore.getState().localClientId).toBe("guest-tok123-viewerabc");
    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        type: "Applied",
        plane: "document",
        client_id: "host-tab",
        snapshot: { server_seq: 2, comments: [] },
      });
    });
    expect(useDawStore.getState().localClientId).toBe("guest-tok123-viewerabc");

    act(() => at(FakeWebSocket.instances, 0).close(1006));
    const reconnect = vi
      .mocked(window.setTimeout)
      .mock.calls.find(
        (call) =>
          typeof call[1] === "number" && call[1] >= 250 && call[1] <= 500,
      )?.[0];
    expect(reconnect).toBeTypeOf("function");
    await act(async () => {
      (reconnect as () => void)();
    });
    expect(FakeWebSocket.instances).toHaveLength(2);
    const reconnectUrl = new URL(at(FakeWebSocket.instances, 1).url);
    expect(reconnectUrl.searchParams.get("client_id")).toBe(
      new URL(url).searchParams.get("client_id"),
    );
  });

  it("applies server_time_ns clock offset", async () => {
    renderHook(() => useGuestSync("share:tok", vi.fn(), vi.fn(), true));
    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        type: "Presence",
        server_time_ns: (Date.now() + 200) * 1e6,
        clients: [],
      });
    });
    expect(currentServerClockOffsetMs()).not.toBe(0);
  });

  it("applies an authoritative comment replacement", async () => {
    const apply = vi.fn();
    const setProject = vi.fn();
    const project = minimalProject({
      comments: [{ id: "c1", body: "old" } as never],
    });
    useDawStore.getState().hydrate("share:tok", project);

    renderHook(() => useGuestSync("share:tok", apply, setProject, true));

    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        type: "Applied",
        plane: "document",
        snapshot: {
          server_seq: 1,
          project: minimalProject({
            comments: [{ id: "c2", body: "hi" } as never],
          }),
        },
      });
    });
    expect(useDawStore.getState().project?.comments).toEqual([
      { id: "c2", body: "hi" },
    ]);
  });

  it("ignores older document server_seq", async () => {
    useDawStore.getState().hydrate("share:tok", minimalProject());
    const setProject = vi.fn();
    renderHook(() => useGuestSync("share:tok", vi.fn(), setProject, true));

    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        type: "Applied",
        plane: "document",
        snapshot: {
          server_seq: 5,
          project: minimalProject({
            meta: { name: "a", workspace_dir: "/tmp" },
          }),
        },
      });
      at(FakeWebSocket.instances, 0).emit({
        type: "Applied",
        plane: "document",
        snapshot: {
          server_seq: 3,
          project: minimalProject({
            meta: { name: "b", workspace_dir: "/tmp" },
          }),
        },
      });
    });
    expect(useDawStore.getState().project?.meta.name).toBe("a");
  });

  it("does not apply a fallback poll whose meta seq is behind document seq", async () => {
    let resolveMeta: (value: {
      mtime_ns: number;
      size: number;
      server_seq: number;
    }) => void = () => undefined;
    loadProjectMeta.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveMeta = resolve;
        }),
    );
    renderHook(() => useGuestSync("share:tok123", vi.fn(), vi.fn(), true));
    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        type: "Applied",
        plane: "document",
        snapshot: {
          server_seq: 5,
          project: minimalProject({
            meta: { name: "from-ws", workspace_dir: "/tmp/test" },
          }),
        },
      });
    });
    await act(async () => {
      at(FakeWebSocket.instances, 0).close();
    });
    await act(async () => {
      resolveMeta({ mtime_ns: 1, size: 1, server_seq: 3 });
    });
    expect(loadProject).not.toHaveBeenCalled();
    expect(useDawStore.getState().project?.meta.name).toBe("from-ws");
  });

  it("reports a doubt about the link when the server closes the socket with 4403", async () => {
    renderHook(() => useGuestSync("share:tok123", vi.fn(), vi.fn(), true));
    await act(async () => {
      at(FakeWebSocket.instances, 0).close(4403);
    });
    expect(reportLinkDoubt).toHaveBeenCalledExactlyOnceWith("tok123");
  });

  it.each([1000, 1001, 1006, 1011])(
    "reports nothing when the socket closes with %s",
    async (code) => {
      renderHook(() => useGuestSync("share:tok123", vi.fn(), vi.fn(), true));
      await act(async () => {
        at(FakeWebSocket.instances, 0).close(code);
      });
      expect(reportLinkDoubt).not.toHaveBeenCalled();
    },
  );

  it("does not connect when disabled or non-share path", () => {
    renderHook(() => useGuestSync("/local/path.json", vi.fn(), vi.fn(), false));
    expect(FakeWebSocket.instances).toHaveLength(0);
  });

  it("stores guest progress plane events as the activity job", async () => {
    renderHook(() => useGuestSync("share:tok123", vi.fn(), vi.fn(), true));
    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        type: "progress",
        plane: "progress",
        kind: "update",
        task_id: "guest_render_preview",
        label: "Render preview",
        message: "Mixing stems",
        status: "running",
        elapsed_sec: 2,
      });
    });
    const job = useDawStore.getState().activityJob;
    expect(job?.kind).toBe("agent");
    expect(job?.status).toBe("running");
    expect(job?.message).toBe("Mixing stems");
    expect(job?.project_path).toBe("");
  });

  it("reports whether the guest socket is open", async () => {
    const { result } = renderHook(() =>
      useGuestSync("share:tok123", vi.fn(), vi.fn(), true),
    );
    expect(result.current).toBe(false);
    await act(async () => {
      await Promise.resolve();
    });
    expect(result.current).toBe(true);
    await act(async () => {
      at(FakeWebSocket.instances, 0).close();
    });
    expect(result.current).toBe(false);
  });

  it("reports false when disabled or on a non-share path", () => {
    const { result } = renderHook(() =>
      useGuestSync("/local/path.json", vi.fn(), vi.fn(), false),
    );
    expect(result.current).toBe(false);
  });

  it("notes a document-plane project snapshot's file for the poll skip", async () => {
    renderHook(() => useGuestSync("share:tok123", vi.fn(), vi.fn(), true));
    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        type: "Snapshot",
        plane: "document",
        snapshot: {
          server_seq: 5,
          project: minimalProject(),
          file: { mtime_ns: 42, size: 9 },
        },
      });
    });
    expect(
      pollSnapshotAlreadyApplied({ mtime_ns: 42, size: 9, server_seq: 5 }),
    ).toBe(true);
  });

  it("covers the first handshake with the fallback poll until the socket opens", async () => {
    vi.useFakeTimers();
    FakeWebSocket.autoOpen = false;
    renderHook(() => useGuestSync("share:tok123", vi.fn(), vi.fn(), true));
    expect(loadProjectMeta).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1500);
    expect(loadProjectMeta).toHaveBeenCalledTimes(1);
    await act(async () => {
      at(FakeWebSocket.instances, 0).open();
    });
    await vi.advanceTimersByTimeAsync(3000);
    expect(loadProjectMeta).toHaveBeenCalledTimes(1);
  });

  it("coalesces queued guest Presence frames into the newest roster", async () => {
    renderHook(() => useGuestSync("share:tok123", vi.fn(), vi.fn(), true));
    const sock = at(FakeWebSocket.instances, 0);
    await act(async () => {
      sock.deliver({
        type: "Presence",
        plane: "session",
        clients: [{ client_id: "g1", role: "viewer", label: "Guest" }],
      });
      sock.deliver({
        type: "Presence",
        plane: "session",
        clients: [
          { client_id: "g1", role: "viewer", label: "Guest" },
          { client_id: "g2", role: "viewer", label: "Guest 2" },
        ],
      });
      const { pendingInboundCount, flushInbound } = await import(
        "../sync/inboundQueue"
      );
      expect(pendingInboundCount()).toBe(1);
      flushInbound();
    });
    expect(useDawStore.getState().sessionClients).toEqual({
      g1: { client_id: "g1", role: "viewer", label: "Guest" },
      g2: { client_id: "g2", role: "viewer", label: "Guest 2" },
    });
  });

  it("swallows a failed document resync load instead of rejecting unhandled", async () => {
    const unhandled = vi.fn();
    process.on("unhandledRejection", unhandled);
    try {
      loadProject.mockRejectedValueOnce(new Error("offline"));
      renderHook(() => useGuestSync("share:tok123", vi.fn(), vi.fn(), true));
      await act(async () => {
        at(FakeWebSocket.instances, 0).emit({
          type: "Applied",
          plane: "document",
          server_seq: 2,
          snapshot: { server_seq: 2, resync: true },
        });
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(loadProject).toHaveBeenCalled();
      expect(unhandled).not.toHaveBeenCalled();
    } finally {
      process.off("unhandledRejection", unhandled);
    }
  });

  it("detaches the socket's handlers on unmount", () => {
    const { unmount } = renderHook(() =>
      useGuestSync("share:tok123", vi.fn(), vi.fn(), true),
    );
    const sock = at(FakeWebSocket.instances, 0);
    unmount();
    expect(sock.closed).toBe(true);
    expect(sock.onmessage).toBeNull();
    expect(sock.onclose).toBeNull();
  });

  it("applies a PresenceDelta for a known client at the current roster version", async () => {
    renderHook(() => useGuestSync("share:tok123", vi.fn(), vi.fn(), true));
    const sock = at(FakeWebSocket.instances, 0);
    await act(async () => {
      sock.emit({
        type: "Presence",
        plane: "session",
        roster_version: 4,
        clients: [{ client_id: "g1", role: "viewer", label: "Guest" }],
      });
    });
    await act(async () => {
      sock.emit({
        type: "PresenceDelta",
        plane: "session",
        author_client_id: "g1",
        roster_version: 4,
        changes: { label: "Guest2" },
      });
    });
    expect(useDawStore.getState().sessionClients.g1?.label).toBe("Guest2");
    expect(useDawStore.getState().sessionRosterVersion).toBe(4);
  });

  it("sends exactly one RosterRequest on a version gap", async () => {
    renderHook(() => useGuestSync("share:tok123", vi.fn(), vi.fn(), true));
    const sock = at(FakeWebSocket.instances, 0);
    await act(async () => {
      sock.emit({
        type: "Presence",
        plane: "session",
        roster_version: 4,
        clients: [{ client_id: "g1", role: "viewer", label: "Guest" }],
      });
    });
    sock.sent = [];
    await act(async () => {
      sock.emit({
        type: "PresenceDelta",
        plane: "session",
        author_client_id: "g1",
        roster_version: 9,
        changes: { label: "Guest2" },
      });
    });
    const rosterRequests = sock.sent
      .map((s) => JSON.parse(s) as { type: string })
      .filter((f) => f.type === "RosterRequest");
    expect(rosterRequests).toHaveLength(1);
    expect(useDawStore.getState().sessionClients.g1?.label).toBe("Guest");
  });

  it("sends a RosterRequest on a PresenceResync", async () => {
    renderHook(() => useGuestSync("share:tok123", vi.fn(), vi.fn(), true));
    const sock = at(FakeWebSocket.instances, 0);
    await act(async () => {
      sock.emit({
        type: "Presence",
        plane: "session",
        roster_version: 4,
        clients: [{ client_id: "g1", role: "viewer", label: "Guest" }],
      });
    });
    sock.sent = [];
    await act(async () => {
      sock.emit({ type: "PresenceResync", plane: "session" });
    });
    const rosterRequests = sock.sent
      .map((s) => JSON.parse(s) as { type: string })
      .filter((f) => f.type === "RosterRequest");
    expect(rosterRequests).toHaveLength(1);
  });
  it("reconnects after batched review ABA and accepts the current document hello", () => {
    const path = "share:tok123";
    const { unmount } = renderHook(() =>
      useGuestSync(path, vi.fn(), vi.fn(), true),
    );
    const old = at(FakeWebSocket.instances, 0);
    act(() => {
      old.deliver({
        plane: "document",
        type: "Snapshot",
        snapshot: {
          server_seq: 99,
          project: minimalProject({
            meta: { ...minimalProject().meta, name: "Old" },
          }),
        },
      });
      useDawStore.getState().hydrate("share:other", minimalProject());
      useDawStore.getState().hydrate(path, minimalProject());
    });
    expect(old.closed).toBe(true);
    expect(FakeWebSocket.instances).toHaveLength(2);
    act(() =>
      at(FakeWebSocket.instances, 1).emit({
        plane: "document",
        type: "Snapshot",
        snapshot: {
          server_seq: 10,
          project: minimalProject({
            meta: { ...minimalProject().meta, name: "Current" },
          }),
        },
      }),
    );
    expect(useDawStore.getState().project?.meta.name).toBe("Current");
    unmount();
  });
  it("rejects a retired socket before clock and local identity handoff", () => {
    const path = "share:tok123";
    const { unmount } = renderHook(() =>
      useGuestSync(path, vi.fn(), vi.fn(), true),
    );
    const old = at(FakeWebSocket.instances, 0);
    const oldMessage = old.onmessage;
    act(() => {
      useDawStore.getState().hydrate("share:other", minimalProject());
      useDawStore.getState().hydrate(path, minimalProject());
    });
    act(() =>
      at(FakeWebSocket.instances, 1).emit({
        plane: "session",
        type: "Snapshot",
        client_id: "current-id",
        snapshot: { server_seq: 1, server_time_ns: (Date.now() + 50) * 1e6 },
      }),
    );
    const offset = currentServerClockOffsetMs();
    act(() =>
      oldMessage?.({
        data: JSON.stringify({
          plane: "session",
          type: "Snapshot",
          client_id: "retired-id",
          server_time_ns: (Date.now() + 5000) * 1e6,
          snapshot: { server_seq: 99 },
        }),
      }),
    );
    expect(useDawStore.getState().localClientId).toBe("current-id");
    expect(currentServerClockOffsetMs()).toBe(offset);
    unmount();
  });

  it("updates sharing paused state from SharePauseState WS frames", () => {
    const path = "share:tok-pause-ws";
    rememberSharingPaused("tok-pause-ws", false);
    const { unmount } = renderHook(() =>
      useGuestSync(path, vi.fn(), vi.fn(), true),
    );
    expect(isSharingPausedKey(path)).toBe(false);
    act(() =>
      at(FakeWebSocket.instances, 0).emit({
        plane: "document",
        type: "SharePauseState",
        sharing_paused: true,
        paused_at: "2026-12-17T10:00:00+00:00",
      }),
    );
    expect(isSharingPausedKey(path)).toBe(true);
    act(() =>
      at(FakeWebSocket.instances, 0).emit({
        plane: "document",
        type: "SharePauseState",
        sharing_paused: false,
        paused_at: null,
      }),
    );
    expect(isSharingPausedKey(path)).toBe(false);
    unmount();
  });
});
