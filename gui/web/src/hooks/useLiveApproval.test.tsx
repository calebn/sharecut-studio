import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api/liveApproval";
import { rememberFrozenReview } from "../frozenReview";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import {
  noteLiveApprovalChanged,
  rememberGuestLiveApproval,
} from "../state/liveApprovalSync";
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

  it("supports pinned/frozen review links while staying hidden for Deliver Listen links, offline saved copies, and Viewer links with no approval", async () => {
    const key = shareProjectKey("tok");
    const proj = minimalProject({ tracks: [sampleTrack({ id: "host" })] });

    // Pinned/frozen review link -> fetches and surfaces pinned version approval + changed_bands.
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
    vi.mocked(api.getGuestLiveApproval).mockResolvedValueOnce({
      status: "changed_since_approved",
      can_approve: true,
      reviewer_role: "commenter",
      reviewer_label: "Alex",
      approved_edit_head_id: "h1",
      approved_at: "2026-12-17T00:00:00Z",
      current_edit_head_id: "h2",
      pinned: true,
      version_id: "v1",
      version_label: "Cut 1",
      changed_bands: [
        {
          track_id: "host",
          track_label: "Host",
          kind: "audio",
          source_id: "src-1",
          source: "raw/host.wav",
          source_intervals: [[2, 4]],
          summary: "Host · raw/host.wav 0:02-0:04",
        },
      ],
    });
    const frozen = renderHook(() => useLiveApproval(true));
    await vi.waitFor(() =>
      expect(frozen.result.current).toMatchObject({
        kind: "guest",
        status: "changed_since_approved",
        canApprove: true,
        pinned: true,
        versionId: "v1",
        versionLabel: "Cut 1",
        changedBands: [{ summary: "Host · raw/host.wav 0:02-0:04" }],
      }),
    );
    expect(api.getGuestLiveApproval).toHaveBeenCalledTimes(1);
    frozen.unmount();
    vi.mocked(api.getGuestLiveApproval).mockClear();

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

  it("isolates approval state across episode switches, ignores stale GETs after mutation, and latches Deliver Listen 403 links", async () => {
    const { ApiError } = await import("../utils/apiError");
    const epA = "/tmp/live-approval/ep-a/episode.sharecut";
    const epB = "/tmp/live-approval/ep-b/episode.sharecut";
    const proj = minimalProject({ tracks: [sampleTrack({ id: "host" })] });

    // Episode A is approved on host.
    useDawStore.getState().hydrate(epA, proj);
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
    const hostHook = renderHook(() => useLiveApproval(false));
    await vi.waitFor(() => expect(hostHook.result.current?.kind).toBe("host"));

    // Switch directly to Episode B whose GET fails (5xx): Episode A's bar must NEVER leak.
    vi.mocked(api.getHostLiveApprovals).mockRejectedValueOnce(
      new Error("500 internal error"),
    );
    act(() => {
      useDawStore.getState().hydrate(epB, proj);
    });
    expect(hostHook.result.current).toBeNull();
    await vi.waitFor(() =>
      expect(api.getHostLiveApprovals).toHaveBeenCalledTimes(2),
    );
    expect(hostHook.result.current).toBeNull();
    hostHook.unmount();

    // Slow GET started before onApprove must not overwrite the newer mutation state.
    const key = shareProjectKey("race-tok");
    rememberFrozenReview("race-tok", false);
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

    let resolveSlowGet!: (v: api.GuestLiveApprovalResponse) => void;
    vi.mocked(api.getGuestLiveApproval)
      .mockResolvedValueOnce({
        status: "none",
        can_approve: true,
        reviewer_role: "commenter",
        reviewer_label: null,
        approved_edit_head_id: null,
        approved_at: null,
        current_edit_head_id: "h1",
      })
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveSlowGet = resolve;
          }),
      );
    vi.mocked(api.approveGuestLiveReview).mockResolvedValueOnce({
      status: "approved",
      can_approve: true,
      reviewer_role: "commenter",
      reviewer_label: "Sam",
      approved_edit_head_id: "h1",
      approved_at: "2026-12-17T00:00:00Z",
      current_edit_head_id: "h1",
    });

    const raceHook = renderHook(() => useLiveApproval(true));
    await vi.waitFor(() =>
      expect(raceHook.result.current?.status).toBe("none"),
    );
    // Start a slow background GET via WS event, then approve before the GET settles.
    act(() => noteLiveApprovalChanged(key));
    await vi.waitFor(() =>
      expect(api.getGuestLiveApproval).toHaveBeenCalledTimes(2),
    );
    act(() => {
      if (raceHook.result.current?.kind === "guest") {
        raceHook.result.current.onApprove();
      }
    });
    await vi.waitFor(() =>
      expect(raceHook.result.current?.status).toBe("approved"),
    );
    // Now resolve the older GET with status="none" -> must be ignored!
    await act(async () => {
      resolveSlowGet({
        status: "none",
        can_approve: true,
        reviewer_role: "commenter",
        reviewer_label: null,
        approved_edit_head_id: null,
        approved_at: null,
        current_edit_head_id: "h1",
      });
      await Promise.resolve();
    });
    expect(raceHook.result.current?.status).toBe("approved");
    raceHook.unmount();

    // Deliver Listen link (403 live_approval_unavailable) latches and stops polling on edits.
    vi.mocked(api.getGuestLiveApproval).mockClear();
    const listenKey = shareProjectKey("listen-tok");
    rememberFrozenReview("listen-tok", true);
    useDawStore.getState().hydrate(listenKey, proj, "view", ["play", "view"]);
    vi.mocked(api.getGuestLiveApproval).mockRejectedValueOnce(
      new ApiError(
        "Episode approval is available only on review links.",
        "live_approval_unavailable",
        403,
      ),
    );
    const listenHook = renderHook(() => useLiveApproval(true));
    await vi.waitFor(() =>
      expect(api.getGuestLiveApproval).toHaveBeenCalledTimes(1),
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(listenHook.result.current).toBeNull();
    // Simulate a project edit (track gain change) -> must NOT re-poll 403.
    act(() => {
      useDawStore.getState().hydrate(
        listenKey,
        minimalProject({
          tracks: [sampleTrack({ id: "host", gain_db: 2 })],
        }),
        "view",
        ["play", "view"],
      );
    });
    await Promise.resolve();
    expect(api.getGuestLiveApproval).toHaveBeenCalledTimes(1);
    listenHook.unmount();
  });

  it("renders bootstrapped guest live approval synchronously on first ready frame", async () => {
    const seededKey = shareProjectKey("boot-tok");
    let resolveGet!: (v: api.GuestLiveApprovalResponse) => void;
    vi.mocked(api.getGuestLiveApproval).mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveGet = resolve;
        }),
    );

    rememberGuestLiveApproval(`${seededKey}|comment`, {
      status: "none",
      can_approve: true,
      reviewer_role: "commenter",
      reviewer_label: null,
      approved_edit_head_id: null,
      approved_at: null,
      current_edit_head_id: "h1",
      pinned: false,
      version_id: null,
      version_label: null,
      changed_bands: [],
    });
    useDawStore
      .getState()
      .hydrate(
        seededKey,
        minimalProject({ tracks: [sampleTrack({ id: "host" })] }),
        "comment",
        ["play", "view", "comment"],
      );

    const { result, unmount } = renderHook(() => useLiveApproval(true));
    // Available immediately on first render before GET /api/review/{token}/approval settles.
    expect(result.current?.kind).toBe("guest");
    expect(result.current?.status).toBe("none");

    await act(async () => {
      resolveGet({
        status: "approved",
        can_approve: true,
        reviewer_role: "commenter",
        reviewer_label: "Guest",
        approved_edit_head_id: "h1",
        approved_at: "2026-12-19T00:00:00Z",
        current_edit_head_id: "h1",
        pinned: false,
        version_id: null,
        version_label: null,
        changed_bands: [],
      });
      await Promise.resolve();
    });
    expect(result.current?.status).toBe("approved");
    unmount();
  });
});
