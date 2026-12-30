import {
  type Dispatch,
  type MutableRefObject,
  type SetStateAction,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
} from "react";
import { useHasFeature } from "../../extensions/FeaturesContext";
import {
  FEATURE_SHARE_UI_MENU,
  FEATURE_TUNNEL_STATUS,
} from "../../extensions/features";
import {
  SHARE_DEFAULTS,
  type ShareChoices,
  type ShareCopiedKey,
  type ShareCreateRecovery,
  type ShareLinkWarning,
} from "../../stages/deliver/shareLogic";
import { useDawStore } from "../../state/dawStore";
import { UNDO_STILL_OPEN } from "../../state/shareUndoOpen";
import type { HostShareRow } from "../../types/shares";
import {
  type EndFocus,
  useEndFocusReturn,
  useWholeLinkCopy,
} from "./shareListeners";
import {
  type Carry,
  type CreateRequest,
  type Owner,
  type Scope,
  sharesShown,
  useAnnounceAfterVisit,
} from "./shareVisit";
import { useTunnelStatus } from "./useTunnelStatus";
import { useVideoBudgetNotice } from "./useVideoBudgetNotice";

type SetState<T> = Dispatch<SetStateAction<T>>;

/** Provides project/visit scope predicates tied to mount and visit-generation refs. */
export function useShareScope(
  mountedRef: MutableRefObject<boolean>,
  generationRef: MutableRefObject<number>,
) {
  const scopeNow = useCallback((): Scope => {
    const s = useDawStore.getState();
    return {
      projectPath: s.projectPath ?? "",
      projectEpoch: s.projectEpoch,
      generation: generationRef.current,
    };
  }, [generationRef]);

  const isSameProject = useCallback(
    (scope: Scope): boolean => {
      const s = useDawStore.getState();
      return (
        mountedRef.current &&
        scope.projectPath === s.projectPath &&
        scope.projectEpoch === s.projectEpoch &&
        s.project !== null
      );
    },
    [mountedRef],
  );

  const isCurrent = useCallback(
    (scope: Scope): boolean =>
      isSameProject(scope) &&
      scope.generation === generationRef.current &&
      sharesShown(useDawStore.getState()),
    [generationRef, isSameProject],
  );

  return { scopeNow, isSameProject, isCurrent };
}

export type UseShareFlowLifecycleParams = {
  projectPath: string | null;
  projectEpoch: number;
  onDeliver: boolean;
  busy: boolean;
  blockedKey: ShareCopiedKey | null;
  blockedLabelRef: MutableRefObject<string>;
  latestCopyStartRef: MutableRefObject<number>;
  rows: readonly HostShareRow[];
  mountedRef: MutableRefObject<boolean>;
  generationRef: MutableRefObject<number>;
  loadGenerationRef: MutableRefObject<number>;
  busyOwnerRef: MutableRefObject<Owner | null>;
  staleRequestRef: MutableRefObject<CreateRequest | null>;
  endFocusRef: MutableRefObject<EndFocus | null>;
  scopeNow: () => Scope;
  isSameProject: (scope: Scope) => boolean;
  isCurrent: (scope: Scope) => boolean;
  resetCopyState: () => void;
  clearCopiedTimer: () => void;
  clearBlocked: () => void;
  markCopied: (key: ShareCopiedKey) => void;
  announce: (message: string) => void;
  load: (scope: Scope) => Promise<void>;
  setBusy: SetState<boolean>;
  setCreatingReview: SetState<boolean>;
  setListenAction: SetState<"making" | "updating" | null>;
  setError: SetState<string | null>;
  setStatus: SetState<string | null>;
  setLinkWarning: SetState<ShareLinkWarning | null>;
  setRecovery: SetState<ShareCreateRecovery>;
  setRefreshFor: SetState<{ choices: ShareChoices; listen: boolean } | null>;
  setChoices: SetState<ShareChoices>;
  setRows: SetState<readonly HostShareRow[]>;
  setLoaded: SetState<boolean>;
  setListFailed: SetState<boolean>;
};

