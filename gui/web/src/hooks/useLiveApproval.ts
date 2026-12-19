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
  type LiveApprovalChangedBand,
} from "../api";
import { isGuestSession, isShareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import {
  readGuestLiveApprovalSeed,
  rememberGuestLiveApproval,
  useLiveApprovalRevision,
} from "../state/liveApprovalSync";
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
      pinned?: boolean;
      versionId?: string | null;
      versionLabel?: string | null;
      changedBands?: LiveApprovalChangedBand[];
      busy: boolean;
      onApprove: () => void;
      onClear: () => void;
    }
  | {
      kind: "host";
      status: HostLiveApprovalResponse["status"];
      approvedCount: number;
      changedCount: number;
      changedBands?: LiveApprovalChangedBand[];
      approvals: HostLiveApprovalResponse["approvals"];
      busy: boolean;
      onClear: (shareId?: string) => void;
    };

type ScopedHostState = {
  scope: string;
  data: HostLiveApprovalResponse;
};

type ScopedGuestState = {
  scope: string;
  data: GuestLiveApprovalResponse;
};

function projectRevisionKey(project: ProjectView | null): string {
  if (!project) return "";
  return `${project.history.head_id ?? ""}|${project.timeline_duration_sec ?? ""}|${project.clips?.clip_count ?? 0}|${project.tracks.map((t) => `${t.id}:${t.gain_db}:${t.fader_db ?? 0}:${t.muted}`).join(",")}|${project.envelopes?.length ?? 0}`;
}

