import {
  type ReactNode,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  createHostRecordRoom,
  createHostShare,
  type HostRevoked,
  listHostShares,
  replaceHostRecordInvite,
  restoreHostRoom,
  restoreHostShare,
  restoreRefusal,
  revokeHostRoom,
  revokeHostShare,
} from "../../api";
import { execute } from "../../commands/execute";
import type { ExecuteResult } from "../../commands/types";
import { useHasFeature } from "../../extensions/FeaturesContext";
import {
  FEATURE_SHARE_UI_MENU,
  FEATURE_TUNNEL_STATUS,
} from "../../extensions/features";
import {
  assertCreateAllowed,
  copyText,
  createdRoomNotes,
  END_ROOM_UNCHECKED_REASON,
  earlierRoomEndable,
  freshHostRows,
  RECORD_END_RUNNING,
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
  type ShareCreateRecovery,
  type ShareLinkWarning,
  shareCopyKey,
  shareRowsOf,
  shareWarning,
} from "../../stages/deliver/shareLogic";
import { useDawStore } from "../../state/dawStore";
import { shareUndoOpen, UNDO_STILL_OPEN } from "../../state/shareUndoOpen";
import type { ReverseAction } from "../../state/types";
import type { HostShareRow } from "../../types/shares";
import { isValidFocusTarget } from "../../ui/focusTarget";
import { ApiError, errorMessage } from "../../utils/apiError";
import { useStableCallback } from "../../utils/useStableCallback";
import { copyWhenReady } from "./copyWhenReady";
import {
  ANOTHER_CHANGE,
  type EndResult,
  Flow,
  type ShareFlow,
} from "./shareFlowContext";
import {
  LINK_UNDO,
  refusalCopy,
  roomUndoCopy,
  type UndoCopy,
  undoDwellMs,
} from "./shareUndo";
import { useTunnelStatus } from "./useTunnelStatus";

const COPIED_MS = 2000;
const BLOCKED_MS = 30_000;
const OTHER_ROOM_ONLY =
  "Invite ends an earlier room. End the current room with End room in the Record header.";
const NOTHING_TO_UNDO: HostRevoked = {
  restorableUntil: null,
  restoreMs: null,
  notRestorable: 0,
};

/** The project and visit a result belongs to; anything else is dropped. */
type Scope = {
  projectPath: string;
  projectEpoch: number;
  generation: number;
};

type CreateRequest = {
  scope: Scope;
  choices: ShareChoices;
  /** The listen link, made from the Deliver row or the sheet's Listen group. */
  listen: boolean;
};
type Owner = { scope: Scope; kind: "visit" | "end" | "create-review" };
type Ending =
  | { kind: "link"; token: string }
  | { kind: "room"; sessionId: string };

function isRoomGone(err: unknown): boolean {
  return err instanceof ApiError && err.status === 404;
}

const NO_ADDRESS = new Error("The link has no address to copy yet.");
const ABANDONED = new Error(
  "The project or stage changed before the link arrived.",
);

/** Where the links are on show: the Deliver stage's listen link, or the Invite sheet over any stage. */
function sharesShown(s: { stage: string; openSheet: string | null }): boolean {
  return s.stage === "deliver" || s.openSheet === "invite";
}

function inviteSheetShown(s: {
  openSheet: string | null;
  composer: { surface: string };
}): boolean {
  return s.openSheet === "invite" && s.composer.surface !== "chapters";
}

