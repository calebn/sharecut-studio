import { useCallback, useState } from "react";
import {
  type HostListenUpdate,
  type HostRevoked,
  listenActionMessage,
  pauseHostShare,
  undoHostListenLink,
  updateHostListenLink,
} from "../../api";
import { useDawStore } from "../../state/dawStore";
import { errorMessage } from "../../utils/apiError";
import { toastCopy } from "../../utils/toastCatalog";
import type { UndoCopy } from "./shareUndo";
import { LISTEN_UPDATE_UNDO } from "./shareUndo";

export function dismissShareUndoToast(): void {
  const daw = useDawStore.getState();
  if (daw.feedbackToast?.reverse?.share) {
    daw.dismissFeedbackToast(daw.feedbackToast.id);
  }
}

function findCopyListenButton(): HTMLElement | null {
  if (typeof document === "undefined") return null;
  const region = document.querySelector<HTMLElement>(
    '[role="region"][aria-label="Listen link"], section[aria-label="Listen link"]',
  );
  if (!region) return null;
  for (const btn of region.querySelectorAll<HTMLButtonElement>("button")) {
    const label = (
      btn.getAttribute("aria-label") ??
      btn.textContent ??
      ""
    ).trim();
    if (/^(Copy|Share|Copied) listen link$/i.test(label)) return btn;
  }
  return null;
}

function findListenRailRow(): HTMLElement | null {
  if (typeof document === "undefined") return null;
  const nav = document.querySelector<HTMLElement>(
    'nav[aria-label="Deliver outputs"]',
  );
  if (!nav) return null;
  for (const btn of nav.querySelectorAll<HTMLButtonElement>("button")) {
    const label = (
      btn.getAttribute("aria-label") ??
      btn.textContent ??
      ""
    ).trim();
    if (label.startsWith("Listen link")) return btn;
  }
  return null;
}

export function focusCopyIfOnTrigger(pressedEl: Element | null): void {
  requestAnimationFrame(() => {
    if (
      pressedEl &&
      typeof document !== "undefined" &&
      document.activeElement !== pressedEl
    ) {
      return;
    }
    findCopyListenButton()?.focus();
  });
}

export type ListenUndoAnnouncer<S> = (
  copy: UndoCopy,
  what: "link" | "room",
  ended: HostRevoked,
  restore: () => Promise<void>,
  scope: S,
  focus?: () => HTMLElement | null,
  onSettled?: () => void,
) => void;

export async function performListenUpdate<S>({
  projectPath,
  token,
  scope,
  isSameProject,
  isCurrent,
  openBench,
  pressedEl,
  focusReturn,
  load,
  announceEnded,
  setError,
}: {
  projectPath: string;
  token: string;
  scope: S;
  isSameProject: (s: S) => boolean;
  isCurrent: (s: S) => boolean;
  openBench?: boolean;
  pressedEl: Element | null;
  focusReturn?: () => HTMLElement | null;
  load: (s: S) => Promise<void>;
  announceEnded: ListenUndoAnnouncer<S>;
  setError: (msg: string | null) => void;
}): Promise<HostListenUpdate | null> {
  try {
    const updated = await updateHostListenLink(projectPath, token, {
      restorable: true,
    });
    if (!isSameProject(scope)) return updated;
    if (openBench) {
      const daw = useDawStore.getState();
      if (daw.stage === "deliver") {
        daw.setDeliverView({
          open: "listen",
          pageOpen: true,
          personOpened: true,
        });
      }
    }
    await load(scope);
    if (isCurrent(scope)) {
      focusCopyIfOnTrigger(pressedEl);
    }
    const focusAfterUndo = () => {
      if (!isSameProject(scope)) return null;
      // The caller's own target first: the toast stays usable only over the
      // dialog that holds it, and Deliver's controls sit behind Invite.
      return (
        focusReturn?.() ?? findCopyListenButton() ?? findListenRailRow() ?? null
      );
    };
    announceEnded(
      LISTEN_UPDATE_UNDO,
      "link",
      {
        restorableUntil: updated.restorableUntil,
        restoreMs: updated.restoreMs,
        notRestorable: 0,
      },
      async () => {
        await undoHostListenLink(projectPath, token);
      },
      scope,
      focusAfterUndo,
    );
    return updated;
  } catch (err) {
    if (isCurrent(scope)) {
      setError(listenActionMessage(err) ?? errorMessage(err));
    }
    return null;
  }
}

