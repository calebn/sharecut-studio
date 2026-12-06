import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  applyDocumentResult,
  applyDocumentSnapshot,
  refreshDocumentDisplay,
} from "../document/applyDocumentUpdate";
import {
  pollSnapshotAlreadyApplied,
  resetDocumentSeqForTests,
} from "../document/cursor";
import { beginDocumentDraft } from "../document/pendingDrafts";
import { useDawStore } from "../state/dawStore";
import { SANITY_POLL_MS } from "../state/syncCadence";
import { at, first } from "../test/at";
import { FakeWebSocket } from "../test/fakeWebSocket";
import { minimalProject } from "../test/fixtures";
import type { TrackView } from "../types/project";
import { documentClientId } from "../utils/documentClient";
import { useHostSync } from "./useHostSync";

function useHostDocument(
  projectPath: string,
  _setProject: unknown,
  enabled = true,
): void {
  useHostSync(
    projectPath,
    () => undefined,
    () => ({}),
    true,
    0,
    null,
    false,
    "document-test",
    enabled,
  );
}

vi.mock("../services/offlineQueue/requestDrainLazy", () => ({
  requestHostDrainLazy: vi.fn(),
}));

const track = (id: string, label = id): TrackView => ({
  id,
  label,
  role: "dialogue",
  speaker: null,
  gain_db: 0,
  muted: false,
  duration_sec: 1,
  fx_count: 0,
  stem_is_fresh: true,
});

const token = "a".repeat(64);
function delta(seq: number, fields: Record<string, unknown>) {
  return {
    state_token: token,
    delta: {
      base_seq: seq - 1,
      base_token: token,
      projection: "tracks",
      audience: "host",
      operations: Object.entries(fields).map(([section, value]) => ({
        type: "replace",
        section,
        parent: null,
        value,
      })),
    },
  };
}

