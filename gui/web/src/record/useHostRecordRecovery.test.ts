import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { useRecordHostStore } from "./hostStore";
import { LIVE_POLL_MS, RECOVERY_POLL_MS } from "./recoveryModel";
import type { RecordSessionParticipant, RecordSessionSummary } from "./types";

const loadHostRecordSessions = vi.fn();
const refreshDocumentProject = vi.fn(async (_path: string) => undefined);

vi.mock("../api", () => ({
  loadHostRecordSessions: (...args: unknown[]) =>
    loadHostRecordSessions(...args),
  loadHostRecordFeed: async (...args: unknown[]) => ({
    sessions: await loadHostRecordSessions(...args),
    inboxOther: [],
    inboxCheckedAt: null,
  }),
}));

vi.mock("../document/applyDocumentUpdate", () => ({
  refreshDocumentProject: (path: string) => refreshDocumentProject(path),
}));

import { useHostRecordRecovery } from "./useHostRecordRecovery";

const participant = (
  over: Partial<RecordSessionParticipant> = {},
): RecordSessionParticipant => ({
  participant_id: "p_ava",
  display_name: "Ava",
  role: "guest",
  track_id: "t_ava",
  recovery_status: "received",
  missing_takes: [],
  landed_takes: [0],
  land_failed_takes: [],
  conflict_reason: null,
  recovery_link: null,
  ...over,
});

const endedSession = (
  participants: RecordSessionParticipant[],
): RecordSessionSummary => ({
  session_id: "s1",
  number: 1,
  planned_number: 1,
  name: null,
  state: "ended",
  target_kind: "end",
  takes: [{ take_index: 0, recording_ms: 60_000 }],
  participants,
  landed: true,
  ended_at: "2026-12-01T12:00:00Z",
});

async function flushMicrotasks() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