export async function performSharePause<S>({
  projectPath,
  token,
  paused,
  label,
  scope,
  isCurrent,
  load,
  announce,
  setError,
}: {
  projectPath: string;
  token: string;
  paused: boolean;
  label: string;
  scope: S;
  isCurrent: (s: S) => boolean;
  load: (s: S) => Promise<void>;
  announce: (msg: string) => void;
  setError: (msg: string | null) => void;
}): Promise<boolean> {
  try {
    await pauseHostShare(projectPath, token, paused);
    await load(scope);
    if (isCurrent(scope)) {
      announce(
        paused
          ? toastCopy("share.linkPaused", label)
          : toastCopy("share.linkResumed", label),
      );
    }
    return true;
  } catch (err) {
    if (isCurrent(scope)) setError(errorMessage(err));
    return false;
  }
}

export function useSharePauseAction<S>({
  resetKey,
  rows,
  scopeNow,
  begin,
  finish,
  isCurrent,
  load,
  announce,
  setError,
}: {
  resetKey: string;
  rows: () => readonly { token: string; docs_role?: string | null }[];
  scopeNow: () => S & { projectPath: string };
  begin: (s: S & { projectPath: string }, kind?: "visit" | "end") => unknown;
  finish: (owner: never) => void;
  isCurrent: (s: S & { projectPath: string }) => boolean;
  load: (s: S & { projectPath: string }) => Promise<void>;
  announce: (msg: string) => void;
  setError: (msg: string | null) => void;
}) {
  const [pausingState, setPausingState] = useState<{
    token: string;
    key: string;
  } | null>(null);
  const pausingToken =
    pausingState && pausingState.key === resetKey ? pausingState.token : null;
  const pause = useCallback(
    (token: string, paused: boolean) => {
      const scope = scopeNow();
      const owner = begin(scope, "visit");
      if (!owner) return false;
      const opKey = resetKey;
      setPausingState({ token, key: opKey });
      const row = rows().find((r) => r.token === token);
      const label = row?.docs_role
        ? `${row.docs_role.charAt(0).toUpperCase()}${row.docs_role.slice(1)} link`
        : "Review link";
      void performSharePause({
        projectPath: scope.projectPath,
        token,
        paused,
        label,
        scope,
        isCurrent,
        load,
        announce,
        setError,
      }).finally(() => {
        setPausingState((cur) =>
          cur && cur.token === token && cur.key === opKey ? null : cur,
        );
        finish(owner as never);
      });
      return true;
    },
    [
      announce,
      begin,
      finish,
      isCurrent,
      load,
      resetKey,
      rows,
      scopeNow,
      setError,
    ],
  );
  return { pausingToken, pause };
}

export function useUpdateListenAction<S>({
  scopeNow,
  begin,
  finish,
  setListenAction,
  isSameProject,
  isCurrent,
  load,
  announceEnded,
  setError,
}: {
  scopeNow: () => S & { projectPath: string };
  begin: (s: S & { projectPath: string }, kind?: "visit" | "end") => unknown;
  finish: (owner: never) => void;
  setListenAction: (v: "making" | "updating" | null) => void;
  isSameProject: (s: S & { projectPath: string }) => boolean;
  isCurrent: (s: S & { projectPath: string }) => boolean;
  load: (s: S & { projectPath: string }) => Promise<void>;
  announceEnded: ListenUndoAnnouncer<S>;
  setError: (msg: string | null) => void;
}) {
  return useCallback(
    (
      token: string,
      options?: { openBench?: boolean; focusReturn?: () => HTMLElement | null },
    ) => {
      const scope = scopeNow();
      const owner = begin(scope, "visit");
      if (!owner) return false;
      setListenAction("updating");
      const pressedEl =
        typeof document !== "undefined" ? document.activeElement : null;
      void performListenUpdate({
        projectPath: scope.projectPath,
        token,
        scope,
        isSameProject,
        isCurrent,
        openBench: options?.openBench,
        pressedEl,
        focusReturn: options?.focusReturn,
        load,
        announceEnded,
        setError,
      }).finally(() => finish(owner as never));
      return true;
    },
    [
      announceEnded,
      begin,
      finish,
      isCurrent,
      isSameProject,
      load,
      scopeNow,
      setError,
      setListenAction,
    ],
  );
}