describe("useHostDocument", () => {
  beforeEach(() => {
    FakeWebSocket.reset({ autoOpen: false });
    resetDocumentSeqForTests();
    vi.stubGlobal("WebSocket", FakeWebSocket as unknown as typeof WebSocket);
    useDawStore.getState().hydrate("/tmp/ep.json", minimalProject());
    applyDocumentSnapshot({
      server_seq: 1,
      state_token: token,
      project: minimalProject(),
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("merges patch.tracks, ignores non-document frames, and keeps comments-only merges", async () => {
    renderHook(() => useHostDocument("/tmp/ep.json", () => undefined, true));
    expect(FakeWebSocket.instances).toHaveLength(1);

    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        plane: "document",
        type: "Applied",
        server_seq: 2,
        snapshot: {
          server_seq: 2,
          ...delta(2, { tracks: [track("b"), track("a")] }),
        },
      });
    });
    expect(useDawStore.getState().project?.tracks.map((t) => t.id)).toEqual([
      "b",
      "a",
    ]);
    const tracksAfterPatch = useDawStore.getState().project?.tracks;

    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        plane: "document",
        type: "Ping",
        server_seq: 2,
        snapshot: { server_seq: 2, project: minimalProject() },
      });
    });
    expect(useDawStore.getState().project?.tracks).toBe(tracksAfterPatch);

    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        plane: "document",
        type: "Applied",
        server_seq: 3,
        snapshot: {
          server_seq: 3,
          ...delta(3, { comments: [{ id: "c1", body: "note" }] }),
        },
      });
    });
    expect(useDawStore.getState().project?.comments).toEqual([
      { id: "c1", body: "note" },
    ]);
    expect(useDawStore.getState().project?.tracks).toBe(tracksAfterPatch);
  });

  it("ignores a non-document frame and still applies a later same-seq Applied", async () => {
    renderHook(() => useHostDocument("/tmp/ep.json", () => undefined, true));
    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        plane: "document",
        type: "Ping",
        server_seq: 4,
        snapshot: {
          server_seq: 4,
          project: minimalProject({ tracks: [track("echo")] }),
        },
      });
    });
    expect(useDawStore.getState().project?.tracks.map((t) => t.id)).not.toEqual(
      ["echo"],
    );

    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        plane: "document",
        type: "Applied",
        server_seq: 4,
        snapshot: {
          server_seq: 4,
          project: minimalProject({ tracks: [track("real")] }),
        },
      });
    });
    expect(useDawStore.getState().project?.tracks.map((t) => t.id)).toEqual([
      "real",
    ]);
  });

  it("ignores a retired socket callback after same-project reconnect", async () => {
    vi.useFakeTimers();
    const { unmount } = renderHook(() =>
      useHostDocument("/tmp/ep.json", () => undefined),
    );
    try {
      const old = at(FakeWebSocket.instances, 0);
      const oldMessage = old.onmessage;
      const oldClose = old.onclose;
      act(() => {
        old.close(1011);
        oldClose?.({ code: 1011 });
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(FakeWebSocket.instances).toHaveLength(2);
      act(() =>
        at(FakeWebSocket.instances, 1).emit({
          plane: "document",
          type: "Snapshot",
          snapshot: {
            server_seq: 2,
            project: minimalProject({
              meta: { ...minimalProject().meta, name: "Current" },
            }),
          },
        }),
      );
      act(() => {
        oldMessage?.({
          data: JSON.stringify({
            plane: "document",
            type: "Snapshot",
            snapshot: {
              server_seq: 99,
              project: minimalProject({
                meta: { ...minimalProject().meta, name: "Retired" },
              }),
            },
          }),
        });
        oldClose?.({ code: 1011 });
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(FakeWebSocket.instances).toHaveLength(2);
      expect(useDawStore.getState().project?.meta.name).toBe("Current");
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("reconnects after a non-4403 close", async () => {
    vi.useFakeTimers();
    const { unmount } = renderHook(() =>
      useHostDocument("/tmp/ep.json", () => undefined, true),
    );
    try {
      await act(async () => {
        at(FakeWebSocket.instances, 0).close(1011);
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(FakeWebSocket.instances).toHaveLength(2);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("treats a 4403 close as terminal and stops reconnecting", async () => {
    vi.useFakeTimers();
    const { unmount } = renderHook(() =>
      useHostDocument("/tmp/ep.json", () => undefined, true),
    );
    try {
      await act(async () => {
        at(FakeWebSocket.instances, 0).close(4403);
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000);
      });
      expect(FakeWebSocket.instances).toHaveLength(1);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("chains file_before across an own-client Applied so the poll can skip it", async () => {
    renderHook(() => useHostDocument("/tmp/ep.json", () => undefined, true));
    const F1 = { mtime_ns: 100, size: 5 };
    const F2 = { mtime_ns: 200, size: 6 };
    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        plane: "document",
        type: "Snapshot",
        server_seq: 1,
        snapshot: {
          server_seq: 1,
          state_token: token,
          project: minimalProject(),
          file: F1,
        },
      });
    });
    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        plane: "document",
        type: "Applied",
        server_seq: 2,
        command: { client_id: "someone-else" },
        snapshot: {
          server_seq: 2,
          ...delta(2, { tracks: [track("guest")] }),
          file_before: F1,
          file: F2,
        },
      });
    });
    expect(pollSnapshotAlreadyApplied({ ...F2, server_seq: 2 })).toBe(true);

    const F9 = { mtime_ns: 900, size: 9 };
    const F3 = { mtime_ns: 300, size: 7 };
    await act(async () => {
      at(FakeWebSocket.instances, 0).emit({
        plane: "document",
        type: "Applied",
        server_seq: 3,
        command: { client_id: "someone-else" },
        snapshot: {
          server_seq: 3,
          ...delta(3, { tracks: [track("guest")] }),
          file_before: F9,
          file: F3,
        },
      });
    });
    expect(pollSnapshotAlreadyApplied({ ...F3, server_seq: 3 })).toBe(false);
  });

  it("drains the offline queue on the sanity cadence, plus online", async () => {
    vi.useFakeTimers();
    const { requestHostDrainLazy } = await import(
      "../services/offlineQueue/requestDrainLazy"
    );
    vi.mocked(requestHostDrainLazy).mockClear();
    const { unmount } = renderHook(() =>
      useHostDocument("/tmp/ep.json", () => undefined, true),
    );
    try {
      await act(async () => {
        at(FakeWebSocket.instances, 0).open();
      });
      expect(requestHostDrainLazy).toHaveBeenCalledTimes(1);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000);
      });
      expect(requestHostDrainLazy).toHaveBeenCalledTimes(1);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(SANITY_POLL_MS - 10_000);
      });
      expect(requestHostDrainLazy).toHaveBeenCalledTimes(2);

      await act(async () => {
        window.dispatchEvent(new Event("online"));
      });
      expect(requestHostDrainLazy).toHaveBeenCalledTimes(3);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("resyncs from the hello Snapshot after a reconnect, with no poll", async () => {
    vi.useFakeTimers();
    const { unmount } = renderHook(() =>
      useHostDocument("/tmp/ep.json", () => undefined, true),
    );
    try {
      await act(async () => {
        at(FakeWebSocket.instances, 0).open();
      });
      await act(async () => {
        at(FakeWebSocket.instances, 0).emit({
          plane: "document",
          type: "Applied",
          server_seq: 2,
          snapshot: { server_seq: 2, ...delta(2, { tracks: [track("mid")] }) },
        });
      });
      expect(useDawStore.getState().project?.tracks.map((t) => t.id)).toEqual([
        "mid",
      ]);

      await act(async () => {
        at(FakeWebSocket.instances, 0).close(1011);
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(FakeWebSocket.instances).toHaveLength(2);

      await act(async () => {
        at(FakeWebSocket.instances, 1).open();
      });
      await act(async () => {
        at(FakeWebSocket.instances, 1).emit({
          plane: "document",
          type: "Snapshot",
          server_seq: 5,
          snapshot: {
            server_seq: 5,
            project: { ...minimalProject(), tracks: [track("after")] },
          },
        });
      });
      expect(useDawStore.getState().project?.tracks.map((t) => t.id)).toEqual([
        "after",
      ]);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it("queues a peer frame, flushes it via applyDocumentResult, then drops the own echo", async () => {
    renderHook(() => useHostDocument("/tmp/ep.json", () => undefined, true));
    const listener = vi.fn();
    const unsub = useDawStore.subscribe(listener);
    try {
      await act(async () => {
        at(FakeWebSocket.instances, 0).deliver({
          plane: "document",
          type: "Applied",
          server_seq: 2,
          command: { client_id: "peer" },
          snapshot: {
            server_seq: 2,
            ...delta(2, { tracks: [track("peer")] }),
          },
        });
      });
      expect(
        useDawStore.getState().project?.tracks.map((t) => t.id),
      ).not.toEqual(["peer"]);
      listener.mockClear();
      await act(async () => {
        applyDocumentResult({
          command: { client_id: documentClientId() },
          snapshot: {
            server_seq: 3,
            ...delta(3, { tracks: [track("peer"), track("own")] }),
          },
        });
      });
      expect(useDawStore.getState().project?.tracks.map((t) => t.id)).toEqual([
        "peer",
        "own",
      ]);
      expect(listener).toHaveBeenCalledTimes(2);
      listener.mockClear();
      await act(async () => {
        at(FakeWebSocket.instances, 0).emit({
          plane: "document",
          type: "Applied",
          server_seq: 3,
          command: { client_id: documentClientId() },
          snapshot: {
            server_seq: 3,
            ...delta(3, { tracks: [track("stale-echo")] }),
          },
        });
      });
      expect(useDawStore.getState().project?.tracks.map((t) => t.id)).toEqual([
        "peer",
        "own",
      ]);
      await act(async () => {
        at(FakeWebSocket.instances, 0).emit({
          plane: "document",
          type: "Applied",
          server_seq: 4,
          command: { client_id: "peer" },
          snapshot: {
            server_seq: 4,
            ...delta(4, { tracks: [track("peer4")] }),
          },
        });
      });
      expect(useDawStore.getState().project?.tracks.map((t) => t.id)).toEqual([
        "peer4",
      ]);
    } finally {
      unsub();
    }
  });

  it("drops a frame queued before unmount instead of applying it", async () => {
    const { unmount } = renderHook(() =>
      useHostDocument("/tmp/ep.json", () => undefined, true),
    );
    const socket = at(FakeWebSocket.instances, 0);
    await act(async () => {
      socket.deliver({
        plane: "document",
        type: "Applied",
        server_seq: 2,
        snapshot: {
          server_seq: 2,
          ...delta(2, { tracks: [track("late")] }),
        },
      });
    });
    unmount();
    expect(socket.onmessage).toBeNull();
    expect(socket.onclose).toBeNull();
    await act(async () => {
      const { flushInbound } = await import("../sync/inboundQueue");
      flushInbound();
    });
    expect(useDawStore.getState().project?.tracks.map((t) => t.id)).not.toEqual(
      ["late"],
    );
  });

  it("drops malformed and non-document frames at receipt without queuing", async () => {
    renderHook(() => useHostDocument("/tmp/ep.json", () => undefined, true));
    const socket = at(FakeWebSocket.instances, 0);
    const { pendingInboundCount } = await import("../sync/inboundQueue");
    socket.onmessage?.({ data: "{not json" });
    socket.deliver({ plane: "document", type: "Presence", clients: [] });
    socket.deliver({ plane: "document", type: "Applied", server_seq: 3 });
    expect(pendingInboundCount()).toBe(0);
  });
  it("removes a pending display draft when its late acknowledgment is older than the installed peer state", async () => {
    renderHook(() => useHostDocument("/tmp/ep.json", () => undefined, true));
    applyDocumentSnapshot({
      server_seq: 1,
      state_token: token,
      project: minimalProject({ tracks: [track("a", "Base")] }),
    });
    beginDocumentDraft("mine", "SetTrackMeta", {
      track_id: "a",
      label: "Mine",
    });
    refreshDocumentDisplay();
    applyDocumentSnapshot({
      server_seq: 3,
      state_token: token,
      project: minimalProject({ tracks: [track("a", "Newer peer")] }),
    });
    const mineProject = useDawStore.getState().project;
    if (!mineProject) throw new Error("Expected hydrated project");
    expect(first(mineProject.tracks).label).toBe("Mine");
    await act(async () =>
      at(FakeWebSocket.instances, 0).emit({
        plane: "document",
        type: "Applied",
        command: { command_id: "mine" },
        snapshot: {
          server_seq: 2,
          project: minimalProject({ tracks: [track("a", "Mine")] }),
        },
      }),
    );
    const peerProject = useDawStore.getState().project;
    if (!peerProject) throw new Error("Expected hydrated project");
    expect(first(peerProject.tracks).label).toBe("Newer peer");
  });
});

it("reconnects after batched project ABA and applies current peer frames", async () => {
  const path = "/tmp/ep.json";
  FakeWebSocket.reset({ autoOpen: false });
  vi.stubGlobal("WebSocket", FakeWebSocket as unknown as typeof WebSocket);
  useDawStore.getState().hydrate(path, minimalProject());
  const { unmount } = renderHook(() => useHostDocument(path, () => undefined));
  try {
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
      useDawStore.getState().hydrate("/tmp/other.json", minimalProject());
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
          state_token: token,
          project: minimalProject({
            meta: { ...minimalProject().meta, name: "Current" },
          }),
        },
      }),
    );
    expect(useDawStore.getState().project?.meta.name).toBe("Current");
    act(() =>
      at(FakeWebSocket.instances, 1).emit({
        plane: "document",
        type: "Applied",
        snapshot: {
          server_seq: 11,
          ...delta(11, { meta: { ...minimalProject().meta, name: "Peer" } }),
        },
      }),
    );
    expect(useDawStore.getState().project?.meta.name).toBe("Peer");
  } finally {
    unmount();
    vi.unstubAllGlobals();
  }
});
