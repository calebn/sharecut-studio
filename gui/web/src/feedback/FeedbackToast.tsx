import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { createPortal } from "react-dom";
import { shallow } from "zustand/shallow";
import { registerFeedbackToastHandlers } from "../commands/feedbackToast";
import { executePointerCommand } from "../commands/pointer";
import {
  readyAfterSaveCopy,
  runsAfterSaveCopy,
  useWaitingMove,
} from "../commands/undoWait";
import { useDawStore } from "../state/dawStore";
import type { ReverseAction } from "../state/types";
import { useDaw } from "../state/useDaw";
import { useDocumentBusy } from "../state/useDocumentBusy";
import type { HistoryEntryId } from "../types/project";
import { Toast } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { registerFocusHold } from "../ui/focusHold";
import { isValidFocusTarget } from "../ui/focusTarget";
import {
  innermostModalPanel,
  modalOpen,
  subscribeModalOpen,
} from "../ui/modalGate";
import { claimTopLayerFloor } from "../ui/topLayerFloor";
import { errorMessage, isPermanentRejection } from "../utils/apiError";
import { entryPlace } from "../utils/entryUndone";
import { plainError } from "../utils/plainError";
import { toastCopy } from "../utils/toastCatalog";
import { undoneText } from "../utils/undoneText";
import {
  FEEDBACK_FOCUS_ATTRIBUTE,
  hasValidFocusedFeedbackAction,
  isValidFeedbackAction,
} from "./feedbackActionFocus";
import { useToastDock } from "./toastDock";
import { useToastProgress } from "./useToastProgress";

/** Safari reports a fully shown card a hair under 1 at fractional zoom or toolbar heights. */
const VISIBLE_RATIO = 0.95;

const SHEET =
  ':is(.bottom-sheet[role="dialog"], .sys-inspector[role="dialog"])';

function toastHost(panel: HTMLElement | null): HTMLElement | null {
  return panel?.querySelector<HTMLElement>("[data-hosts-toast]") ?? null;
}

function currentSheetClose(host: HTMLElement | null): HTMLElement | null {
  if (modalOpen()) {
    const panel = innermostModalPanel();
    const close =
      toastHost(panel) && panel?.querySelector<HTMLElement>(".dialog-close");
    return close && isValidFocusTarget(close) ? close : null;
  }
  const closes = host
    ? (host.closest(SHEET)?.querySelectorAll<HTMLElement>(".dialog-close") ??
      [])
    : document.querySelectorAll<HTMLElement>(`${SHEET} .dialog-close`);
  const close = [...closes].at(-1) ?? null;
  return isValidFocusTarget(close) ? close : null;
}

function restoreOrigin(target: HTMLElement | null): HTMLElement | null {
  if (!isValidFocusTarget(target)) return null;
  return !modalOpen() || innermostModalPanel()?.contains(target)
    ? target
    : null;
}