/** What a link is called in the status line. */
function linkNameOf(request: CreateRequest): string {
  return request.listen ? "Listen link" : "Review link";
}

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
  const endFocus = useRef<{
    target: Ending;
    heading: HTMLElement;
    trigger: Element | null;
    fallback: HTMLElement | null;
  } | null>(null);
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

  const beginCopy = useCallback(() => {
    copyTurn.current += 1;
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
      }
    },
    [isSameProject],
  );

  const load = useCallback(
    async (scope: Scope) => {
      if (!isCurrent(scope)) return;
      const mine = ++loadGeneration.current;
      try {
        const data = await listHostShares(scope.projectPath);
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
    }
  }, [projectPath, projectEpoch, onDeliver, clearCopiedTimer, clearBlocked]);

  useLayoutEffect(() => {
    const end = endFocus.current;
    if (!end) return;
    if (!isValidFocusTarget(end.heading)) {
      endFocus.current = null;
      return;
    }
    if (
      rows.some(
        (row) =>
          row.usable &&
          (end.target.kind === "link"
            ? row.token === end.target.token
            : row.session_id === end.target.sessionId),
      )
    ) {
      return;
    }
    endFocus.current = null;
    const active = document.activeElement;
    if (
      active === end.trigger ||
      active === document.body ||
      active === end.fallback
    )
      end.heading.focus({ preventScroll: true });
  }, [rows]);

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

  useEffect(() => {
    if (!blockedKey) return;
    const onCopy = () => {
      const selection = window.getSelection();
      if (
        !selection ||
        selection.isCollapsed ||
        !selection.anchorNode ||
        !selection.focusNode
      )
        return;
      const { anchorNode, focusNode } = selection;
      const picked = selection.toString().trim();
      const whole = Array.from(
        document.querySelectorAll(".sys-link-text[data-selected]"),
      ).some(
        (link) =>
          link.contains(anchorNode) &&
          link.contains(focusNode) &&
          picked === (link.textContent ?? "").trim(),
      );
      if (!whole) return;
      markCopied(blockedKey);
      announce(`${blockedLabel.current} copied`);
    };
    document.addEventListener("copy", onCopy);
    return () => document.removeEventListener("copy", onCopy);
  }, [announce, blockedKey, markCopied]);

  const reload = useCallback(() => void load(scopeNow()), [load, scopeNow]);

  // One poller and one list for every surface: the links are listed again, and
  // online sharing is polled, while Deliver or the Invite sheet shows them.
  const shareOffered = useHasFeature(FEATURE_SHARE_UI_MENU);
  const tunnelOffered = useHasFeature(FEATURE_TUNNEL_STATUS);
  const tunnelPolled = shareOffered && tunnelOffered && onDeliver;
  const { status: tunnel, unreadable: tunnelUnreadable } =
    useTunnelStatus(tunnelPolled);
  const tunnelPending = tunnelPolled && tunnel === null;
  useEffect(() => {
    if (!onDeliver || !shareOffered || !projectPath) return;
    reload();
  }, [onDeliver, shareOffered, projectPath, projectEpoch, reload]);

  /**
   * Mints and copies. `minted` is already running and the copy starts with it,
   * then takes the link when it arrives; from a click, that keeps the gesture.
   */
  const finishCreate = useCallback(
    async (request: CreateRequest, minted: Promise<HostShareRow>) => {
      const turn = beginCopy();
      const copying = copyWhenReady(
        minted.then((share) => {
          if (!isCurrent(request.scope)) throw ABANDONED;
          if (!share.url) throw NO_ADDRESS;
          return share.url;
        }),
      );
      copying.catch(() => undefined);
      let share: HostShareRow;
      try {
        share = await minted;
      } catch (err) {
        if (!isCurrent(request.scope)) return;
        const recoverable = createRecoveryOf(err);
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
      if (!isCurrent(request.scope)) {
        relist(request.scope);
        return;
      }
      staleRequest.current = null;
      setRecovery({ kind: "idle" });
      if (share.url) {
        try {
          await copying;
          if (!isCurrent(request.scope)) return;
          markCopied(shareCopyKey("link", share.token));
          announce(`${linkNameOf(request)} created and copied`);
        } catch {
          if (!isCurrent(request.scope)) return;
          if (refuseCopy(turn)) {
            markBlocked(
              shareCopyKey("link", share.token),
              linkNameOf(request),
              `${linkNameOf(request)} created. Your browser would not copy it, so it is selected: copy it with the keyboard.`,
            );
          } else {
            announce(`${linkNameOf(request)} created`);
          }
        }
      } else {
        announce(`${linkNameOf(request)} created`);
      }
      await load(request.scope);
      const warning = shareWarning(share);
      if (warning && isCurrent(request.scope)) setLinkWarning(warning);
    },
    [
      announce,
      beginCopy,
      isCurrent,
      load,
      markBlocked,
      markCopied,
      refuseCopy,
      relist,
    ],
  );

  const startCreate = useCallback(
    (request: CreateRequest) =>
      finishCreate(
        request,
        createHostShare(request.scope.projectPath, {
          role: request.choices.role,
          with_mcp: request.choices.withMcp,
          ...(request.choices.freeze ? { freeze: true } : {}),
        }),
      ),
    [finishCreate],
  );

  const create = useStableCallback((override?: ShareChoices) => {
    const request: CreateRequest = {
      scope: scopeNow(),
      choices: override ?? choices,
      listen: override !== undefined,
    };
    const owner = begin(
      request.scope,
      request.listen ? "visit" : "create-review",
    );
    if (!owner) return;
    staleRequest.current = null;
    setRecovery({ kind: "idle" });
    // The mint starts here, in the click, so the copy keeps its gesture.
    void startCreate(request)
      .catch((err) => {
        if (isCurrent(request.scope)) setError(errorMessage(err));
      })
      .finally(() => finish(owner));
  });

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

  const holdCreate = useStableCallback(async (projectPath: string) => {
    const { rows, slow } = await freshHostRows(readHostRoom);
    const room = readHostRoom();
    await assertCreateAllowed(
      projectPath,
      room
        ? {
            rows,
            rowsSlow: slow,
            hostKeeper: {
              settled: room.captureSettled ?? true,
              error: room.capture?.keeperError ?? null,
              ran: room.keeperRanTake ?? false,
            },
          }
        : null,
    );
  });

  const createRecord = useCallback(() => {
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
    const made = (async () => {
      await holdCreate(scope.projectPath);
      // The hold can take seconds; a closed sheet or another project owns nothing now.
      if (!isCurrent(scope) || busyOwner.current !== owner) throw ABANDONED;
      return createHostRecordRoom(scope.projectPath);
    })();
    const turn = beginCopy();
    const copying = copyWhenReady(
      made.then((room) => {
        if (!isCurrent(scope)) throw ABANDONED;
        if (!room.guest.url) throw NO_ADDRESS;
        return room.guest.url;
      }),
    );
    copying.catch(() => undefined);
    void (async () => {
      try {
        const room = await made;
        readHostRoom()?.recheck();
        if (!isCurrent(scope)) {
          relist(scope);
          return;
        }
        if (room.guest.url) {
          try {
            await copying;
            if (!isCurrent(scope)) return;
            markCopied(shareCopyKey("link", room.guest.token));
            announce("Record links created and guest link copied");
          } catch {
            if (!isCurrent(scope)) return;
            announce("Record links created");
            if (refuseCopy(turn)) {
              setError(
                `Your browser would not copy the guest link. Use Copy guest link, or copy it by hand: ${room.guest.url}`,
              );
            }
          }
        } else {
          announce("Record links created");
        }
        await load(scope);
        const notes = createdRoomNotes(room);
        if (notes.length > 0 && isCurrent(scope)) {
          setError((now) => [now, ...notes].filter(Boolean).join(" "));
        }
      } catch (err) {
        if (isCurrent(scope)) setError(errorMessage(err));
      } finally {
        finish(owner);
      }
    })();
  }, [
    announce,
    begin,
    beginCopy,
    finish,
    holdCreate,
    ignoreEnd,
    isCurrent,
    load,
    markCopied,
    refuseCopy,
    readHostRoom,
    relist,
    scopeNow,
  ]);

  const replaceInvite = useCallback(
    (sourceToken: string) => {
      const scope = scopeNow();
      const owner = begin(scope);
      if (!owner) return;
      const made = replaceHostRecordInvite(scope.projectPath, sourceToken);
      const turn = beginCopy();
      const copying = copyWhenReady(
        made.then((share) => {
          if (!isCurrent(scope)) throw ABANDONED;
          if (!share.url) throw NO_ADDRESS;
          return share.url;
        }),
      );
      copying.catch(() => undefined);
      void (async () => {
        try {
          const share = await made;
          if (!isCurrent(scope)) {
            relist(scope);
            return;
          }
          const who = share.record_role === "producer" ? "Producer" : "Guest";
          if (share.url) {
            try {
              await copying;
              if (!isCurrent(scope)) return;
              markCopied(shareCopyKey("link", share.token));
              announce(`${who} link replaced and copied`);
            } catch {
              if (!isCurrent(scope)) return;
              announce("Record invite replaced");
              if (refuseCopy(turn)) {
                setError(
                  `Your browser would not copy the ${who.toLowerCase()} link. Copy it by hand: ${share.url}`,
                );
              }
            }
          } else {
            announce("Record invite replaced");
          }
          await load(scope);
        } catch (err) {
          if (isCurrent(scope)) setError(errorMessage(err));
        } finally {
          finish(owner);
        }
      })();
    },
    [
      announce,
      begin,
      beginCopy,
      finish,
      isCurrent,
      load,
      markCopied,
      refuseCopy,
      relist,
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
      void (async () => {
        try {
          await copyText(text);
          if (!isCurrent(scope)) return;
          markCopied(shareCopyKey(kind, token));
          announce(`${label} copied`);
        } catch {
          if (!isCurrent(scope)) return;
          if (refuseCopy(turn)) {
            const key = shareCopyKey(kind, token);
            const onRow = currentRows().some(
              (row) => row.token === token && row.kind !== "record",
            );
            if (kind === "link" && onRow) {
              // The row selects the whole link for the keyboard.
              markBlocked(
                key,
                label,
                `Your browser would not copy the ${label.toLowerCase()}, so it is selected: copy it with the keyboard.`,
              );
            } else {
              setError(
                `Your browser would not copy the ${label.toLowerCase()}. Copy it by hand: ${text}`,
              );
            }
          }
        }
      })();
    },
    [
      announce,
      beginCopy,
      clearBlocked,
      isCurrent,
      markBlocked,
      markCopied,
      refuseCopy,
      scopeNow,
      currentRows,
    ],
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
      const reverse: ReverseAction = {
        done: copy.restored,
        share: {
          projectPath: scope.projectPath,
          projectEpoch: scope.projectEpoch,
          deadline: Date.now() + dwellMs,
        },
        run: async () => {
          try {
            await restore();
          } catch (err) {
            const code = restoreRefusal(err);
            if (code === null) throw err;
            return refusalCopy(code, what);
          } finally {
            onSettled?.();
          }
          relist(scope);
          return true;
        },
      };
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
          ended = await (target.kind === "link"
            ? revokeHostShare(path, target.token, { restorable: true })
            : revokeHostRoom(path, target.sessionId, { restorable: true }));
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
        announceEnded(
          target.kind === "link"
            ? LINK_UNDO
            : // The note belongs to Undo: with no Undo shown there is nothing to qualify.
              roomUndoCopy(
                undoDwellMs(ended.restoreMs) === null ? 0 : ended.notRestorable,
              ),
          target.kind,
          ended,
          async () => {
            if (target.kind === "link") {
              await restoreHostShare(path, target.token);
              return;
            }
            await restoreHostRoom(path, target.sessionId);
            useRecordHostStore.getState().liftEnded(target.sessionId);
          },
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

  const endRoom = useCallback(
    (sessionId: string, focus?: () => HTMLElement | null) =>
      end({ kind: "room", sessionId }, focus),
    [end],
  );

  const value = useMemo<ShareFlow>(
    () => ({
      rows,
      loaded,
      listFailed,
      choices,
      setChoices,
      busy,
      creatingReview,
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
      stop,
      createRecord,
      replaceInvite,
      endRoom,
      endRoomAsync,
    }),
    [
      rows,
      loaded,
      listFailed,
      choices,
      busy,
      creatingReview,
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
      stop,
      createRecord,
      replaceInvite,
      endRoom,
      endRoomAsync,
    ],
  );
  return <Flow.Provider value={value}>{children}</Flow.Provider>;
}
