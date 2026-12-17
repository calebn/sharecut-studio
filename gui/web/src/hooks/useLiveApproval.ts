import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useShallow } from "zustand/react/shallow";
import {
  approveGuestLiveReview,
  clearGuestLiveApproval,
  clearHostLiveApprovals,
  type GuestLiveApprovalResponse,
  getGuestLiveApproval,
  getHostLiveApprovals,
  type HostLiveApprovalResponse,
} from "../api/liveApproval";
import { isGuestSession, isShareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { useLiveApprovalRevision } from "../state/liveApprovalSync";
import { useReadsSavedCopy } from "../state/savedCopy";
import type { ProjectView } from "../types/project";
import { ApiError, isAbortError } from "../utils/apiError";
import { sessionDisplayName } from "../utils/commentAuthor";
import { toastCopy } from "../utils/toastCatalog";

export type LiveApprovalModel =
  | {
      kind: "guest";
      status: GuestLiveApprovalResponse["status"];
      canApprove: boolean;
      reviewerLabel: string | null;
      busy: boolean;
      onApprove: () => void;
      onClear: () => void;
    }
  | {
      kind: "host";
      status: HostLiveApprovalResponse["status"];
      approvedCount: number;
      changedCount: number;
      approvals: HostLiveApprovalResponse["approvals"];
      busy: boolean;
      onClear: (shareId?: string) => void;
    };

function projectRevisionKey(project: ProjectView | null): string {
  if (!project) return "";
  return `${project.history.head_id ?? ""}|${project.timeline_duration_sec ?? ""}|${project.clips?.clip_count ?? 0}|${project.tracks.map((t) => `${t.id}:${t.gain_db}:${t.fader_db ?? 0}:${t.muted}`).join(",")}|${project.envelopes?.length ?? 0}`;
}

export function useLiveApproval(guestShare = false): LiveApprovalModel | null {
  const { project, projectPath, guestMode, frozenReview } = useDawStore(
    useShallow((s) => ({
      project: s.project,
      projectPath: s.projectPath,
      guestMode: s.guestMode,
      frozenReview: s.frozenReview,
    })),
  );
  const readsSavedCopy = useReadsSavedCopy();
  const guest = isGuestSession(projectPath, guestMode, guestShare);
  const enabled =
    Boolean(projectPath) &&
    project !== null &&
    (!guest ||
      (isShareProjectKey(projectPath) && !frozenReview && !readsSavedCopy));
  const wsRevision = useLiveApprovalRevision(enabled ? projectPath : null);
  const projectKey = useMemo(() => projectRevisionKey(project), [project]);

  const [hostState, setHostState] = useState<HostLiveApprovalResponse | null>(
    null,
  );
  const [guestState, setGuestState] =
    useState<GuestLiveApprovalResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const scopeRef = useRef("");
  scopeRef.current = `${projectPath}|${guest ? "guest" : "host"}`;

  useEffect(() => {
    if (!enabled) {
      setHostState(null);
      setGuestState(null);
      return;
    }
    const controller = new AbortController();
    const expectedScope = `${projectPath}|${guest ? "guest" : "host"}`;
    const run = async () => {
      try {
        if (guest) {
          const next = await getGuestLiveApproval(
            projectPath,
            controller.signal,
          );
          if (
            !controller.signal.aborted &&
            scopeRef.current === expectedScope
          ) {
            setGuestState(next);
          }
        } else {
          const next = await getHostLiveApprovals(
            projectPath,
            controller.signal,
          );
          if (
            !controller.signal.aborted &&
            scopeRef.current === expectedScope
          ) {
            setHostState(next);
          }
        }
      } catch (error) {
        if (isAbortError(error)) return;
        if (
          error instanceof ApiError &&
          (error.code === "live_approval_pinned_link" ||
            error.code === "live_approval_unavailable")
        ) {
          if (scopeRef.current === expectedScope) {
            setGuestState(null);
            setHostState(null);
          }
        }
      }
    };
    void run();
    return () => controller.abort();
  }, [enabled, guest, projectPath, wsRevision, projectKey]);

  const onGuestApprove = useCallback(() => {
    if (!enabled || !guest || busy) return;
    const expectedScope = scopeRef.current;
    const wasChanged = guestState?.status === "changed_since_approved";
    setBusy(true);
    void approveGuestLiveReview(projectPath, sessionDisplayName("guest"))
      .then((next) => {
        if (scopeRef.current !== expectedScope) return;
        setGuestState(next);
        useDawStore
          .getState()
          .announceStatus(
            toastCopy(wasChanged ? "approval.reapproved" : "approval.approved"),
          );
      })
      .catch((error: unknown) => {
        const detail =
          error instanceof Error ? error.message : "Try again in a moment.";
        useDawStore
          .getState()
          .announceStatus(toastCopy("approval.failed", detail), {
            tone: "error",
          });
      })
      .finally(() => {
        if (scopeRef.current === expectedScope) setBusy(false);
      });
  }, [enabled, guest, busy, guestState?.status, projectPath]);

  const onGuestClear = useCallback(() => {
    if (!enabled || !guest || busy) return;
    const expectedScope = scopeRef.current;
    setBusy(true);
    void clearGuestLiveApproval(projectPath)
      .then((next) => {
        if (scopeRef.current !== expectedScope) return;
        setGuestState(next);
        useDawStore.getState().announceStatus(toastCopy("approval.cleared"));
      })
      .catch((error: unknown) => {
        const detail =
          error instanceof Error ? error.message : "Try again in a moment.";
        useDawStore
          .getState()
          .announceStatus(toastCopy("approval.failed", detail), {
            tone: "error",
          });
      })
      .finally(() => {
        if (scopeRef.current === expectedScope) setBusy(false);
      });
  }, [enabled, guest, busy, projectPath]);

  const onHostClear = useCallback(
    (shareId?: string) => {
      if (!enabled || guest || busy) return;
      const expectedScope = scopeRef.current;
      setBusy(true);
      void clearHostLiveApprovals(projectPath, shareId)
        .then((next) => {
          if (scopeRef.current !== expectedScope) return;
          setHostState(next);
          useDawStore
            .getState()
            .announceStatus(toastCopy("approval.hostCleared"));
        })
        .catch((error: unknown) => {
          const detail =
            error instanceof Error ? error.message : "Try again in a moment.";
          useDawStore
            .getState()
            .announceStatus(toastCopy("approval.failed", detail), {
              tone: "error",
            });
        })
        .finally(() => {
          if (scopeRef.current === expectedScope) setBusy(false);
        });
    },
    [enabled, guest, busy, projectPath],
  );

  if (!enabled) return null;

  if (guest) {
    if (
      !guestState ||
      (guestState.status !== "none" &&
        guestState.status !== "approved" &&
        guestState.status !== "changed_since_approved") ||
      typeof guestState.can_approve !== "boolean"
    ) {
      return null;
    }
    if (!guestState.can_approve && guestState.status === "none") return null;
    return {
      kind: "guest",
      status: guestState.status,
      canApprove: guestState.can_approve,
      reviewerLabel: guestState.reviewer_label ?? null,
      busy,
      onApprove: onGuestApprove,
      onClear: onGuestClear,
    };
  }

  if (
    !hostState ||
    (hostState.status !== "approved" &&
      hostState.status !== "changed_since_approved") ||
    !Array.isArray(hostState.approvals) ||
    hostState.approvals.length === 0
  ) {
    return null;
  }
  return {
    kind: "host",
    status: hostState.status,
    approvedCount: hostState.approved_count,
    changedCount: hostState.changed_count,
    approvals: hostState.approvals,
    busy,
    onClear: onHostClear,
  };
}
