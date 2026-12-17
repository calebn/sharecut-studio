import {
  type HostListenUpdate,
  type HostRevoked,
  listenActionMessage,
  undoHostListenLink,
  updateHostListenLink,
} from "../../api";
import { useDawStore } from "../../state/dawStore";
import { errorMessage } from "../../utils/apiError";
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
      return (
        findCopyListenButton() ?? findListenRailRow() ?? focusReturn?.() ?? null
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
