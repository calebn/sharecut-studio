import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AttentionSnapshot } from "../services/offlineQueue/offlineAttention";
import {
  hasWaitingRangeEdit,
  noteWaitingRangeEdit,
  resetWaitingRangeEditsForTests,
  useWaitingWords,
} from "./waitingRangeEdits";

const hold = vi.hoisted(() => ({
  snapshot: null as unknown as AttentionSnapshot,
  ids: [] as string[],
  listeners: new Set<() => void>(),
}));

vi.mock("../services/offlineQueue/offlineAttention", async () => {
  const react = await import("react");
  return {
    useRoomToneWaitIds: () => new Set<string>(),
    refreshOfflineAttention: vi.fn(),
    queuedCommandIdsOf: () => hold.ids,
    attentionNow: () => hold.snapshot,
    useOfflineAttentionSelect: (
      _path: string,
      select: (snapshot: unknown, ids: string[]) => string,
    ) =>
      react.useSyncExternalStore(
        (listener) => {
          hold.listeners.add(listener);
          return () => hold.listeners.delete(listener);
        },
        () => select(hold.snapshot, hold.ids),
      ),
  };
});

const base: AttentionSnapshot = {
  pending: 1,
  waitingPosts: 0,
  conflicts: [],
  recoverySelection: null,
  status: "ready",
  loaded: true,
  settling: false,
};

function publish(patch: Partial<AttentionSnapshot>, ids: string[]) {
  hold.ids = ids;
  hold.snapshot = { ...hold.snapshot, ...patch };
  for (const listener of [...hold.listeners]) listener();
}

const entry = {
  projectPath: "/p",
  epoch: 1,
  verb: "cut" as const,
  suggestion: false,
  keys: ["host::1"],
};

beforeEach(() => {
  resetWaitingRangeEditsForTests();
  hold.snapshot = base;
  hold.ids = [];
});

describe("useWaitingWords", () => {
  it("shows the words while the command is queued", () => {
    noteWaitingRangeEdit("c1", { ...entry, verb: "cut" });
    publish({}, ["c1"]);
    const { result } = renderHook(() => useWaitingWords("/p", 1));
    expect(result.current.get("host::1")).toEqual({
      verb: "cut",
      suggestion: false,
    });
  });

  it("shows the words while the queue is settling or not yet read", () => {
    noteWaitingRangeEdit("c1", { ...entry, verb: "mute" });
    publish({ settling: true }, []);
    const { result } = renderHook(() => useWaitingWords("/p", 1));
    expect(result.current.get("host::1")?.verb).toBe("mute");
    publish({ settling: false, loaded: false }, []);
    expect(result.current.get("host::1")?.verb).toBe("mute");
  });

  it("drops the words after a settled read without the command", () => {
    noteWaitingRangeEdit("c1", { ...entry, verb: "cut" });
    publish({}, ["c1"]);
    const { result } = renderHook(() => useWaitingWords("/p", 1));
    expect(result.current.size).toBe(1);
    act(() => publish({}, []));
    expect(result.current.size).toBe(0);
    expect(hasWaitingRangeEdit("c1")).toBe(false);
  });

  it("drops an entry of another epoch and keeps one of another project", () => {
    noteWaitingRangeEdit("c1", { ...entry, verb: "cut" });
    noteWaitingRangeEdit("c2", { ...entry, projectPath: "/q", keys: ["h::2"] });
    publish({}, ["c1", "c2"]);
    const other = renderHook(() => useWaitingWords("/q", 1));
    expect(other.result.current.has("host::1")).toBe(false);
    expect(other.result.current.has("h::2")).toBe(true);
    const first = renderHook(() => useWaitingWords("/p", 1));
    expect(first.result.current.has("host::1")).toBe(true);
    const later = renderHook(() => useWaitingWords("/p", 2));
    expect(later.result.current.size).toBe(0);
    noteWaitingRangeEdit("c3", { ...entry, epoch: 2 });
    act(() => publish({}, ["c1", "c2", "c3"]));
    expect(first.result.current.size).toBe(0);
    expect(other.result.current.has("h::2")).toBe(true);
  });

  it("carries whether the edit is a suggestion", () => {
    noteWaitingRangeEdit("c1", { ...entry, suggestion: true });
    publish({}, ["c1"]);
    const { result } = renderHook(() => useWaitingWords("/p", 1));
    expect(result.current.get("host::1")?.suggestion).toBe(true);
  });

  it("does not render again when the read changes but the words do not", () => {
    noteWaitingRangeEdit("c1", { ...entry });
    publish({ status: "checking" }, ["c1"]);
    let renders = 0;
    renderHook(() => {
      renders++;
      return useWaitingWords("/p", 1);
    });
    const before = renders;
    act(() => publish({ status: "ready" }, ["c1"]));
    act(() => publish({ status: "checking", pending: 2 }, ["c1"]));
    act(() => publish({ status: "ready", pending: 1 }, ["c1"]));
    expect(renders).toBe(before);
  });

  it("keeps the same map while nothing changed", () => {
    noteWaitingRangeEdit("c1", { ...entry, verb: "cut" });
    publish({}, ["c1"]);
    const { result } = renderHook(() => useWaitingWords("/p", 1));
    const before = result.current;
    act(() => publish({ pending: 1 }, ["c1"]));
    expect(result.current).toBe(before);
  });
});
