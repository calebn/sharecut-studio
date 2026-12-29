import {
  type ReactNode,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createHostShare, getHostShareQr, type HostRevoked } from "../../api";
import { execute } from "../../commands/execute";
import type { ExecuteResult } from "../../commands/types";
import { useHasFeature } from "../../extensions/FeaturesContext";
import {
  FEATURE_SHARE_UI_MENU,
  FEATURE_TUNNEL_STATUS,
} from "../../extensions/features";
import {
  END_ROOM_UNCHECKED_REASON,
  earlierRoomEndable,
  listSharesWithLiveKeys,
  RECORD_END_RUNNING,
  replaceInviteWithLiveKeys,
  useHostRoomReader,
  useRecordHostStore,
} from "../../record";
import {
  createRecoveryOf,
  roomCreatedAt,
  SHARE_DEFAULTS,
  type ShareChoices,
  type ShareCopiedKey,
  type ShareCopyKind,
  type ShareCreateOptions,
  type ShareCreateRecovery,
  type ShareLinkWarning,
  shareRowsOf,
  shareWarning,
} from "../../stages/deliver/shareLogic";
import { useDawStore } from "../../state/dawStore";
import { shareUndoOpen, UNDO_STILL_OPEN } from "../../state/shareUndoOpen";
import type { HostShareRow } from "../../types/shares";
import { isValidFocusTarget } from "../../ui/focusTarget";
import { errorMessage } from "../../utils/apiError";
import { useStableCallback } from "../../utils/useStableCallback";
import {
  dismissShareUndoToast,
  focusCopyIfOnTrigger,
  useSharePauseAction,
  useUpdateListenAction,
} from "./listenLinkFlow";
import {
  ANOTHER_CHANGE,
  type EndResult,
  Flow,
  type ShareFlow,
} from "./shareFlowContext";
import {
  copyShareValueWithFallback,
  deliverCreatedLink,
  deliverListedShareUrl,
  deliverRecordInviteUrl,
  type LinkDeliveryCallbacks,
} from "./shareLinkDelivery";
import {
  type EndFocus,
  useEndFocusReturn,
  useWholeLinkCopy,
} from "./shareListeners";
import { performCreateRecord } from "./shareRecordFlow";
import {
  buildShareUndoReverse,
  LINK_UNDO,
  restoreEndingTarget,
  revokeEndingTarget,
  roomUndoCopy,
  type UndoCopy,
  undoDwellMs,
} from "./shareUndo";
import {
  type Carry,
  type CreateRequest,
  copyWhenMade,
  type Ending,
  holdCreateFor,
  inviteSheetShown,
  isRoomGone,
  linkNameOf,
  NOTHING_TO_UNDO,
  OTHER_ROOM_ONLY,
  type Owner,
  type Scope,
  sharesShown,
  useAnnounceAfterVisit,
  visitLines,
  visitReporter,
} from "./shareVisit";
import { useTunnelStatus } from "./useTunnelStatus";
import { useVideoBudgetNotice } from "./useVideoBudgetNotice";

