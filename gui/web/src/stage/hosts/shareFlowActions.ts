import type { Dispatch, MutableRefObject, SetStateAction } from "react";
import { createHostShare, type HostRevoked } from "../../api";
import { execute } from "../../commands/execute";
import type { ExecuteResult } from "../../commands/types";
import {
  END_ROOM_UNCHECKED_REASON,
  earlierRoomEndable,
  listSharesWithLiveKeys,
  RECORD_END_RUNNING,
  replaceInviteWithLiveKeys,
  type useHostRoomReader,
  useRecordHostStore,
} from "../../record";
import {
  createRecoveryOf,
  roomCreatedAt,
  type ShareChoices,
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
import { focusCopyIfOnTrigger } from "./listenLinkFlow";
import { ANOTHER_CHANGE, type EndResult } from "./shareFlowContext";
import {
  deliverCreatedLink,
  deliverRecordInviteUrl,
  type LinkDeliveryCallbacks,
} from "./shareLinkDelivery";
import type { EndFocus } from "./shareListeners";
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
  type AnnounceAfterVisit,
  type CreateRequest,
  copyWhenMade,
  type Ending,
  inviteSheetShown,
  isRoomGone,
  linkNameOf,
  NOTHING_TO_UNDO,
  OTHER_ROOM_ONLY,
  type Owner,
  type Scope,
  visitLines,
  visitReporter,
} from "./shareVisit";

type HostRoomReader = ReturnType<ReturnType<typeof useHostRoomReader>>;

/** Loads the project's active share rows when the caller's load generation is still current. */
export async function performLoadShares({
  scope,
  loadGeneration,
  listFailure,
  endFocus,
  isCurrent,
  setRows,
  setLoaded,
  setListFailed,
  setError,
}: {
  scope: Scope;
  loadGeneration: MutableRefObject<number>;
  listFailure: MutableRefObject<string | null>;
  endFocus: MutableRefObject<EndFocus | null>;
  isCurrent: (scope: Scope) => boolean;
  setRows: Dispatch<SetStateAction<readonly HostShareRow[]>>;
  setLoaded: Dispatch<SetStateAction<boolean>>;
  setListFailed: Dispatch<SetStateAction<boolean>>;
  setError: Dispatch<SetStateAction<string | null>>;
}): Promise<void> {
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
}

export type ShareCreateDeps = {
  staleRequest: MutableRefObject<CreateRequest | null>;
  beginCopy: () => number;
  announceAfterVisit: AnnounceAfterVisit;
  isCurrent: (scope: Scope) => boolean;
  deliveryCallbacks: () => LinkDeliveryCallbacks;
  load: (scope: Scope) => Promise<void>;
  setRefreshFor: Dispatch<
    SetStateAction<{ choices: ShareChoices; listen: boolean } | null>
  >;
  setRecovery: Dispatch<SetStateAction<ShareCreateRecovery>>;
  setError: Dispatch<SetStateAction<string | null>>;
  setLinkWarning: Dispatch<SetStateAction<ShareLinkWarning | null>>;
};

/**
 * Awaits a minted share link, copies or shares it, updates recovery/warning state,
 * and reloads the host share list.
 */
export async function performFinishCreate(
  request: CreateRequest,
  minted: Promise<HostShareRow>,
  deps: ShareCreateDeps,
): Promise<void> {
  const {
    staleRequest,
    beginCopy,
    announceAfterVisit,
    isCurrent,
    deliveryCallbacks,
    load,
    setRefreshFor,
    setRecovery,
    setError,
    setLinkWarning,
  } = deps;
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
  if (carry.warning && isCurrent(request.scope)) setLinkWarning(carry.warning);
}

/** Mints a listen or review share link and hands the promise to `performFinishCreate`. */
export function performStartCreate(
  request: CreateRequest,
  pressedEl: Element | null,
  deps: ShareCreateDeps,
): Promise<void> {
  return performFinishCreate(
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
      if (request.listen && !request.viaShare && deps.isCurrent(request.scope))
        focusCopyIfOnTrigger(pressedEl);
      return created;
    }),
    deps,
  );
}

/** Refreshes the mix via the command bus and retries the pending share creation on success. */
export async function performRefreshMix({
  retry,
  message,
  isCurrent,
  setRecovery,
  startCreate,
  setError,
}: {
  retry: CreateRequest;
  message: string;
  isCurrent: (scope: Scope) => boolean;
  setRecovery: Dispatch<SetStateAction<ShareCreateRecovery>>;
  startCreate: (
    request: CreateRequest,
    pressedEl?: Element | null,
  ) => Promise<void>;
  setError: Dispatch<SetStateAction<string | null>>;
}): Promise<void> {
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
  }
}

