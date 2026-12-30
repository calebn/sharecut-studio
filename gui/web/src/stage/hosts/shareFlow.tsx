import { type ReactNode, useCallback, useMemo, useRef, useState } from "react";
import { getHostShareQr, type HostRevoked } from "../../api";
import {
  RECORD_END_RUNNING,
  useHostRoomReader,
  useRecordHostStore,
} from "../../record";
import {
  SHARE_DEFAULTS,
  type ShareChoices,
  type ShareCopyKind,
  type ShareCreateOptions,
  type ShareCreateRecovery,
  type ShareLinkWarning,
} from "../../stages/deliver/shareLogic";
import { useDawStore } from "../../state/dawStore";
import { shareUndoOpen, UNDO_STILL_OPEN } from "../../state/shareUndoOpen";
import type { HostShareRow } from "../../types/shares";
import { errorMessage } from "../../utils/apiError";
import { useStableCallback } from "../../utils/useStableCallback";
import {
  dismissShareUndoToast,
  useSharePauseAction,
  useUpdateListenAction,
} from "./listenLinkFlow";
import {
  announceShareEnded,
  performEndRoomAsync,
  performEndTarget,
  performLoadShares,
  performRefreshMix,
  performReplaceInvite,
  performRevokeAndAnnounce,
  performStartCreate,
} from "./shareFlowActions";
import { type EndResult, Flow, type ShareFlow } from "./shareFlowContext";
import {
  copyShareValueWithFallback,
  deliverListedShareUrl,
  type LinkDeliveryCallbacks,
} from "./shareLinkDelivery";
import type { EndFocus } from "./shareListeners";
import { performCreateRecord } from "./shareRecordFlow";
import type { UndoCopy } from "./shareUndo";
import {
  type CreateRequest,
  type Ending,
  holdCreateFor,
  inviteSheetShown,
  type Owner,
  type Scope,
  sharesShown,
} from "./shareVisit";
import { useShareCopyState } from "./useShareCopyState";
import { useShareFlowLifecycle, useShareScope } from "./useShareFlowLifecycle";

/**
 * The host's review links and record rooms, outside any stage so a result
 * that arrives after a click is still tied to the project and visit that made
 * it. An accepted end still reports to the same project after its surface
 * closes. Other results belong to their visit, and the list reloads as needed.
 */