const COPIED_MS = 2000;
const BLOCKED_MS = 30_000;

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
  const [copiedKey, setCopiedKey] = useState<ShareCopiedKey | null>(null);
  const [blockedKey, setBlockedKey] = useState<ShareCopiedKey | null>(null);
  const [recovery, setRecovery] = useState<ShareCreateRecovery>({
    kind: "idle",
  });
  const [refreshFor, setRefreshFor] = useState<{
    choices: ShareChoices;
    listen: boolean;
  } | null>(null);
  const mounted = useRef(true);
  const listFailure = useRef<string | null>(null);
  const generation = useRef(0);
  const loadGeneration = useRef(0);
  const busyOwner = useRef<Owner | null>(null);
  const staleRequest = useRef<CreateRequest | null>(null);
  const endFocus = useRef<EndFocus | null>(null);
  const copiedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const currentRows = useStableCallback(() => rows);
  const readHostRoom = useHostRoomReader();
  const seen = useRef({ projectPath, projectEpoch, onDeliver });

  const clearCopiedTimer = useCallback(() => {
    if (copiedTimer.current) {
      clearTimeout(copiedTimer.current);
      copiedTimer.current = null;
    }
  }, []);

  const blockedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const blockedLabel = useRef("Link");

  const clearBlocked = useCallback(() => {
    if (blockedTimer.current) {
      clearTimeout(blockedTimer.current);
      blockedTimer.current = null;
    }
    setBlockedKey(null);
  }, []);

  const copyTurn = useRef(0);
  const latestCopyStart = useRef(0);

  const beginCopy = useCallback(() => {
    copyTurn.current += 1;
    latestCopyStart.current = copyTurn.current;
    return copyTurn.current;
  }, []);

  const markCopied = useCallback(
    (key: ShareCopiedKey) => {
      copyTurn.current += 1;
      clearCopiedTimer();
      clearBlocked();
      setCopiedKey(key);
      copiedTimer.current = setTimeout(() => setCopiedKey(null), COPIED_MS);
    },
    [clearBlocked, clearCopiedTimer],
  );

  const refuseCopy = useCallback((turn: number) => {
    if (turn !== copyTurn.current) return false;
    setCopiedKey(null);
    return true;
  }, []);

  const announce = useCallback(
    (message: string) => {
      setStatus(message);
      const quiet = shareUndoOpen() || inviteSheetShown(useDawStore.getState());
      announceStatus(message, quiet ? { toast: false } : undefined);
    },
    [announceStatus],
  );

  const markBlocked = useCallback(
    (key: ShareCopiedKey, label: string, message: string) => {
      clearBlocked();
      blockedLabel.current = label;
      setBlockedKey(key);
      announce(message);
      blockedTimer.current = setTimeout(() => {
        blockedTimer.current = null;
        setBlockedKey(null);
        setStatus((now) => (now === message ? null : now));
        if (useDawStore.getState().statusAnnouncement === message)
          announceStatus("");
      }, BLOCKED_MS);
    },
    [announce, announceStatus, clearBlocked],
  );

  const scopeNow = useCallback((): Scope => {
    const s = useDawStore.getState();
    return {
      projectPath: s.projectPath ?? "",
      projectEpoch: s.projectEpoch,
      generation: generation.current,
    };
  }, []);

  const isSameProject = useCallback((scope: Scope): boolean => {
    const s = useDawStore.getState();
    return (
      mounted.current &&
      scope.projectPath === s.projectPath &&
      scope.projectEpoch === s.projectEpoch &&
      s.project !== null
    );
  }, []);

  const isCurrent = useCallback(
    (scope: Scope): boolean =>
      isSameProject(scope) &&
      scope.generation === generation.current &&
      sharesShown(useDawStore.getState()),
    [isSameProject],
  );

  const deliveryCallbacks = useCallback(
    (): LinkDeliveryCallbacks => ({
      isCurrent,
      isCurrentTurn: (turn) => turn === copyTurn.current,
      clearTurnCopied: (turn) => {
        if (turn !== copyTurn.current) return;
        clearCopiedTimer();
        setCopiedKey(null);
      },
      markCopied,
      markBlocked,
      refuseCopy,
      announce,
      currentRows,
      setError,
    }),
    [
      announce,
      clearCopiedTimer,
      currentRows,
      isCurrent,
      markBlocked,
      markCopied,
      refuseCopy,
    ],
  );

  const begin = useCallback(
    (scope: Scope, kind: Owner["kind"] = "visit"): Owner | null => {
      if (!isCurrent(scope) || busyOwner.current !== null) return null;
      const owner: Owner = { scope, kind };
      busyOwner.current = owner;
      setBusy(true);
      setCreatingReview(kind === "create-review");
      setError(null);
      setStatus(null);
      setLinkWarning(null);
      clearBlocked();
      return owner;
    },
    [clearBlocked, isCurrent],
  );

  const finish = useCallback(
    (owner: Owner) => {
      if (busyOwner.current !== owner) return;
      busyOwner.current = null;
      if (isSameProject(owner.scope)) {
        setBusy(false);
        setCreatingReview(false);
        setListenAction(null);
      }
    },
    [isSameProject],
  );

  const load = useCallback(
    async (scope: Scope) => {
      if (!isCurrent(scope)) return;
      const mine = ++loadGeneration.current;
      try {
        const data = await listSharesWithLiveKeys(scope.projectPath);
        if (mine !== loadGeneration.current || !isCurrent(scope)) return;
        setRows(data.shares);
        setLoaded(true);
        setListFailed(false);
        setError((shown) => (shown === listFailure.current ? null : shown));
      } catch (err) {
        if (mine === loadGeneration.current && isCurrent(scope)) {
          endFocus.current = null;
          setListFailed(true);
          listFailure.current = errorMessage(err);
          setError(listFailure.current);
        }
      }
    },
    [isCurrent],
  );

  /** Lists again after a result the visit that made it no longer shows, when the same project is back on Deliver. */
  const relist = useCallback(
    (scope: Scope) => {
      const s = useDawStore.getState();
      if (
        mounted.current &&
        scope.projectPath === s.projectPath &&
        scope.projectEpoch === s.projectEpoch &&
        s.project !== null &&
        sharesShown(s)
      ) {
        void load(scopeNow());
      }
    },
    [load, scopeNow],
  );

  const applyCarry = useCallback(
    ({ warning, notes, recovery: stale }: Carry) => {
      if (warning) setLinkWarning((on) => on ?? warning);
      if (notes?.length) {
        setError((now) => [now, ...notes].filter(Boolean).join(" "));
      }
      if (!stale || staleRequest.current !== null) return;
      staleRequest.current = { ...stale.request, scope: scopeNow() };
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
    [scopeNow],
  );
  const idle = useCallback(() => busyOwner.current === null, []);
  const { announceAfterVisit, takeCarry } = useAnnounceAfterVisit({
    isSameProject,
    relist,
    latestStart: latestCopyStart,
    apply: applyCarry,
    idle,
  });

  // Leaving the surface ends the visit. An accepted end belongs to the project.
  useLayoutEffect(() => {
    const before = seen.current;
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
    seen.current = { projectPath, projectEpoch, onDeliver };
    generation.current += 1;
    loadGeneration.current += 1;
    if (!sameProject || busyOwner.current?.kind !== "end")
      busyOwner.current = null;
    endFocus.current = null;
    staleRequest.current = null;
    clearCopiedTimer();
    setBusy(busyOwner.current !== null);
    setCreatingReview(false);
    setListenAction(null);
    setError(null);
    setStatus(null);
    setLinkWarning(null);
    setCopiedKey(null);
    clearBlocked();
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
    projectPath,
    projectEpoch,
    onDeliver,
    clearCopiedTimer,
    clearBlocked,
    takeCarry,
    applyCarry,
  ]);

  useEffect(() => {
    if (busy || !onDeliver) return;
    const carried = takeCarry();
    if (carried) applyCarry(carried);
  }, [busy, onDeliver, takeCarry, applyCarry]);

  useEndFocusReturn(endFocus, rows);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      clearCopiedTimer();
      clearBlocked();
      generation.current += 1;
      loadGeneration.current += 1;
      busyOwner.current = null;
    };
  }, [clearBlocked, clearCopiedTimer]);

  useWholeLinkCopy(blockedKey, (key) => {
    markCopied(key);
    announce(`${blockedLabel.current} copied`);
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
      if (busyOwner.current === null) reload();
    };
    window.addEventListener("focus", again);
    return () => window.removeEventListener("focus", again);
  }, [onDeliver, shareOffered, projectPath, projectEpoch, reload]);

  /**
   * Mints and copies. `minted` is already running and the copy starts with it,
   * then takes the link when it arrives; from a click, that keeps the gesture.
   */
  const finishCreate = useCallback(
    async (request: CreateRequest, minted: Promise<HostShareRow>) => {
      const turn = beginCopy();
      const name = linkNameOf(request);
      const lines = visitLines(name, "created");
      const report = visitReporter(
        announceAfterVisit,
        request.scope,
        turn,
        request.listen,
        lines,
      );
      const copying = request.viaShare
        ? null
        : copyWhenMade(
            minted,
            () => isCurrent(request.scope),
            (share) => share.url,
          );
      let share: HostShareRow;
      try {
        share = await minted;
      } catch (err) {
        const recoverable = createRecoveryOf(err);
        if (!isCurrent(request.scope)) {
          report.failed(
            err,
            recoverable.kind === "refresh"
              ? { recovery: { request, message: recoverable.message } }
              : undefined,
          );
          return;
        }
        staleRequest.current = null;
        if (recoverable.kind === "refresh") {
          staleRequest.current = request;
          setRefreshFor({ choices: request.choices, listen: request.listen });
          setRecovery({
            kind: "needs_refresh",
            message: recoverable.message,
            refreshError: null,
          });
        } else if (recoverable.kind === "stale_master") {
          setRecovery({ kind: "idle" });
          setError(recoverable.message);
        } else {
          setRecovery({ kind: "idle" });
          setError(errorMessage(err));
        }
        return;
      }
      const carry = { warning: shareWarning(share) };
      if (!isCurrent(request.scope)) {
        report.notCopied(carry);
        return;
      }
      staleRequest.current = null;
      setRecovery({ kind: "idle" });
      await deliverCreatedLink({
        request,
        share,
        turn,
        name,
        lines,
        carry,
        copying,
        report,
        reportSharedAfterVisit: () =>
          announceAfterVisit(request.scope, `${name} created and shared`, {
            turn,
            listen: request.listen,
            copied: true,
            plain: lines.plain,
            carry,
          }),
        callbacks: deliveryCallbacks(),
      });
      await load(request.scope);
      if (carry.warning && isCurrent(request.scope))
        setLinkWarning(carry.warning);
    },
    [announceAfterVisit, beginCopy, deliveryCallbacks, isCurrent, load],
  );

  const startCreate = useCallback(
    (request: CreateRequest, pressedEl: Element | null = null) =>
      finishCreate(
        request,
        createHostShare(
          request.scope.projectPath,
          request.listen
            ? { listen: true }
            : {
                role: request.choices.role,
                with_mcp: request.choices.withMcp,
                ...(request.choices.freeze ? { freeze: true } : {}),
              },
        ).then((created) => {
          if (request.listen && !request.viaShare && isCurrent(request.scope))
            focusCopyIfOnTrigger(pressedEl);
          return created;
        }),
      ),
    [finishCreate, isCurrent],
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
      staleRequest.current = null;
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
    const stale = staleRequest.current;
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
    void (async () => {
      try {
        let result: ExecuteResult;
        try {
          result = await execute("render.refreshMix");
        } catch (err) {
          if (isCurrent(retry.scope)) {
            setRecovery({
              kind: "needs_refresh",
              message,
              refreshError: errorMessage(err),
            });
          }
          return;
        }
        if (!isCurrent(retry.scope)) return;
        if (result.status !== "ok") {
          setRecovery({
            kind: "needs_refresh",
            message,
            refreshError:
              result.status === "disabled"
                ? result.reason
                : "Refresh mix is unavailable",
          });
          return;
        }
        setRecovery({ kind: "retrying" });
        await startCreate(retry);
      } catch (err) {
        if (isCurrent(retry.scope)) setError(errorMessage(err));
      } finally {
        finish(owner);
      }
    })();
  });

  const ignoreEnd = useCallback(() => {
    setStatus(UNDO_STILL_OPEN);
    announceStatus(UNDO_STILL_OPEN, { toast: false });
  }, [announceStatus]);

  const holdCreate = useStableCallback((projectPath: string) =>
    holdCreateFor(projectPath, readHostRoom),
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
        isStillOwned: () => busyOwner.current === owner,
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
      const made = replaceInviteWithLiveKeys(scope.projectPath, sourceToken);
      const turn = beginCopy();
      const copying = copyWhenMade(
        made,
        () => isCurrent(scope),
        (share) => share.url,
      );
      const lost = visitLines("Record invite", "replaced");
      void (async () => {
        try {
          const share = await made;
          const who = share.record_role === "producer" ? "Producer" : "Guest";
          const lines = visitLines(`${who} link`, "replaced");
          const report = visitReporter(
            announceAfterVisit,
            scope,
            turn,
            false,
            lines,
          );
          if (!isCurrent(scope)) {
            report.notCopied();
            return;
          }
          await deliverRecordInviteUrl({
            scope,
            turn,
            token: share.token,
            url: share.url,
            copiedLine: lines.copied,
            plainLine: lost.plain,
            refusedMessage: `Your browser would not copy the ${who.toLowerCase()} link. Copy it by hand: ${share.url}`,
            copying,
            report,
            callbacks: deliveryCallbacks(),
          });
          await load(scope);
        } catch (err) {
          if (isCurrent(scope)) setError(errorMessage(err));
          else {
            visitReporter(announceAfterVisit, scope, turn, false, lost).failed(
              err,
            );
          }
        } finally {
          finish(owner);
        }
      })();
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

  const copy = useCallback(
    (
      kind: ShareCopyKind,
      token: string,
      label: string,
      text: string | null,
    ) => {
      const scope = scopeNow();
      if (!text || !isCurrent(scope)) return;
      setError(null);
      setLinkWarning((now) => (now && now.token !== token ? null : now));
      clearBlocked();
      const turn = beginCopy();
      void copyShareValueWithFallback({
        scope,
        turn,
        kind,
        token,
        label,
        text,
        blockedRowMessage: `Your browser would not copy the ${label.toLowerCase()}, so it is selected: copy it with the keyboard.`,
        callbacks: deliveryCallbacks(),
      });
    },
    [beginCopy, clearBlocked, deliveryCallbacks, isCurrent, scopeNow],
  );

  const shareUrl = useCallback(
    (
      kind: ShareCopyKind,
      token: string,
      label: string,
      text: string | null,
    ) => {
      const scope = scopeNow();
      if (!text || !isCurrent(scope)) return;
      setError(null);
      setLinkWarning((now) => (now && now.token !== token ? null : now));
      clearBlocked();
      const turn = beginCopy();
      void deliverListedShareUrl({
        scope,
        turn,
        kind,
        token,
        label,
        text,
        callbacks: deliveryCallbacks(),
      });
    },
    [beginCopy, clearBlocked, deliveryCallbacks, isCurrent, scopeNow],
  );

  /**
   * Says an end happened and, while the server still honors it, offers Undo.
   * The server owns the window: the toast only leaves a little sooner.
   */
  const announceEnded = useCallback(
    (
      copy: UndoCopy,
      what: "link" | "room",
      ended: HostRevoked,
      restore: () => Promise<void>,
      scope: Scope,
      focus?: () => HTMLElement | null,
      onSettled?: () => void,
    ) => {
      const dwellMs = undoDwellMs(ended.restoreMs);
      if (dwellMs === null) {
        if (inviteSheetShown(useDawStore.getState())) {
          setStatus(copy.ended);
          announceStatus(copy.ended, { toast: false });
        } else {
          announceStatus(copy.ended);
        }
        return;
      }
      const reverse = buildShareUndoReverse({
        copy,
        what,
        projectPath: scope.projectPath,
        projectEpoch: scope.projectEpoch,
        dwellMs,
        restore,
        onSettled,
        relist: () => relist(scope),
      });
      announceStatus(copy.ended, { dwellMs, reverse, returnFocus: focus });
    },
    [announceStatus, relist],
  );

  const shownReverse = useDawStore((s) => s.feedbackToast?.reverse ?? null);
  useEffect(() => {
    if (!shownReverse?.share)
      setStatus((now) => (now === UNDO_STILL_OPEN ? null : now));
  }, [shownReverse]);

  /**
   * Revokes a link or room as restorable, forgets the room, and offers Undo. With `goneIsEnded`, a room the
   * server no longer has (404) counts as ended: nothing is left to turn off.
   */
  const revokeAndAnnounce = useCallback(
    async (
      target: Ending,
      scope: Scope,
      {
        focus,
        heading = null,
        trigger = null,
        goneIsEnded = false,
      }: {
        focus?: () => HTMLElement | null;
        heading?: HTMLElement | null;
        trigger?: Element | null;
        goneIsEnded?: boolean;
      } = {},
    ): Promise<EndResult> => {
      const room = target.kind === "room" ? target.sessionId : null;
      const recheck = () => readHostRoom()?.recheck();
      const path = scope.projectPath;
      try {
        let ended: HostRevoked;
        try {
          ended = await revokeEndingTarget(path, target);
        } catch (err) {
          if (room === null || !goneIsEnded || !isRoomGone(err)) throw err;
          // Already ended elsewhere: forget it here, with nothing to undo.
          ended = NOTHING_TO_UNDO;
        }
        if (!isSameProject(scope)) return { status: "ended" };
        if (room !== null) {
          const hostRoom = readHostRoom();
          if (hostRoom) hostRoom.forgetRoom(room);
          else useRecordHostStore.getState().markEnded(room);
          recheck();
        }
        if (heading && isCurrent(scope)) {
          // Deliver may put focus on its root when the menu closes.
          const fallback =
            heading.parentElement?.closest<HTMLElement>('[tabindex="-1"]') ??
            null;
          endFocus.current = { target, heading, trigger, fallback };
        }
        const undoCopy =
          target.kind === "link"
            ? LINK_UNDO
            : roomUndoCopy(
                undoDwellMs(ended.restoreMs) === null ? 0 : ended.notRestorable,
              );
        announceEnded(
          undoCopy,
          target.kind,
          ended,
          () =>
            restoreEndingTarget(
              path,
              target,
              useRecordHostStore.getState().liftEnded,
            ),
          scope,
          () => {
            if (!isSameProject(scope)) return null;
            const origin = focus?.() ?? heading;
            return isValidFocusTarget(origin) ? origin : null;
          },
          room !== null ? recheck : undefined,
        );
        await load(scopeNow());
        return { status: "ended" };
      } catch (err) {
        if (room !== null) recheck();
        if (isCurrent(scope)) setError(errorMessage(err));
        return { status: "failed", message: errorMessage(err) };
      }
    },
    [announceEnded, isCurrent, isSameProject, load, readHostRoom, scopeNow],
  );

  const end = useCallback(
    (target: Ending, focus?: () => HTMLElement | null) => {
      if (shareUndoOpen()) {
        ignoreEnd();
        return false;
      }
      const scope = scopeNow();
      const room = target.kind === "room" ? target.sessionId : null;
      const recheck = () => readHostRoom()?.recheck();
      if (room !== null) {
        if (useRecordHostStore.getState().endingRoom) {
          if (isCurrent(scope)) setError(RECORD_END_RUNNING);
          return false;
        }
        const snapshot = useRecordHostStore.getState().snapshot;
        const listed = shareRowsOf(currentRows()).rooms.map((r) => ({
          sessionId: r.sessionId,
          createdAt: roomCreatedAt(r),
        }));
        if (!earlierRoomEndable(snapshot, room, listed)) {
          if (isCurrent(scope)) {
            setError(
              snapshot === null ? END_ROOM_UNCHECKED_REASON : OTHER_ROOM_ONLY,
            );
          }
          recheck();
          return false;
        }
      }
      const owner = begin(scope, "end");
      if (!owner) return false;
      const heading = focus?.() ?? null;
      const trigger = document.activeElement;
      void (async () => {
        try {
          await revokeAndAnnounce(target, scope, { focus, heading, trigger });
        } finally {
          finish(owner);
        }
      })();
      return true;
    },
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
    async (sessionId: string): Promise<EndResult> => {
      if (shareUndoOpen()) {
        ignoreEnd();
        return { status: "refused", reason: UNDO_STILL_OPEN };
      }
      if (busyOwner.current !== null) {
        return { status: "refused", reason: ANOTHER_CHANGE };
      }
      const scope = scopeNow();
      const owner: Owner = { scope, kind: "end" };
      busyOwner.current = owner;
      setBusy(true);
      try {
        return await revokeAndAnnounce({ kind: "room", sessionId }, scope, {
          goneIsEnded: true,
        });
      } finally {
        finish(owner);
      }
    },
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
