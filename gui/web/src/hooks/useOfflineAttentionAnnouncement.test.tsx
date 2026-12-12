import { act, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AttentionStatus } from "../services/offlineQueue/offlineAttention";
import { OfflineAttentionAnnouncer } from "../stage/frame/OfflineAttentionAnnouncer";
import { StatusLive } from "../stage/frame/StatusLive";
import { useDawStore } from "../state/dawStore";
import { DawProvider } from "../state/store";
import { minimalProject } from "../test/fixtures";
import { useOfflineAttentionAnnouncement } from "./useOfflineAttentionAnnouncement";

const offlineStore = vi.hoisted(() => {
  const state = {
    dismissHostConflicts: vi.fn(),
    loadHostCommandCount: vi.fn(),
    loadHostConflicts: vi.fn(),
  };
  return {
    ...state,
    loadHostAttention: vi.fn(async (path: string) => {
      const [pending, conflicts] = await Promise.all([
        state.loadHostCommandCount(path),
        state.loadHostConflicts(path),
      ]);
      return { pending, conflicts };
    }),
    loadGuestAttention: vi.fn(async () => ({ pending: 0, conflicts: [] })),
  };
});

vi.mock("../services/offlineQueue/offlineStore", () => offlineStore);

describe("useOfflineAttentionAnnouncement", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    offlineStore.loadHostCommandCount.mockResolvedValue(0);
    offlineStore.loadHostConflicts.mockResolvedValue([]);
    offlineStore.dismissHostConflicts.mockResolvedValue({
      pending: 0,
      conflicts: [],
    });
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
    useDawStore.setState({ statusAnnouncement: "", statusAnnouncementSeq: 0 });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("speaks attention changes once, through the one shell region, without a toast", async () => {
    offlineStore.loadHostCommandCount.mockResolvedValue(2);
    render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <OfflineAttentionAnnouncer />
        <StatusLive />
      </DawProvider>,
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
      await vi.advanceTimersByTimeAsync(3500);
    });
    expect(screen.getAllByRole("status")).toHaveLength(1);
    expect(screen.getByRole("status").textContent).toBe(
      "Needs attention. 2 pending",
    );
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Needs attention. 2 pending",
    );
    expect(useDawStore.getState().feedbackToast).toBeNull();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(1);
  });

  it("does not overwrite a chapter confirmation for a transient host pending edit", async () => {
    const input = {
      projectPath: "/tmp/p.json",
      pending: 0,
      conflictCount: 0,
      unreadable: false,
      dismissFailed: false,
      loaded: true,
      status: "ready" as const,
    };
    const { rerender } = renderHook(
      (props) => useOfflineAttentionAnnouncement(props),
      { initialProps: input },
    );
    await act(() =>
      useDawStore.getState().announceStatus("Chapter added", { toast: false }),
    );
    rerender({ ...input, pending: 1 });
    expect(useDawStore.getState().statusAnnouncement).toBe("Chapter added");
    await act(() => vi.advanceTimersByTime(500));
    rerender(input);
    await act(() => vi.advanceTimersByTime(5000));
    expect(useDawStore.getState().statusAnnouncement).toBe("Chapter added");
  });

  it("announces persistent host pending once after the last status, and restarts for a changed count", async () => {
    const input = {
      projectPath: "/tmp/p.json",
      pending: 1,
      conflictCount: 0,
      unreadable: false,
      dismissFailed: false,
      loaded: true,
      status: "ready" as const,
    };
    const { rerender } = renderHook(
      (props) => useOfflineAttentionAnnouncement(props),
      { initialProps: input },
    );
    await act(() => vi.advanceTimersByTime(1000));
    await act(() =>
      useDawStore.getState().announceStatus("Chapter added", { toast: false }),
    );
    await act(() => vi.advanceTimersByTime(3499));
    expect(useDawStore.getState().statusAnnouncement).toBe("Chapter added");
    await act(() => vi.advanceTimersByTime(1));
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Needs attention. 1 pending",
    );
    const seq = useDawStore.getState().statusAnnouncementSeq;
    await act(() => vi.advanceTimersByTime(5000));
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(seq);
    rerender({ ...input, pending: 2 });
    await act(() => vi.advanceTimersByTime(3500));
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Needs attention. 2 pending",
    );
  });

  it("keeps the quiet window across a successful attention poll", async () => {
    const input = {
      projectPath: "/tmp/p.json",
      pending: 1,
      conflictCount: 0,
      unreadable: false,
      dismissFailed: false,
      loaded: true,
      status: "ready" as AttentionStatus,
    };
    const { rerender } = renderHook(
      (props) => useOfflineAttentionAnnouncement(props),
      { initialProps: input },
    );
    await act(() => vi.advanceTimersByTime(2000));
    rerender({ ...input, status: "checking" });
    rerender(input);
    await act(() => vi.advanceTimersByTime(1499));
    expect(useDawStore.getState().statusAnnouncement).toBe("");
    await act(() => vi.advanceTimersByTime(1));
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Needs attention. 1 pending",
    );
    rerender({ ...input, status: "checking" });
    rerender(input);
    await act(() => vi.advanceTimersByTime(3500));
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(1);
  });

  it("waits for a checked count when a poll spans the quiet deadline", async () => {
    const input = {
      projectPath: "/tmp/p.json",
      pending: 1,
      conflictCount: 0,
      unreadable: false,
      dismissFailed: false,
      loaded: true,
      status: "ready" as AttentionStatus,
    };
    const { rerender } = renderHook(
      (props) => useOfflineAttentionAnnouncement(props),
      { initialProps: input },
    );
    await act(() => vi.advanceTimersByTime(3000));
    rerender({ ...input, status: "checking" });
    await act(() => vi.advanceTimersByTime(500));
    expect(useDawStore.getState().statusAnnouncement).toBe("");
    rerender(input);
    await act(() => vi.advanceTimersByTime(3499));
    expect(useDawStore.getState().statusAnnouncement).toBe("");
    await act(() => vi.advanceTimersByTime(1));
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Needs attention. 1 pending",
    );
  });

  it("cancels pending announcements on project change and unmount", async () => {
    const input = {
      projectPath: "/tmp/p.json",
      pending: 1,
      conflictCount: 0,
      unreadable: false,
      dismissFailed: false,
      loaded: true,
      status: "ready" as const,
    };
    const { rerender, unmount } = renderHook(
      (props) => useOfflineAttentionAnnouncement(props),
      { initialProps: input },
    );
    await act(() => vi.advanceTimersByTime(1000));
    rerender({ ...input, projectPath: "/tmp/other.json", pending: 0 });
    await act(() => vi.advanceTimersByTime(5000));
    expect(useDawStore.getState().statusAnnouncement).toBe("");
    rerender(input);
    unmount();
    await act(() => vi.advanceTimersByTime(5000));
    expect(useDawStore.getState().statusAnnouncement).toBe("");
  });

  it("announces urgent host warnings and guest pending immediately", async () => {
    const input = {
      projectPath: "/tmp/p.json",
      pending: 1,
      conflictCount: 0,
      unreadable: false,
      dismissFailed: false,
      loaded: true,
      status: "ready" as const,
      guest: false,
    };
    const { rerender } = renderHook(
      (props) => useOfflineAttentionAnnouncement(props),
      { initialProps: input },
    );
    rerender({ ...input, conflictCount: 1 });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Needs attention. 1 pending, 1 conflict",
    );
    rerender({ ...input, projectPath: "share:guest", guest: true });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Needs attention. 1 edit waiting to send",
    );
    await act(() => vi.advanceTimersByTime(5000));
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Needs attention. 1 edit waiting to send",
    );
  });

  it("announces unreadable saved edits before the first successful read", async () => {
    offlineStore.loadHostConflicts.mockRejectedValue(new Error("idb"));
    offlineStore.loadHostCommandCount.mockRejectedValue(new Error("idb"));
    render(
      <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
        <OfflineAttentionAnnouncer />
        <StatusLive />
      </DawProvider>,
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(useDawStore.getState().statusAnnouncement).toMatch(
      /Saved edits could not be read/,
    );
    expect(useDawStore.getState().feedbackToast).toBeNull();
  });
});