/** Replaces a record invite link, starts clipboard copy immediately, and reloads the list. */
export async function performReplaceInvite({
  scope,
  sourceToken,
  beginCopy,
  isCurrent,
  announceAfterVisit,
  deliveryCallbacks,
  load,
  setError,
}: {
  scope: Scope;
  sourceToken: string;
  beginCopy: () => number;
  isCurrent: (scope: Scope) => boolean;
  announceAfterVisit: AnnounceAfterVisit;
  deliveryCallbacks: () => LinkDeliveryCallbacks;
  load: (scope: Scope) => Promise<void>;
  setError: Dispatch<SetStateAction<string | null>>;
}): Promise<void> {
  const made = replaceInviteWithLiveKeys(scope.projectPath, sourceToken);
  const turn = beginCopy();
  const copying = copyWhenMade(
    made,
    () => isCurrent(scope),
    (share) => share.url,
  );
  const lost = visitLines("Record invite", "replaced");
  try {
    const share = await made;
    const who = share.record_role === "producer" ? "Producer" : "Guest";
    const lines = visitLines(`${who} link`, "replaced");
    const report = visitReporter(announceAfterVisit, scope, turn, false, lines);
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
      visitReporter(announceAfterVisit, scope, turn, false, lost).failed(err);
    }
  }
}

/**
 * Announces an ended link or room and, while the server still honors it, offers Undo.
 * The server owns the window: the toast only leaves a little sooner.
 */
export function announceShareEnded(
  {
    copy,
    what,
    ended,
    restore,
    scope,
    focus,
    onSettled,
  }: {
    copy: UndoCopy;
    what: "link" | "room";
    ended: HostRevoked;
    restore: () => Promise<void>;
    scope: Scope;
    focus?: () => HTMLElement | null;
    onSettled?: () => void;
  },
  {
    setStatus,
    announceStatus,
    relist,
  }: {
    setStatus: Dispatch<SetStateAction<string | null>>;
    announceStatus: ReturnType<typeof useDawStore.getState>["announceStatus"];
    relist: (scope: Scope) => void;
  },
): void {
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
}

export type RevokeAnnounceDeps = {
  endFocus: MutableRefObject<EndFocus | null>;
  isSameProject: (scope: Scope) => boolean;
  isCurrent: (scope: Scope) => boolean;
  readHostRoom: () => HostRoomReader | null;
  announceEnded: (
    copy: UndoCopy,
    what: "link" | "room",
    ended: HostRevoked,
    restore: () => Promise<void>,
    scope: Scope,
    focus?: () => HTMLElement | null,
    onSettled?: () => void,
  ) => void;
  load: (scope: Scope) => Promise<void>;
  scopeNow: () => Scope;
  setError: Dispatch<SetStateAction<string | null>>;
};

/**
 * Revokes a link or room as restorable, forgets the room, and offers Undo. With `goneIsEnded`,
 * a room the server no longer has (404) counts as ended: nothing is left to turn off.
 */
export async function performRevokeAndAnnounce(
  target: Ending,
  scope: Scope,
  deps: RevokeAnnounceDeps,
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
): Promise<EndResult> {
  const {
    endFocus,
    isSameProject,
    isCurrent,
    readHostRoom,
    announceEnded,
    load,
    scopeNow,
    setError,
  } = deps;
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
        heading.parentElement?.closest<HTMLElement>('[tabindex="-1"]') ?? null;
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
}

/** Validates room endability, takes the end lock, and triggers `revokeAndAnnounce`. */
export function performEndTarget({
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
}: {
  target: Ending;
  focus?: () => HTMLElement | null;
  scopeNow: () => Scope;
  currentRows: () => readonly HostShareRow[];
  isCurrent: (scope: Scope) => boolean;
  readHostRoom: () => HostRoomReader | null;
  ignoreEnd: () => void;
  begin: (scope: Scope, kind?: Owner["kind"]) => Owner | null;
  finish: (owner: Owner) => void;
  revokeAndAnnounce: (
    target: Ending,
    scope: Scope,
    opts?: {
      focus?: () => HTMLElement | null;
      heading?: HTMLElement | null;
      trigger?: Element | null;
    },
  ) => Promise<EndResult>;
  setError: Dispatch<SetStateAction<string | null>>;
}): boolean {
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
}

/** Ends a record room directly from the Record stage once its readiness checks have passed. */
export async function performEndRoomAsync({
  sessionId,
  busyOwner,
  scopeNow,
  ignoreEnd,
  setBusy,
  revokeAndAnnounce,
  finish,
}: {
  sessionId: string;
  busyOwner: MutableRefObject<Owner | null>;
  scopeNow: () => Scope;
  ignoreEnd: () => void;
  setBusy: Dispatch<SetStateAction<boolean>>;
  revokeAndAnnounce: (
    target: Ending,
    scope: Scope,
    opts?: { goneIsEnded?: boolean },
  ) => Promise<EndResult>;
  finish: (owner: Owner) => void;
}): Promise<EndResult> {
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
}