describe("useHostRecordRecovery", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    loadHostRecordSessions.mockReset();
    refreshDocumentProject.mockReset();
    refreshDocumentProject.mockResolvedValue(undefined);
    useDawStore.setState({
      stage: "edit",
      statusAnnouncement: "",
      feedbackToast: null,
      projectEpoch: 1,
    });
    useRecordHostStore.setState({
      recoverySessions: [],
      recoverySessionsProject: null,
      recoveryFeedActive: false,
      recoveryRefreshTick: 0,
    });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("polls while sending, announces 'Recording received from Ava.' outside Record, refreshes project, and stops polling once all received", async () => {
    loadHostRecordSessions
      .mockResolvedValueOnce([
        endedSession([
          participant({
            recovery_status: "sending",
            missing_takes: [0],
            landed_takes: [],
          }),
        ]),
      ])
      .mockResolvedValueOnce([
        endedSession([participant({ recovery_status: "received" })]),
      ]);

    const { unmount } = renderHook(() =>
      useHostRecordRecovery("/tmp/ep.sharecut", true),
    );
    await flushMicrotasks();

    expect(loadHostRecordSessions).toHaveBeenCalledTimes(1);
    // First load establishes baseline and never speaks.
    expect(useDawStore.getState().statusAnnouncement).toBe("");

    await act(async () => {
      vi.advanceTimersByTime(RECOVERY_POLL_MS);
    });
    await flushMicrotasks();

    expect(loadHostRecordSessions).toHaveBeenCalledTimes(2);
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Recording received from Ava.",
    );
    expect(useDawStore.getState().feedbackToast?.message).toBe(
      "Recording received from Ava.",
    );
    expect(refreshDocumentProject).toHaveBeenCalledWith("/tmp/ep.sharecut");

    // Once everyone is received, no further polling occurs.
    await act(async () => {
      vi.advanceTimersByTime(RECOVERY_POLL_MS * 4);
    });
    await flushMicrotasks();
    expect(loadHostRecordSessions).toHaveBeenCalledTimes(2);

    unmount();
    expect(useRecordHostStore.getState().recoveryFeedActive).toBe(false);
    expect(useRecordHostStore.getState().recoverySessions).toEqual([]);
  });

  it("announces when a participant transitions to needs_attention and cleans up timer on unmount", async () => {
    loadHostRecordSessions
      .mockResolvedValueOnce([
        endedSession([
          participant({
            recovery_status: "sending",
            missing_takes: [0],
            landed_takes: [],
          }),
        ]),
      ])
      .mockResolvedValueOnce([
        endedSession([
          participant({
            recovery_status: "needs_attention",
            missing_takes: [0],
            land_failed_takes: [0],
            conflict_reason: "partial_already_placed",
          }),
        ]),
      ]);

    const { unmount } = renderHook(() =>
      useHostRecordRecovery("/tmp/ep.sharecut", true),
    );
    await flushMicrotasks();

    await act(async () => {
      vi.advanceTimersByTime(RECOVERY_POLL_MS);
    });
    await flushMicrotasks();

    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Recording from Ava needs attention. Open Record to review it.",
    );
    expect(useDawStore.getState().feedbackToast?.tone).toBe("error");
    expect(refreshDocumentProject).not.toHaveBeenCalled();

    unmount();
    await act(async () => {
      vi.advanceTimersByTime(RECOVERY_POLL_MS * 3);
    });
    expect(loadHostRecordSessions).toHaveBeenCalledTimes(2);
  });

  it("is silent about a stored item on first load and announces a new one once", async () => {
    const item = {
      envelope_id: "e1",
      state: "needs_attention" as const,
      reason: "other" as const,
      kind: "take" as const,
      take_index: 0,
      session_id: "s1",
      sent_at: "2026-12-24T09:12:00+00:00",
      delete_by: "2999-01-09T14:05:00+00:00",
      duration_ms: 1,
    };
    loadHostRecordSessions
      .mockResolvedValueOnce([endedSession([participant()])])
      .mockResolvedValue([endedSession([participant({ inbox: [item] })])]);

    renderHook(() => useHostRecordRecovery("/tmp/ep.sharecut", true));
    await flushMicrotasks();
    expect(useDawStore.getState().statusAnnouncement).toBe("");

    act(() => useRecordHostStore.getState().bumpRecoveryRefresh());
    await flushMicrotasks();

    expect(useDawStore.getState().statusAnnouncement).toContain(
      "Recording from Ava needs attention. Open Record to review it.",
    );
    useDawStore.setState({ statusAnnouncement: "" });
    act(() => useRecordHostStore.getState().bumpRecoveryRefresh());
    await flushMicrotasks();
    expect(useDawStore.getState().statusAnnouncement).toBe("");
  });

  it("does not poll when every participant is already received on initial load", async () => {
    loadHostRecordSessions.mockResolvedValue([
      endedSession([participant({ recovery_status: "received" })]),
    ]);

    renderHook(() => useHostRecordRecovery("/tmp/ep.sharecut", true));
    await flushMicrotasks();

    expect(loadHostRecordSessions).toHaveBeenCalledTimes(1);
    await act(async () => {
      vi.advanceTimersByTime(RECOVERY_POLL_MS * 4);
    });
    expect(loadHostRecordSessions).toHaveBeenCalledTimes(1);
  });

  it("keeps polling while a room is open so a held room-tone ask reaches the host", async () => {
    const open = (state: "sending" | "ask") => ({
      ...endedSession([
        participant({ room_tone: { state, track_id: "t_ava" } }),
      ]),
      state: "open" as const,
      landed: false,
      ended_at: null,
    });
    loadHostRecordSessions
      .mockResolvedValueOnce([open("sending")])
      .mockResolvedValue([open("ask")]);
    const { unmount } = renderHook(() =>
      useHostRecordRecovery("/tmp/ep.sharecut", true),
    );
    await flushMicrotasks();
    await act(async () => {
      vi.advanceTimersByTime(RECOVERY_POLL_MS * 3);
    });
    await flushMicrotasks();
    expect(loadHostRecordSessions.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(
      useRecordHostStore.getState().recoverySessions[0]?.participants[0]
        ?.room_tone?.state,
    ).toBe("ask");
    unmount();
  });

  it("pauses the live poll while the tab is hidden and stops once the room ends", async () => {
    const open = {
      ...endedSession([participant()]),
      state: "open" as const,
      landed: false,
      ended_at: null,
    };
    loadHostRecordSessions
      .mockResolvedValueOnce([open])
      .mockResolvedValueOnce([open])
      .mockResolvedValue([endedSession([participant()])]);
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    const { unmount } = renderHook(() =>
      useHostRecordRecovery("/tmp/ep.sharecut", true),
    );
    await flushMicrotasks();
    await act(async () => {
      vi.advanceTimersByTime(LIVE_POLL_MS * 3);
    });
    expect(loadHostRecordSessions).toHaveBeenCalledTimes(1);
    hidden.mockReturnValue(false);
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await flushMicrotasks();
    expect(loadHostRecordSessions).toHaveBeenCalledTimes(2);
    await act(async () => {
      vi.advanceTimersByTime(LIVE_POLL_MS);
    });
    await flushMicrotasks();
    expect(loadHostRecordSessions).toHaveBeenCalledTimes(3);
    await act(async () => {
      vi.advanceTimersByTime(LIVE_POLL_MS * 4);
    });
    expect(loadHostRecordSessions).toHaveBeenCalledTimes(3);
    hidden.mockRestore();
    unmount();
  });
});