/**
 * Manages visit/project resets, carried announcements, focus restoration,
 * clipboard-blocked hand-copy detection, tunnel status polling, and window-focus reloads.
 */
export function useShareFlowLifecycle({
  projectPath,
  projectEpoch,
  onDeliver,
  busy,
  blockedKey,
  blockedLabelRef,
  latestCopyStartRef,
  rows,
  mountedRef,
  generationRef,
  loadGenerationRef,
  busyOwnerRef,
  staleRequestRef,
  endFocusRef,
  scopeNow,
  isSameProject,
  isCurrent,
  resetCopyState,
  clearCopiedTimer,
  clearBlocked,
  markCopied,
  announce,
  load,
  setBusy,
  setCreatingReview,
  setListenAction,
  setError,
  setStatus,
  setLinkWarning,
  setRecovery,
  setRefreshFor,
  setChoices,
  setRows,
  setLoaded,
  setListFailed,
}: UseShareFlowLifecycleParams) {
  const seenRef = useRef({ projectPath, projectEpoch, onDeliver });

  /** Lists again after a result the visit that made it no longer shows, when the same project is back on Deliver. */
  const relist = useCallback(
    (scope: Scope) => {
      const s = useDawStore.getState();
      if (
        mountedRef.current &&
        scope.projectPath === s.projectPath &&
        scope.projectEpoch === s.projectEpoch &&
        s.project !== null &&
        sharesShown(s)
      ) {
        void load(scopeNow());
      }
    },
    [load, mountedRef, scopeNow],
  );

  const applyCarry = useCallback(
    ({ warning, notes, recovery: stale }: Carry) => {
      if (warning) setLinkWarning((on) => on ?? warning);
      if (notes?.length) {
        setError((now) => [now, ...notes].filter(Boolean).join(" "));
      }
      if (!stale || staleRequestRef.current !== null) return;
      staleRequestRef.current = { ...stale.request, scope: scopeNow() };
      setRefreshFor({
        choices: stale.request.choices,
        listen: stale.request.listen,
      });
      setRecovery({
        kind: "needs_refresh",
        message: stale.message,
        refreshError: null,
      });
    },
    [
      scopeNow,
      setError,
      setLinkWarning,
      setRecovery,
      setRefreshFor,
      staleRequestRef,
    ],
  );

  const idle = useCallback(() => busyOwnerRef.current === null, [busyOwnerRef]);

  const { announceAfterVisit, takeCarry } = useAnnounceAfterVisit({
    isSameProject,
    relist,
    latestStart: latestCopyStartRef,
    apply: applyCarry,
    idle,
  });

  const begin = useCallback(
    (scope: Scope, kind: Owner["kind"] = "visit"): Owner | null => {
      if (!isCurrent(scope) || busyOwnerRef.current !== null) return null;
      const owner: Owner = { scope, kind };
      busyOwnerRef.current = owner;
      setBusy(true);
      setCreatingReview(kind === "create-review");
      setError(null);
      setStatus(null);
      setLinkWarning(null);
      clearBlocked();
      return owner;
    },
    [
      busyOwnerRef,
      clearBlocked,
      isCurrent,
      setBusy,
      setCreatingReview,
      setError,
      setLinkWarning,
      setStatus,
    ],
  );

  const finish = useCallback(
    (owner: Owner) => {
      if (busyOwnerRef.current !== owner) return;
      busyOwnerRef.current = null;
      if (isSameProject(owner.scope)) {
        setBusy(false);
        setCreatingReview(false);
        setListenAction(null);
      }
    },
    [busyOwnerRef, isSameProject, setBusy, setCreatingReview, setListenAction],
  );

  // Leaving the surface ends the visit. An accepted end belongs to the project.
  useLayoutEffect(() => {
    const before = seenRef.current;
    if (
      before.projectPath === projectPath &&
      before.projectEpoch === projectEpoch &&
      before.onDeliver === onDeliver
    ) {
      return;
    }
    const sameProject =
      before.projectPath === projectPath &&
      before.projectEpoch === projectEpoch;
    seenRef.current = { projectPath, projectEpoch, onDeliver };
    generationRef.current += 1;
    loadGenerationRef.current += 1;
    if (!sameProject || busyOwnerRef.current?.kind !== "end")
      busyOwnerRef.current = null;
    endFocusRef.current = null;
    staleRequestRef.current = null;
    setBusy(busyOwnerRef.current !== null);
    setCreatingReview(false);
    setListenAction(null);
    setError(null);
    setStatus(null);
    setLinkWarning(null);
    resetCopyState();
    setRecovery({ kind: "idle" });
    setRefreshFor(null);
    setChoices(SHARE_DEFAULTS);
    if (!sameProject) {
      setRows([]);
      setLoaded(false);
      setListFailed(false);
    } else if (onDeliver) {
      const carried = takeCarry();
      if (carried) applyCarry(carried);
    }
  }, [
    applyCarry,
    busyOwnerRef,
    endFocusRef,
    generationRef,
    loadGenerationRef,
    onDeliver,
    projectEpoch,
    projectPath,
    resetCopyState,
    setBusy,
    setChoices,
    setCreatingReview,
    setError,
    setLinkWarning,
    setListFailed,
    setListenAction,
    setLoaded,
    setRecovery,
    setRefreshFor,
    setRows,
    setStatus,
    staleRequestRef,
    takeCarry,
  ]);

  useEffect(() => {
    if (busy || !onDeliver) return;
    const carried = takeCarry();
    if (carried) applyCarry(carried);
  }, [busy, onDeliver, takeCarry, applyCarry]);

  useEndFocusReturn(endFocusRef, rows);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearCopiedTimer();
      clearBlocked();
      generationRef.current += 1;
      loadGenerationRef.current += 1;
      busyOwnerRef.current = null;
    };
  }, [
    busyOwnerRef,
    clearBlocked,
    clearCopiedTimer,
    generationRef,
    loadGenerationRef,
    mountedRef,
  ]);

  useWholeLinkCopy(blockedKey, (key) => {
    markCopied(key);
    announce(`${blockedLabelRef.current} copied`);
  });

  const reload = useCallback(() => void load(scopeNow()), [load, scopeNow]);

  // One poller and one list for every surface: the links are listed again, and
  // online sharing is polled, while Deliver or the Invite sheet shows them.
  const shareOffered = useHasFeature(FEATURE_SHARE_UI_MENU);
  const tunnelOffered = useHasFeature(FEATURE_TUNNEL_STATUS);
  const tunnelPolled = shareOffered && tunnelOffered && onDeliver;
  const { status: tunnel, unreadable: tunnelUnreadable } =
    useTunnelStatus(tunnelPolled);
  useVideoBudgetNotice(tunnel);
  const tunnelPending = tunnelPolled && tunnel === null;

  useEffect(() => {
    if (!onDeliver || !shareOffered || !projectPath) return;
    reload();
    // A link stopped or made in another window is listed as it is now.
    const again = () => {
      if (busyOwnerRef.current === null) reload();
    };
    window.addEventListener("focus", again);
    return () => window.removeEventListener("focus", again);
  }, [
    busyOwnerRef,
    onDeliver,
    projectEpoch,
    projectPath,
    reload,
    shareOffered,
  ]);

  const shownReverse = useDawStore((s) => s.feedbackToast?.reverse ?? null);
  useEffect(() => {
    if (!shownReverse?.share)
      setStatus((now) => (now === UNDO_STILL_OPEN ? null : now));
  }, [setStatus, shownReverse]);

  return {
    begin,
    finish,
    relist,
    announceAfterVisit,
    reload,
    tunnel,
    tunnelPending,
    tunnelUnreadable,
  };
}