export function ShareFlowProvider({ children }: { children: ReactNode }) {
  const projectPath = useDawStore((s) => s.projectPath);
  const projectEpoch = useDawStore((s) => s.projectEpoch);
  const onDeliver = useDawStore(sharesShown);
  const announceStatus = useDawStore((s) => s.announceStatus);
  const [rows, setRows] = useState<readonly HostShareRow[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [listFailed, setListFailed] = useState(false);
  const [choices, setChoices] = useState<ShareChoices>(SHARE_DEFAULTS);
  const [busy, setBusy] = useState(false);
  const [creatingReview, setCreatingReview] = useState(false);
  const [listenAction, setListenAction] = useState<
    "making" | "updating" | null
  >(null);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [linkWarning, setLinkWarning] = useState<ShareLinkWarning | null>(null);
  const [recovery, setRecovery] = useState<ShareCreateRecovery>({
    kind: "idle",
  });
  const [refreshFor, setRefreshFor] = useState<{
    choices: ShareChoices;
    listen: boolean;
  } | null>(null);
  const mountedRef = useRef(true);
  const listFailureRef = useRef<string | null>(null);
  const generationRef = useRef(0);
  const loadGenerationRef = useRef(0);
  const busyOwnerRef = useRef<Owner | null>(null);
  const staleRequestRef = useRef<CreateRequest | null>(null);
  const endFocusRef = useRef<EndFocus | null>(null);
  const currentRows = useStableCallback(() => rows);
  const readHostRoom = useHostRoomReader();

  const announce = useCallback(
    (message: string) => {
      setStatus(message);
      const quiet = shareUndoOpen() || inviteSheetShown(useDawStore.getState());
      announceStatus(message, quiet ? { toast: false } : undefined);
    },
    [announceStatus],
  );

  const {
    copiedKey,
    blockedKey,
    blockedLabel: blockedLabelRef,
    latestCopyStart: latestCopyStartRef,
    clearCopiedTimer,
    clearBlocked,
    resetCopyState,
    beginCopy,
    markCopied,
    refuseCopy,
    isCurrentTurn,
    clearTurnCopied,
    markBlocked,
  } = useShareCopyState({ announce, announceStatus, setStatus });

  const { scopeNow, isSameProject, isCurrent } = useShareScope(
    mountedRef,
    generationRef,
  );

  const deliveryCallbacks = useCallback(
    (): LinkDeliveryCallbacks => ({
      isCurrent,
      isCurrentTurn,
      clearTurnCopied,
      markCopied,
      markBlocked,
      refuseCopy,
      announce,
      currentRows,
      setError,
    }),
    [
      announce,
      clearTurnCopied,
      currentRows,
      isCurrent,
      isCurrentTurn,
      markBlocked,
      markCopied,
      refuseCopy,
    ],
  );

  const load = useCallback(
    (scope: Scope) =>
      performLoadShares({
        scope,
        loadGeneration: loadGenerationRef,
        listFailure: listFailureRef,
        endFocus: endFocusRef,
        isCurrent,
        setRows,
        setLoaded,
        setListFailed,
        setError,
      }),
    [isCurrent],
  );

  const {
    begin,
    finish,
    relist,
    announceAfterVisit,
    reload,
    tunnel,
    tunnelPending,
    tunnelUnreadable,
  } = useShareFlowLifecycle({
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
  });

  const startCreate = useCallback(
    (request: CreateRequest, pressedEl: Element | null = null) =>
      performStartCreate(request, pressedEl, {
        staleRequest: staleRequestRef,
        beginCopy,
        announceAfterVisit,
        isCurrent,
        deliveryCallbacks,
        load,
        setRefreshFor,
        setRecovery,
        setError,
        setLinkWarning,
      }),
    [announceAfterVisit, beginCopy, deliveryCallbacks, isCurrent, load],
  );

  const create = useStableCallback(
    (override?: ShareChoices, createOptions?: ShareCreateOptions) => {
      const request: CreateRequest = {
        scope: scopeNow(),
        choices: override ?? choices,
        listen: override !== undefined,
        ...(createOptions?.viaShare ? { viaShare: true } : {}),
      };
      if (request.listen) dismissShareUndoToast();
      const owner = begin(
        request.scope,
        request.listen ? "visit" : "create-review",
      );
      if (!owner) return;
      if (request.listen) setListenAction("making");
      const pressedEl =
        request.listen && typeof document !== "undefined"
          ? document.activeElement
          : null;
      staleRequestRef.current = null;
      setRecovery({ kind: "idle" });
      // The mint starts here, in the click, so the copy keeps its gesture.
      void startCreate(request, pressedEl)
        .catch((err) => {
          if (isCurrent(request.scope)) setError(errorMessage(err));
        })
        .finally(() => finish(owner));
    },
  );

  const refreshMix = useStableCallback(() => {
    if (recovery.kind !== "needs_refresh") return;
    const { message } = recovery;
    const stale = staleRequestRef.current;
    if (!stale || !isCurrent(stale.scope)) return;
    const retry: CreateRequest = {
      scope: stale.scope,
      // The listen link retries as itself; a review link, as the choices now shown.
      choices: stale.listen ? stale.choices : choices,
      listen: stale.listen,
    };
    const owner = begin(retry.scope, retry.listen ? "visit" : "create-review");
    if (!owner) return;
    setRecovery({ kind: "refreshing" });
    void performRefreshMix({
      retry,
      message,
      isCurrent,
      setRecovery,
      startCreate,
      setError,
    }).finally(() => finish(owner));
  });

  const ignoreEnd = useCallback(() => {
    setStatus(UNDO_STILL_OPEN);
    announceStatus(UNDO_STILL_OPEN, { toast: false });
  }, [announceStatus]);

  const holdCreate = useStableCallback((path: string) =>
    holdCreateFor(path, readHostRoom),
  );

  const createRecord = useCallback(
    (o?: { readonly withVideo?: boolean }) => {
      if (shareUndoOpen()) {
        ignoreEnd();
        return;
      }
      const scope = scopeNow();
      if (useRecordHostStore.getState().endingRoom) {
        if (isCurrent(scope)) setError(RECORD_END_RUNNING);
        return;
      }
      const owner = begin(scope);
      if (!owner) return;
      const turn = beginCopy();
      void performCreateRecord({
        scope,
        turn,
        holdCreate,
        isCurrent: () => isCurrent(scope),
        isStillOwned: () => busyOwnerRef.current === owner,
        readHostRoom,
        announceAfterVisit,
        callbacks: deliveryCallbacks(),
        load,
        setError,
        withVideo: o?.withVideo,
      }).finally(() => finish(owner));
    },
    [
      announceAfterVisit,
      begin,
      beginCopy,
      deliveryCallbacks,
      finish,
      holdCreate,
      ignoreEnd,
      isCurrent,
      load,
      readHostRoom,
      scopeNow,
    ],
  );

  const replaceInvite = useCallback(
    (sourceToken: string) => {
      const scope = scopeNow();
      const owner = begin(scope);
      if (!owner) return;
      void performReplaceInvite({
        scope,
        sourceToken,
        beginCopy,
        isCurrent,
        announceAfterVisit,
        deliveryCallbacks,
        load,
        setError,
      }).finally(() => finish(owner));
    },
    [
      announceAfterVisit,
      begin,
      beginCopy,
      deliveryCallbacks,
      finish,
      isCurrent,
      load,
      scopeNow,
    ],
  );

  const startListedLink = useCallback(
    (
      token: string,
      text: string | null,
    ): { scope: Scope; turn: number } | null => {
      const scope = scopeNow();
      if (!text || !isCurrent(scope)) return null;
      setError(null);
      setLinkWarning((now) => (now && now.token !== token ? null : now));
      clearBlocked();
      return { scope, turn: beginCopy() };
    },
    [beginCopy, clearBlocked, isCurrent, scopeNow],
  );

  const copy = useCallback(
    (
      kind: ShareCopyKind,
      token: string,
      label: string,
      text: string | null,
    ) => {
      const started = startListedLink(token, text);
      if (!started || !text) return;
      void copyShareValueWithFallback({
        ...started,
        kind,
        token,
        label,
        text,
        blockedRowMessage: `Your browser would not copy the ${label.toLowerCase()}, so it is selected: copy it with the keyboard.`,
        callbacks: deliveryCallbacks(),
      });
    },
    [deliveryCallbacks, startListedLink],
  );

  const shareUrl = useCallback(
    (
      kind: ShareCopyKind,
      token: string,
      label: string,
      text: string | null,
    ) => {
      const started = startListedLink(token, text);
      if (!started || !text) return;
      void deliverListedShareUrl({
        ...started,
        kind,
        token,
        label,
        text,
        callbacks: deliveryCallbacks(),
      });
    },
    [deliveryCallbacks, startListedLink],
  );

  const announceEnded = useCallback(
    (
      undoCopy: UndoCopy,
      what: "link" | "room",
      ended: HostRevoked,
      restore: () => Promise<void>,
      scope: Scope,
      focus?: () => HTMLElement | null,
      onSettled?: () => void,
    ) =>
      announceShareEnded(
        { copy: undoCopy, what, ended, restore, scope, focus, onSettled },
        { setStatus, announceStatus, relist },
      ),
    [announceStatus, relist],
  );

  const revokeAndAnnounce = useCallback(
    (
      target: Ending,
      scope: Scope,
      opts?: {
        focus?: () => HTMLElement | null;
        heading?: HTMLElement | null;
        trigger?: Element | null;
        goneIsEnded?: boolean;
      },
    ): Promise<EndResult> =>
      performRevokeAndAnnounce(
        target,
        scope,
        {
          endFocus: endFocusRef,
          isSameProject,
          isCurrent,
          readHostRoom,
          announceEnded,
          load,
          scopeNow,
          setError,
        },
        opts,
      ),
    [announceEnded, isCurrent, isSameProject, load, readHostRoom, scopeNow],
  );

  const end = useCallback(
    (target: Ending, focus?: () => HTMLElement | null) =>
      performEndTarget({
        target,
        focus,
        scopeNow,
        currentRows,
        isCurrent,
        readHostRoom,
        ignoreEnd,
        begin,
        finish,
        revokeAndAnnounce,
        setError,
      }),
    [
      begin,
      currentRows,
      finish,
      ignoreEnd,
      isCurrent,
      readHostRoom,
      revokeAndAnnounce,
      scopeNow,
    ],
  );

  /**
   * Ends a record room from the Record stage's own End room, which has already waited until everything
   * is saved: the gate here is its readiness check. Needs no visit to the links, keeps the
   * Undo toast, and holds the flow's busy lock like any other end.
   */
  const endRoomAsync = useCallback(
    (sessionId: string): Promise<EndResult> =>
      performEndRoomAsync({
        sessionId,
        busyOwner: busyOwnerRef,
        scopeNow,
        ignoreEnd,
        setBusy,
        revokeAndAnnounce,
        finish,
      }),
    [finish, ignoreEnd, revokeAndAnnounce, scopeNow],
  );

  const stop = useCallback(
    (token: string, focus?: () => HTMLElement | null) =>
      end({ kind: "link", token }, focus),
    [end],
  );

  const updateListen = useUpdateListenAction({
    scopeNow,
    begin: begin as never,
    finish: finish as never,
    setListenAction,
    isSameProject,
    isCurrent,
    load,
    announceEnded,
    setError,
  });

  const endRoom = useCallback(
    (sessionId: string, focus?: () => HTMLElement | null) =>
      end({ kind: "room", sessionId }, focus),
    [end],
  );

  const { pausingToken, pause } = useSharePauseAction({
    resetKey: `${projectPath ?? ""}:${projectEpoch}:${String(onDeliver)}`,
    rows: currentRows,
    scopeNow,
    begin: begin as never,
    finish: finish as never,
    isCurrent,
    load,
    announce,
    setError,
  });

  const value = useMemo<ShareFlow>(
    () => ({
      rows,
      loaded,
      listFailed,
      choices,
      setChoices,
      busy,
      creatingReview,
      listenAction,
      pausingToken,
      recovery,
      refreshFor,
      error,
      status,
      linkWarning,
      copiedKey,
      blockedKey,
      tunnel,
      tunnelPending,
      tunnelUnreadable,
      reload,
      create,
      refreshMix,
      copy,
      share: shareUrl,
      stop,
      pause,
      updateListen,
      createRecord,
      replaceInvite,
      endRoom,
      endRoomAsync,
      loadQr: (token: string) => getHostShareQr(projectPath, token),
    }),
    [
      rows,
      loaded,
      listFailed,
      choices,
      busy,
      creatingReview,
      listenAction,
      pausingToken,
      recovery,
      refreshFor,
      error,
      status,
      linkWarning,
      copiedKey,
      blockedKey,
      tunnel,
      tunnelPending,
      tunnelUnreadable,
      reload,
      create,
      refreshMix,
      copy,
      shareUrl,
      stop,
      pause,
      updateListen,
      createRecord,
      replaceInvite,
      endRoom,
      endRoomAsync,
      projectPath,
    ],
  );
  return <Flow.Provider value={value}>{children}</Flow.Provider>;
}