export function FeedbackToast({ host = null }: { host?: HTMLElement | null }) {
  const { toast, headId, history, projectPath } = useDaw((s) => ({
    toast: s.feedbackToast,
    headId: s.project?.history?.head_id ?? null,
    history: s.project?.history ?? null,
    projectPath: s.projectPath,
  }));
  // An edit still on its way may make this toast's entry stale once it lands.
  // A press waits for it and runs only if the entry is still the newest step.
  const progress = useToastProgress(toast);
  const saving = useDocumentBusy(projectPath);
  const waiting = useWaitingMove(projectPath);
  const [undoing, setUndoing] = useState(false);
  const [acting, setActing] = useState(false);
  const reversing = useRef<ReverseAction | null>(null);
  const [reversingId, setReversingId] = useState<number | null>(null);
  const [retry, setRetry] = useState<{ id: number; message: string } | null>(
    null,
  );
  const regionRef = useRef<HTMLDivElement>(null);
  const [portal] = useState(() => {
    const region = document.createElement("section");
    region.setAttribute("aria-label", "Status messages");
    return region;
  });
  const returnFocusRef = useRef<HTMLElement | null>(null);
  const preF8FocusRef = useRef<HTMLElement | null>(null);
  const progressOriginRef = useRef<HTMLElement | null>(null);
  const progressFocusRef = useRef(false);
  const stopDeferredReturn = useRef<(() => void) | null>(null);
  const remembered = portal.querySelector<HTMLElement>(
    `[${FEEDBACK_FOCUS_ATTRIBUTE}]`,
  );
  const modal = useSyncExternalStore(subscribeModalOpen, modalOpen);
  const modalPanel = useSyncExternalStore(
    subscribeModalOpen,
    innermostModalPanel,
  );
  const share = toast?.reverse?.share;
  const origin = share ? (toast?.returnFocus?.() ?? null) : null;
  const modalActionOrigin =
    origin?.isConnected && modalPanel?.contains(origin)
      ? origin.id
      : toastHost(modalPanel)?.id;
  useToastDock(regionRef, toast != null && host == null);
  const covered = modal && !modalActionOrigin;
  const floating = toast != null && host == null && !covered;
  useLayoutEffect(() => {
    portal.inert = covered;
  }, [covered, portal]);
  useLayoutEffect(() => {
    const region = regionRef.current;
    return floating && region ? claimTopLayerFloor(region) : undefined;
  }, [floating]);

  useLayoutEffect(() => {
    const forgetFocus = () => {
      portal
        .querySelector(`[${FEEDBACK_FOCUS_ATTRIBUTE}]`)
        ?.removeAttribute(FEEDBACK_FOCUS_ATTRIBUTE);
      returnFocusRef.current = null;
      preF8FocusRef.current = null;
      progressOriginRef.current = null;
      progressFocusRef.current = false;
      stopDeferredReturn.current?.();
      stopDeferredReturn.current = null;
    };
    const rememberFocus = (event: FocusEvent) => {
      if (event.target instanceof HTMLElement) {
        const previous = returnFocusRef.current;
        const f8Origin = preF8FocusRef.current;
        forgetFocus();
        if (
          portal.contains(event.target) &&
          isValidFeedbackAction(event.target)
        ) {
          event.target.setAttribute(FEEDBACK_FOCUS_ATTRIBUTE, "");
          const toast = useDawStore.getState().feedbackToast;
          if (toast?.progressJob) {
            progressFocusRef.current = true;
            progressOriginRef.current = toast.returnFocus?.() ?? null;
          }
          const related =
            event.relatedTarget instanceof HTMLElement
              ? event.relatedTarget
              : null;
          preF8FocusRef.current = f8Origin;
          returnFocusRef.current =
            (toast?.reverse?.share || toast?.progressJob
              ? restoreOrigin(toast.returnFocus?.() ?? null)
              : null) ??
            restoreOrigin(f8Origin) ??
            (toast?.progressJob && related
              ? restoreOrigin(portal.contains(related) ? previous : related)
              : null) ??
            currentSheetClose(portal.parentElement);
        } else if (portal.contains(event.target) && f8Origin) {
          preF8FocusRef.current = f8Origin;
          returnFocusRef.current =
            restoreOrigin(f8Origin) ?? currentSheetClose(portal.parentElement);
        }
      }
    };
    const outsidePointer = (event: PointerEvent) => {
      if (event.target instanceof Node && !portal.contains(event.target))
        forgetFocus();
    };
    const unsubscribe = useDawStore.subscribe((state, previous) => {
      if (
        state.projectEpoch !== previous.projectEpoch ||
        state.projectPath !== previous.projectPath ||
        (state.remoteSelectionRevision === previous.remoteSelectionRevision &&
          !shallow(state.selection, previous.selection))
      )
        forgetFocus();
    });
    document.addEventListener("focusin", rememberFocus);
    document.addEventListener("pointerdown", outsidePointer, true);
    return () => {
      document.removeEventListener("focusin", rememberFocus);
      document.removeEventListener("pointerdown", outsidePointer, true);
      unsubscribe();
      stopDeferredReturn.current?.();
    };
  }, [portal]);

  useLayoutEffect(() => {
    const focused = portal.querySelector<HTMLElement>(
      `[${FEEDBACK_FOCUS_ATTRIBUTE}]`,
    );
    (host ?? document.body).append(portal);
    returnFocusRef.current = focused ? currentSheetClose(host) : null;
    if (!modalOpen() && isValidFeedbackAction(focused)) {
      focused.focus({ preventScroll: true });
      if (document.activeElement !== focused) {
        focused.removeAttribute(FEEDBACK_FOCUS_ATTRIBUTE);
        returnFocusRef.current = null;
        currentSheetClose(host)?.focus({ preventScroll: true });
      }
    }
  }, [host, portal]);
  useLayoutEffect(() => () => portal.remove(), [portal]);
  useLayoutEffect(() => registerFocusHold(hasValidFocusedFeedbackAction), []);
  const [visibility, setVisibility] = useState<"visible" | "clipped">(
    "visible",
  );
  useLayoutEffect(() => {
    const card = regionRef.current?.querySelector(".ui-toast");
    if (!card) {
      setVisibility("visible");
      return;
    }
    setVisibility("clipped");
    const observer = new IntersectionObserver(
      ([entry]) => {
        setVisibility(
          entry?.isIntersecting && entry.intersectionRatio >= VISIBLE_RATIO
            ? "visible"
            : "clipped",
        );
      },
      { threshold: [0, VISIBLE_RATIO, 1] },
    );
    observer.observe(card);
    return () => observer.disconnect();
  }, [host, toast?.id]);
  const undoEntry =
    toast?.undo != null &&
    headId != null &&
    (toast.undo === headId ||
      headId === toast.baseHead ||
      toast.merged?.entries.includes(headId))
      ? toast.undo
      : null;

  // A merged toast retires once its oldest entry is undone; the newest otherwise.
  const retireEntry =
    toast?.merged?.entries.at(-1) ??
    toast?.undo ??
    toast?.lapsed?.entries.at(-1) ??
    null;
  // Latched per toast: a new edit that drops the entry must not bring back the claim.
  const latch = useRef<{ id: number; retired: boolean } | null>(null);
  const place =
    toast != null && toast.tone !== "error" && !undoing && retireEntry != null
      ? entryPlace(history, retireEntry)
      : "present";
  if (latch.current?.id !== toast?.id)
    latch.current = toast ? { id: toast.id, retired: false } : null;
  if (latch.current) {
    if (place === "undone") latch.current.retired = true;
    else if (place === "present") latch.current.retired = false;
  }
  const retired = latch.current?.retired === true;
  const toastId = toast?.id;
  const toastMessage = toast?.message;
  const spokenFor = useRef<number | undefined>(undefined);
  useEffect(() => {
    if (!retired) spokenFor.current = undefined;
    else if (toastMessage && spokenFor.current !== toastId) {
      spokenFor.current = toastId;
      useDawStore
        .getState()
        .announceStatus(undoneText(toastMessage), { toast: false });
    }
  }, [toastId, retired, toastMessage]);

  useLayoutEffect(() => {
    const focused =
      remembered ??
      portal.querySelector<HTMLElement>(`[${FEEDBACK_FOCUS_ATTRIBUTE}]`);
    if (
      !portal.isConnected ||
      !focused?.hasAttribute(FEEDBACK_FOCUS_ATTRIBUTE) ||
      isValidFeedbackAction(focused)
    )
      return;
    focused.removeAttribute(FEEDBACK_FOCUS_ATTRIBUTE);
    const target =
      (progressFocusRef.current
        ? restoreOrigin(returnFocusRef.current)
        : null) ??
      restoreOrigin(origin) ??
      restoreOrigin(preF8FocusRef.current) ??
      restoreOrigin(toast?.returnFocus?.() ?? null) ??
      currentSheetClose(host);
    returnFocusRef.current = null;
    const active = document.activeElement;
    if (active !== focused && active !== document.body) return;
    if (isValidFocusTarget(target)) {
      target.focus({ preventScroll: true });
      return;
    }
    // The initiating Export button is temporarily disabled while cancelling.
    // Keep focus on the toast's Dismiss until the original control is usable.
    const progressOrigin = progressOriginRef.current;
    const fallback = portal.querySelector<HTMLElement>("[data-toast-dismiss]");
    if (
      !progressOrigin?.isConnected ||
      !progressOrigin.matches(":disabled, [aria-disabled='true']") ||
      modalOpen() ||
      !isValidFocusTarget(fallback)
    )
      return;
    fallback.focus({ preventScroll: true });
    const restore = () => {
      const active = document.activeElement;
      if (active !== fallback || !progressOrigin.isConnected || modalOpen()) {
        observer.disconnect();
        return;
      }
      const target = restoreOrigin(progressOrigin);
      if (target) {
        observer.disconnect();
        target.focus({ preventScroll: true });
      }
    };
    const observer = new MutationObserver(restore);
    observer.observe(progressOrigin, {
      attributes: true,
      attributeFilter: ["disabled", "aria-disabled"],
    });
    stopDeferredReturn.current = () => observer.disconnect();
    restore();
  });

  const toastReturn = useRef<HTMLElement | null>(null);
  useLayoutEffect(() => {
    const target = restoreOrigin(toast?.returnFocus?.() ?? null);
    if (target) {
      toastReturn.current = target;
      returnFocusRef.current = target;
    } else if (toast && toastReturn.current) {
      if (returnFocusRef.current === toastReturn.current)
        returnFocusRef.current = null;
      toastReturn.current = null;
    }
  }, [toast, modal, modalPanel]);

  useEffect(() => {
    if (
      (toast?.undo && (undoEntry == null || retired)) ||
      (retired && toast?.lapsed && !toast.lapsed.undone)
    ) {
      useDawStore.getState().dropFeedbackUndo(toast.id, retired);
    }
  }, [toast, undoEntry, retired]);

  // A merged toast half walked back would count edits that are gone and Undo all would be refused as stale.
  const newest = toast?.merged?.entries[0];
  const partlyWalkedBack =
    toast?.merged != null &&
    !undoing &&
    !retired &&
    newest != null &&
    entryPlace(history, newest) === "undone";
  useEffect(() => {
    if (partlyWalkedBack && toast)
      useDawStore.getState().dismissFeedbackToast(toast.id);
  }, [partlyWalkedBack, toast]);

  const undo = async (
    message: string,
    entries: readonly HistoryEntryId[],
    onUndone: (() => void) | undefined,
    reopen: ReverseAction | undefined,
  ) => {
    setUndoing(true);
    let undone = 0;
    try {
      for (const expectedHeadId of entries) {
        const result = await executePointerCommand("history.undo", {
          expectedHeadId,
        });
        if (result.status !== "ok") break;
        undone += 1;
      }
      if (undone === entries.length) {
        useDawStore.getState().announceStatus(undoneText(message));
        onUndone?.();
        if (reopen) {
          try {
            const outcome = await reopen.run();
            useDawStore
              .getState()
              .announceStatus(
                outcome === true
                  ? reopen.done
                  : outcome === false
                    ? toastCopy("feedback.reopenCheckFailed")
                    : outcome,
                outcome === true ? undefined : { tone: "error" },
              );
          } catch (e) {
            useDawStore
              .getState()
              .announceStatus(
                toastCopy("feedback.reopenCheckError", errorMessage(e)),
                { tone: "error" },
              );
          }
        }
      } else if (undone > 0) {
        useDawStore
          .getState()
          .announceStatus(
            toastCopy("feedback.undoPartialStale", undone, entries.length),
            { tone: "error" },
          );
      }
    } catch (e) {
      useDawStore
        .getState()
        .announceStatus(
          toastCopy(
            "feedback.undoFailed",
            errorMessage(e),
            undone,
            entries.length,
          ),
          { tone: "error" },
        );
    } finally {
      setUndoing(false);
    }
  };

  const reverse = async (
    action: ReverseAction,
    id: number,
    returnFocus: (() => HTMLElement | null) | null,
  ) => {
    const { run, done, share } = action;
    const isCurrent = () => {
      const state = useDawStore.getState();
      return (
        state.feedbackToast?.id === id &&
        (!share ||
          (share.projectPath === state.projectPath &&
            share.projectEpoch === state.projectEpoch))
      );
    };
    if (reversing.current || !isCurrent()) return;
    const focusOrigin = () => {
      const active = document.activeElement;
      if (!active || active === document.body || portal.contains(active))
        (
          restoreOrigin(returnFocus?.() ?? null) ??
          restoreOrigin(preF8FocusRef.current)
        )?.focus({ preventScroll: true });
    };
    if (share && share.deadline <= Date.now()) {
      focusOrigin();
      useDawStore
        .getState()
        .announceStatus(toastCopy("feedback.undoExpired"), { tone: "error" });
      return;
    }
    reversing.current = action;
    setReversingId(id);
    setRetry(null);
    try {
      const outcome = await run();
      if (share && !isCurrent()) return;
      focusOrigin();
      if (outcome === true) {
        useDawStore.getState().announceStatus(done);
      } else {
        useDawStore
          .getState()
          .announceStatus(
            outcome === false ? toastCopy("feedback.undoStale") : outcome,
            { tone: "error" },
          );
      }
    } catch (e) {
      if (share && !isCurrent()) return;
      const message = toastCopy("feedback.undoFailed", errorMessage(e));
      if (share && Date.now() < share.deadline && !isPermanentRejection(e)) {
        setRetry({ id, message: plainError(message) });
        useDawStore
          .getState()
          .announceStatus(message, { tone: "error", toast: false });
        const active = document.activeElement;
        if (!active || active === document.body)
          restoreOrigin(returnFocus?.() ?? null)?.focus({
            preventScroll: true,
          });
      } else {
        focusOrigin();
        useDawStore.getState().announceStatus(message, { tone: "error" });
      }
    } finally {
      reversing.current = null;
      setReversingId(null);
    }
  };

  const act = async (run: () => void | Promise<void>) => {
    setActing(true);
    try {
      await run();
    } finally {
      setActing(false);
    }
  };

  const reversal = toast?.reverse ?? null;
  const shareRetry =
    share && retry?.id === toast?.id ? retry?.message : undefined;
  const onUndo =
    toast && undoEntry && !retired
      ? () => {
          if (undoing) return;
          void undo(
            toast.message,
            toast.merged?.entries ?? [undoEntry],
            toast.onUndone,
            toast.reopen,
          );
        }
      : toast && reversal
        ? () => void reverse(reversal, toast.id, toast.returnFocus)
        : undefined;

  const runnableAction =
    toast?.action && !retired && (undoEntry != null || toast.undo == null)
      ? toast.action
      : undefined;
  const focusToastRef = useRef<() => boolean>(() => false);
  const undoToastRef = useRef<() => boolean>(() => false);
  focusToastRef.current = () => {
    const root = regionRef.current;
    if (!root) return false;
    const caller = root.ownerDocument.activeElement;
    const prior =
      caller instanceof HTMLElement && !portal.contains(caller) ? caller : null;
    const target =
      root.querySelector<HTMLElement>(
        'button:not([data-toast-dismiss]):not(:disabled, [aria-disabled="true"]), [href]:not([aria-disabled="true"])',
      ) ?? root.querySelector<HTMLElement>(".ui-toast");
    if (!target) return false;
    if (prior) preF8FocusRef.current = prior;
    if (!target.hasAttribute("tabindex") && target.tagName !== "BUTTON") {
      target.setAttribute("tabindex", "-1");
    }
    target.focus();
    const resolvedOrigin =
      restoreOrigin(preF8FocusRef.current) ??
      currentSheetClose(portal.parentElement) ??
      restoreOrigin(
        root.ownerDocument.querySelector<HTMLElement>(
          'main [tabindex]:not([tabindex="-1"]), main button:not(:disabled, [aria-disabled="true"])',
        ),
      );
    returnFocusRef.current = resolvedOrigin;
    return true;
  };
  undoToastRef.current = () => {
    if (!onUndo) return false;
    onUndo();
    return true;
  };
  useEffect(
    () =>
      registerFeedbackToastHandlers({
        focus: () => focusToastRef.current(),
        undo: () => undoToastRef.current(),
      }),
    [],
  );
  const undoQueued =
    waiting?.action === "undo" &&
    waiting.target !== null &&
    waiting.target === toast?.undo;
  return createPortal(
    <Toast
      className={
        host
          ? "ui-toast-region--app ui-toast-region--inspector-flow"
          : "ui-toast-region--app"
      }
      regionRef={regionRef}
      returnFocusRef={returnFocusRef}
      toast={
        toast && retired
          ? { ...toast, message: undoneText(toast.message) }
          : toast
      }
      onDismiss={() => {
        if (!toast) return;
        const held = portal.contains(document.activeElement);
        const origin =
          restoreOrigin(toast.returnFocus?.() ?? null) ??
          restoreOrigin(returnFocusRef.current) ??
          restoreOrigin(preF8FocusRef.current) ??
          currentSheetClose(portal.parentElement) ??
          restoreOrigin(
            portal.ownerDocument.querySelector<HTMLElement>(
              'main [tabindex]:not([tabindex="-1"]), main button:not(:disabled, [aria-disabled="true"])',
            ),
          );
        preF8FocusRef.current = null;
        useDawStore.getState().dismissFeedbackToast(toast.id);
        if (held) origin?.focus({ preventScroll: true });
      }}
      progress={progress ?? undefined}
      onUndo={onUndo}
      timeoutMs={toast?.dwellMs ?? undefined}
      restartKey={retired}
      expiresAtMs={reversingId === toast?.id ? undefined : share?.deadline}
      modalActionOrigin={modalActionOrigin || undefined}
      undoLabel={toast?.merged ? "Undo all" : undefined}
      undoAriaLabel={toast?.reverse?.undoAriaLabel ?? toast?.undoAriaLabel}
      actionLabel={toast?.action?.label}
      onAction={runnableAction ? () => void act(runnableAction.run) : undefined}
      actionDisabledReason={
        acting || undoing || undoQueued ? BUSY_REASON : undefined
      }
      undoDisabledReason={
        undoing || acting || reversingId !== null ? BUSY_REASON : undefined
      }
      undoNote={
        share
          ? shareRetry
          : undoQueued
            ? runsAfterSaveCopy("undo")
            : saving
              ? readyAfterSaveCopy("undo")
              : undefined
      }
      visibility={visibility}
    />,
    portal,
  );
}
