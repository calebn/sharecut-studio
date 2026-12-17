import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api/liveApproval";
import { rememberFrozenReview } from "../frozenReview";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { noteLiveApprovalChanged } from "../state/liveApprovalSync";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { useLiveApproval } from "./useLiveApproval";

vi.mock("../api/liveApproval", () => ({
  getHostLiveApprovals: vi.fn(),
  clearHostLiveApprovals: vi.fn(),
  getGuestLiveApproval: vi.fn(),
  approveGuestLiveReview: vi.fn(),
  clearGuestLiveApproval: vi.fn(),
}));

describe("useLiveApproval", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useDawStore.setState(useDawStore.getInitialState(), true);
    rememberFrozenReview("tok", false);
  });

  afterEach(() => {
    rememberFrozenReview("tok", false);
  });

  it("drives guest Approve -> Changed since approved (via WS) -> Re-approve -> Withdraw", async () => {
    const key = shareProjectKey("tok");
    useDawStore
      .getState()
      .hydrate(
        key,
        minimalProject({ tracks: [sampleTrack({ id: "host" })] }),
        "comment",
        ["play", "view", "comment", "reply", "action", "suggest"],
      );

    vi.mocked(api.getGuestLiveApproval).mockResolvedValueOnce({
      status: "none",
      can_approve: true,
      reviewer_role: "commenter",
      reviewer_label: null,
      approved_edit_head_id: null,
      approved_at: null,
      current_edit_head_id: "h1",
    });
    vi.mocked(api.approveGuestLiveReview).mockResolvedValueOnce({
      status: "approved",
      can_approve: true,
      reviewer_role: "commenter",
      reviewer_label: "Guest",
      approved_edit_head_id: "h1",
      approved_at: "2026-12-17T00:00:00Z",
      current_edit_head_id: "h1",
    });

    const { result } = renderHook(() => useLiveApproval(true));
    await vi.waitFor(() => expect(result.current?.kind).toBe("guest"));
    expect(result.current?.status).toBe("none");

    // 1-tap Approve.
    act(() => {
      if (result.current?.kind === "guest") result.current.onApprove();
    });
    await vi.waitFor(() => expect(result.current?.status).toBe("approved"));
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Approved the current cut.",
    );

    // WS ReviewApprovalChanged triggers live refetch -> changed_since_approved.
    vi.mocked(api.getGuestLiveApproval).mockResolvedValueOnce({
      status: "changed_since_approved",
      can_approve: true,
      reviewer_role: "commenter",
      reviewer_label: "Guest",
      approved_edit_head_id: "h1",
      approved_at: "2026-12-17T00:00:00Z",
      current_edit_head_id: "h2",
    });
    act(() => noteLiveApprovalChanged(key));
    await vi.waitFor(() =>
      expect(result.current?.status).toBe("changed_since_approved"),
    );

    // 1-tap Re-approve.
    vi.mocked(api.approveGuestLiveReview).mockResolvedValueOnce({
      status: "approved",
      can_approve: true,
      reviewer_role: "commenter",
      reviewer_label: "Guest",
      approved_edit_head_id: "h2",
      approved_at: "2026-12-17T00:02:00Z",
      current_edit_head_id: "h2",
    });
    act(() => {
      if (result.current?.kind === "guest") result.current.onApprove();
    });
    await vi.waitFor(() => expect(result.current?.status).toBe("approved"));
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Re-approved the updated cut.",
    );

    // Withdraw.
    vi.mocked(api.clearGuestLiveApproval).mockResolvedValueOnce({
      status: "none",
      can_approve: true,
      reviewer_role: "commenter",
      reviewer_label: null,
      approved_edit_head_id: null,
      approved_at: null,
      current_edit_head_id: "h2",
    });
    act(() => {
      if (result.current?.kind === "guest") result.current.onClear();
    });
    await vi.waitFor(() => expect(result.current?.status).toBe("none"));
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Approval withdrawn.",
    );
  });

  it("stays hidden for pinned/frozen review links, offline saved copies, and Viewer links with no approval", async () => {
    const key = shareProjectKey("tok");
    const proj = minimalProject({ tracks: [sampleTrack({ id: "host" })] });

    // Pinned/frozen review link -> never fetches.
    rememberFrozenReview("tok", true);
    useDawStore
      .getState()
      .hydrate(key, proj, "comment", [
        "play",
        "view",
        "comment",
        "reply",
        "action",
        "suggest",
      ]);
    const frozen = renderHook(() => useLiveApproval(true));
    expect(frozen.result.current).toBeNull();
    expect(api.getGuestLiveApproval).not.toHaveBeenCalled();
    frozen.unmount();

    // Offline saved copy (shareCapabilities === null) -> never fetches.
    rememberFrozenReview("tok", false);
    useDawStore.getState().hydrate(key, proj, "view", null);
    const saved = renderHook(() => useLiveApproval(true));
    expect(saved.result.current).toBeNull();
    expect(api.getGuestLiveApproval).not.toHaveBeenCalled();
    saved.unmount();

    // Unpinned Viewer with status=none stays hidden (no dead Approve button).
    useDawStore.getState().hydrate(key, proj, "view", ["play", "view"]);
    vi.mocked(api.getGuestLiveApproval).mockResolvedValueOnce({
      status: "none",
      can_approve: false,
      reviewer_role: "viewer",
      reviewer_label: null,
      approved_edit_head_id: null,
      approved_at: null,
      current_edit_head_id: "h1",
    });
    const viewer = renderHook(() => useLiveApproval(true));
    await vi.waitFor(() =>
      expect(api.getGuestLiveApproval).toHaveBeenCalledTimes(1),
    );
    expect(viewer.result.current).toBeNull();
    viewer.unmount();
  });

  it("stays hidden on host until an approval exists, updates live via WS, and clears cleanly", async () => {
    const hostPath = "/tmp/live-approval/episode.sharecut";
    useDawStore
      .getState()
      .hydrate(
        hostPath,
        minimalProject({ tracks: [sampleTrack({ id: "host" })] }),
      );

    vi.mocked(api.getHostLiveApprovals).mockResolvedValueOnce({
      status: "none",
      current_edit_head_id: "h1",
      approved_count: 0,
      changed_count: 0,
      approvals: [],
    });
    const { result } = renderHook(() => useLiveApproval(false));
    await vi.waitFor(() =>
      expect(api.getHostLiveApprovals).toHaveBeenCalledTimes(1),
    );
    expect(result.current).toBeNull();

    vi.mocked(api.getHostLiveApprovals).mockResolvedValueOnce({
      status: "approved",
      current_edit_head_id: "h1",
      approved_count: 1,
      changed_count: 0,
      approvals: [
        {
          share_id: "s1",
          reviewer_label: "Sam",
          reviewer_role: "commenter",
          status: "approved",
          approved_edit_head_id: "h1",
          approved_at: "2026-12-17T00:00:00Z",
        },
      ],
    });
    act(() => noteLiveApprovalChanged(hostPath));
    await vi.waitFor(() => expect(result.current?.kind).toBe("host"));
    expect(result.current?.status).toBe("approved");

    vi.mocked(api.clearHostLiveApprovals).mockResolvedValueOnce({
      status: "none",
      current_edit_head_id: "h1",
      approved_count: 0,
      changed_count: 0,
      approvals: [],
      cleared: 1,
    });
    act(() => {
      if (result.current?.kind === "host") result.current.onClear();
    });
    await vi.waitFor(() => expect(result.current).toBeNull());
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Cleared live approval.",
    );
  });
});