export function useLiveApproval(guestShare = false): LiveApprovalModel | null {
  const { project, projectPath, guestMode } = useDawStore(
    useShallow((s) => ({
      project: s.project,
      projectPath: s.projectPath,
      guestMode: s.guestMode,
    })),
  );
  const readsSavedCopy = useReadsSavedCopy();
  const guest = isGuestSession(projectPath, guestMode, guestShare);
  const enabled =
    Boolean(projectPath) &&
    project !== null &&
    (!guest || (isShareProjectKey(projectPath) && !readsSavedCopy));
  const wsRevision = useLiveApprovalRevision(enabled ? projectPath : null);
  const projectKey = useMemo(() => projectRevisionKey(project), [project]);

  const guestSeedKey = guest ? `${projectPath}|${guestMode ?? "view"}` : null;
  const currentScope = `${projectPath}|${guest ? "guest" : "host"}`;
  const [hostEntry, setHostEntry] = useState<ScopedHostState | null>(null);
  const [guestEntry, setGuestEntry] = useState<ScopedGuestState | null>(null);
  const [unsupportedScope, setUnsupportedScope] = useState<string | null>(null);
  const [busyScope, setBusyScope] = useState<string | null>(null);

  const scopeRef = useRef(currentScope);
  scopeRef.current = currentScope;
  // Monotonic sequence bumped on every scope change, GET start, and write so an
  // older in-flight GET can never clobber a newer approve/clear mutation result.
  const requestSeqRef = useRef(0);
  // Tracks the latest in-flight write so a concurrent WS-triggered GET never
  // leaves the busy indicator stuck after the write settles.
  const activeWriteRef = useRef(0);

  useEffect(() => {
    requestSeqRef.current += 1;
    activeWriteRef.current += 1;
    setBusyScope(null);
  }, [currentScope]);

  const isUnsupported = unsupportedScope === currentScope;
  const busy = busyScope === currentScope;

  useEffect(() => {
    if (!enabled || isUnsupported) {
      return;
    }
    const controller = new AbortController();
    const expectedScope = currentScope;
    const reqSeq = ++requestSeqRef.current;
    const run = async () => {
      try {
        if (guest) {
          const next = await getGuestLiveApproval(
            projectPath,
            controller.signal,
          );
          if (
            !controller.signal.aborted &&
            scopeRef.current === expectedScope &&
            requestSeqRef.current === reqSeq
          ) {
            rememberGuestLiveApproval(guestSeedKey, next);
            setGuestEntry({ scope: expectedScope, data: next });
          }
        } else {
          const next = await getHostLiveApprovals(
            projectPath,
            controller.signal,
          );
          if (
            !controller.signal.aborted &&
            scopeRef.current === expectedScope &&
            requestSeqRef.current === reqSeq
          ) {
            setHostEntry({ scope: expectedScope, data: next });
          }
        }
      } catch (error) {
        if (isAbortError(error)) return;
        if (
          error instanceof ApiError &&
          error.code === "live_approval_unavailable"
        ) {
          if (scopeRef.current === expectedScope) {
            if (guest) rememberGuestLiveApproval(guestSeedKey, null);
            setUnsupportedScope(expectedScope);
            setGuestEntry(null);
            setHostEntry(null);
          }
        }
      }
    };
    void run();
    return () => controller.abort();
  }, [
    enabled,
    isUnsupported,
    guest,
    projectPath,
    guestSeedKey,
    currentScope,
    wsRevision,
    projectKey,
  ]);

  const seededGuest = readGuestLiveApprovalSeed(guestSeedKey);
  const guestState =
    guestEntry && guestEntry.scope === currentScope
      ? guestEntry.data
      : seededGuest;
  const hostState =
    hostEntry && hostEntry.scope === currentScope ? hostEntry.data : null;

  const onGuestApprove = useCallback(() => {
    if (!enabled || !guest || busy || isUnsupported) return;
    const expectedScope = scopeRef.current;
    const wasChanged = guestState?.status === "changed_since_approved";
    const mutationSeq = ++requestSeqRef.current;
    const writeId = ++activeWriteRef.current;
    setBusyScope(expectedScope);
    void approveGuestLiveReview(projectPath, sessionDisplayName("guest"))
      .then((next) => {
        if (scopeRef.current !== expectedScope) return;
        if (requestSeqRef.current === mutationSeq) {
          rememberGuestLiveApproval(guestSeedKey, next);
          setGuestEntry({ scope: expectedScope, data: next });
        }
        useDawStore
          .getState()
          .announceStatus(
            toastCopy(wasChanged ? "approval.reapproved" : "approval.approved"),
          );
      })
      .catch((error: unknown) => {
        if (scopeRef.current !== expectedScope) return;
        const detail =
          error instanceof Error ? error.message : "Try again in a moment.";
        useDawStore
          .getState()
          .announceStatus(toastCopy("approval.failed", detail), {
            tone: "error",
          });
      })
      .finally(() => {
        if (
          scopeRef.current === expectedScope &&
          activeWriteRef.current === writeId
        ) {
          setBusyScope(null);
        }
      });
  }, [
    enabled,
    guest,
    guestSeedKey,
    busy,
    isUnsupported,
    guestState?.status,
    projectPath,
  ]);

  const onGuestClear = useCallback(() => {
    if (!enabled || !guest || busy || isUnsupported) return;
    const expectedScope = scopeRef.current;
    const mutationSeq = ++requestSeqRef.current;
    const writeId = ++activeWriteRef.current;
    setBusyScope(expectedScope);
    void clearGuestLiveApproval(projectPath)
      .then((next) => {
        if (scopeRef.current !== expectedScope) return;
        if (requestSeqRef.current === mutationSeq) {
          rememberGuestLiveApproval(guestSeedKey, next);
          setGuestEntry({ scope: expectedScope, data: next });
        }
        useDawStore.getState().announceStatus(toastCopy("approval.cleared"));
      })
      .catch((error: unknown) => {
        if (scopeRef.current !== expectedScope) return;
        const detail =
          error instanceof Error ? error.message : "Try again in a moment.";
        useDawStore
          .getState()
          .announceStatus(toastCopy("approval.failed", detail), {
            tone: "error",
          });
      })
      .finally(() => {
        if (
          scopeRef.current === expectedScope &&
          activeWriteRef.current === writeId
        ) {
          setBusyScope(null);
        }
      });
  }, [enabled, guest, guestSeedKey, busy, isUnsupported, projectPath]);

  const onHostClear = useCallback(
    (shareId?: string) => {
      if (!enabled || guest || busy) return;
      const expectedScope = scopeRef.current;
      const mutationSeq = ++requestSeqRef.current;
      const writeId = ++activeWriteRef.current;
      setBusyScope(expectedScope);
      void clearHostLiveApprovals(projectPath, shareId)
        .then((next) => {
          if (scopeRef.current !== expectedScope) return;
          if (requestSeqRef.current === mutationSeq) {
            setHostEntry({ scope: expectedScope, data: next });
          }
          useDawStore
            .getState()
            .announceStatus(toastCopy("approval.hostCleared"));
        })
        .catch((error: unknown) => {
          if (scopeRef.current !== expectedScope) return;
          const detail =
            error instanceof Error ? error.message : "Try again in a moment.";
          useDawStore
            .getState()
            .announceStatus(toastCopy("approval.failed", detail), {
              tone: "error",
            });
        })
        .finally(() => {
          if (
            scopeRef.current === expectedScope &&
            activeWriteRef.current === writeId
          ) {
            setBusyScope(null);
          }
        });
    },
    [enabled, guest, busy, projectPath],
  );

  if (!enabled || isUnsupported) return null;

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
      pinned: Boolean(guestState.pinned),
      versionId: guestState.version_id ?? null,
      versionLabel: guestState.version_label ?? null,
      changedBands: guestState.changed_bands ?? [],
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
    changedBands: hostState.changed_bands ?? [],
    approvals: hostState.approvals,
    busy,
    onClear: onHostClear,
  };
}
