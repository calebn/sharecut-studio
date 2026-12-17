import {
  createContext,
  type RefObject,
  useCallback,
  useContext,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useTriggerLayoutEffect } from "../../hooks/useTriggerEffect";
import { useDawStore } from "../../state/dawStore";
import type { ShellBreakpoint } from "../../state/types";
import { visualViewportBox } from "../../ui/anchoredPlacement";
import { isValidFocusTarget } from "../../ui/focusTarget";
import { tokenHeightPx } from "../../ui/tokenHeight";
import { useModalOpen } from "../../ui/useModalOpen";
import { useResizeObserver } from "../../ui/useResizeObserver";
import { timelineChromeBottom } from "../../utils/timelineChrome";

type CompactTrackRoute = {
  inTools: boolean;
  initialMoreRequest: number | null;
  onInitialMoreHandled?: (request: number) => void;
};
export const CompactTrackActions = createContext<CompactTrackRoute>({
  inTools: false,
  initialMoreRequest: null,
});
export const useTrackActionsInTools = () =>
  useContext(CompactTrackActions).inTools;

const BAR = ".edit-workspace > .sys-actions--floating";

function menuTriggerFor(scope: ParentNode | null, target: HTMLElement) {
  const menu = target.closest('[role="menu"]');
  if (!menu?.id || !scope) return undefined;
  return Array.from(
    scope.querySelectorAll<HTMLElement>(
      '[aria-haspopup="menu"][aria-controls]',
    ),
  ).find((control) => control.getAttribute("aria-controls") === menu.id);
}

function trackActionNeedsRoom(frame: HTMLElement): boolean {
  const scroll = frame.querySelector<HTMLElement>(".timeline-scroll");
  const player = frame.querySelector<HTMLElement>(".stage-frame-player");
  if (!scroll || !player) return false;
  const lane = scroll.getBoundingClientRect();
  const bottom = player.getBoundingClientRect().top;
  if (lane.height <= 0 || bottom <= 0) return false;
  const viewport = visualViewportBox();
  const available =
    Math.min(lane.bottom, bottom, viewport.top + viewport.height) -
    Math.max(lane.top, timelineChromeBottom(scroll), viewport.top);
  const coarse = window.matchMedia?.("(pointer: coarse)")?.matches ?? false;
  const needed =
    tokenHeightPx(
      frame,
      coarse ? "--action-bar-height-touch" : "--action-bar-height",
    ) +
    2 +
    tokenHeightPx(frame, "--lane-height");
  return needed > 2 && available < needed;
}

type Restore = {
  key: string;
  label: string;
  trigger: HTMLElement | null;
  entered: boolean;
};

export function useCompactTrackActions(
  frame: RefObject<HTMLElement | null>,
  short: boolean,
  shell: ShellBreakpoint,
  tools: RefObject<HTMLButtonElement | null>,
): CompactTrackRoute {
  const key = useDawStore((s) =>
    s.stage === "edit" && !s.scriptFocus && s.selection?.kind === "track"
      ? JSON.stringify([
          s.projectPath,
          s.selection.trackId,
          s.selection.trackIds,
        ])
      : null,
  );
  const openSheet = useDawStore((s) => s.openSheet);
  const moreRequest = useDawStore((s) => s.moreRequest);
  const setOpenSheet = useDawStore((s) => s.setOpenSheet);
  const seenMore = useRef(moreRequest);
  const [initialMore, setInitialMore] = useState<{
    key: string;
    request: number;
  } | null>(null);
  const onInitialMoreHandled = useCallback((request: number) => {
    setInitialMore((current) =>
      current?.request === request ? null : current,
    );
  }, []);
  const modal = useModalOpen();
  const [routed, setRouted] = useState<string | null>(null);
  const restore = useRef<Restore | null>(null);
  const eligible = shell !== "phone" && key !== null;
  const inTools = eligible && routed === key;

  const update = () => {
    const el = frame.current;
    if (!eligible || !el || key === null) {
      restore.current = null;
      setRouted(null);
      return;
    }
    if (inTools && (openSheet === "tools" || modal)) return;
    const next = short && trackActionNeedsRoom(el) ? key : null;
    if (next === routed) return;
    if (next !== null) {
      const active = document.activeElement;
      const bar = el.querySelector(BAR);
      const focused =
        active instanceof HTMLElement
          ? (menuTriggerFor(bar, active) ??
            (bar?.contains(active) ? active : undefined))
          : undefined;
      if (focused) {
        restore.current = {
          key,
          label:
            focused.getAttribute("aria-label") ??
            focused.getAttribute("title") ??
            "",
          trigger: tools.current,
          entered: false,
        };
        if (isValidFocusTarget(tools.current)) tools.current.focus();
      }
    }
    setRouted(next);
  };
  useResizeObserver(
    [
      frame,
      () => frame.current?.querySelector(".timeline-scroll"),
      () => frame.current?.querySelector(".stage-frame-player"),
      () => frame.current?.querySelector(".timeline-ruler"),
      () => frame.current?.querySelector(".marker-lane"),
    ],
    update,
  );
  useTriggerLayoutEffect(() => {
    if (!eligible) return;
    const viewport = window.visualViewport;
    const pointer = window.matchMedia?.("(pointer: coarse)");
    window.addEventListener("resize", update);
    window.addEventListener("scroll", update);
    viewport?.addEventListener?.("resize", update);
    viewport?.addEventListener?.("scroll", update);
    pointer?.addEventListener?.("change", update);
    return () => {
      window.removeEventListener("resize", update);
      window.removeEventListener("scroll", update);
      viewport?.removeEventListener?.("resize", update);
      viewport?.removeEventListener?.("scroll", update);
      pointer?.removeEventListener?.("change", update);
    };
  }, [eligible, short, shell, key, inTools, openSheet, modal, routed]);
  useTriggerLayoutEffect(update, [short, shell, key, openSheet, modal]);

  useTriggerLayoutEffect(() => {
    if (restore.current && restore.current.key !== key) {
      restore.current = null;
    }
    if (initialMore && initialMore.key !== key) setInitialMore(null);
  }, [key, initialMore]);

  useTriggerLayoutEffect(() => {
    if (!inTools || openSheet !== "tools" || initialMore?.key !== key) {
      if (initialMore) setInitialMore(null);
    }
    if (seenMore.current === moreRequest) return;
    seenMore.current = moreRequest;
    if (!inTools || key === null || openSheet || modal) return;
    if (isValidFocusTarget(tools.current)) tools.current.focus();
    restore.current = {
      key,
      label: "More",
      trigger: tools.current,
      entered: true,
    };
    setInitialMore({ key, request: moreRequest });
    setOpenSheet("tools");
  }, [moreRequest, inTools, key, openSheet, modal]);

  useLayoutEffect(() => {
    const onFocus = (event: FocusEvent) => {
      const target = event.target;
      if (!(target instanceof HTMLElement)) return;
      const inSheet = target
        .closest('[role="dialog"]')
        ?.querySelector(".tools-sheet");
      const inDock = target.closest(".sys-actions--dock");
      const inDockMenu = menuTriggerFor(
        document.querySelector(".tools-sheet .sys-actions--dock"),
        target,
      );
      if (
        inTools &&
        key !== null &&
        (target === tools.current || inSheet || inDockMenu)
      ) {
        if (!restore.current) {
          restore.current = {
            key,
            label: "",
            trigger: tools.current,
            entered: true,
          };
        }
        if (inDock && target.matches("button") && !restore.current.label) {
          restore.current.label =
            target.getAttribute("aria-label") ??
            target.getAttribute("title") ??
            restore.current.label;
        }
        return;
      }
      const pending = restore.current;
      if (!pending || target === pending.trigger || target.closest(BAR)) return;
      restore.current = null;
    };
    document.addEventListener("focusin", onFocus);
    return () => document.removeEventListener("focusin", onFocus);
  }, [tools, inTools, key]);

  useLayoutEffect(() => {
    const pending = restore.current;
    if (!pending || pending.key !== key || modal) return;
    if (inTools) {
      pending.entered = true;
      if (
        document.activeElement === document.body &&
        isValidFocusTarget(tools.current)
      ) {
        pending.trigger = tools.current;
        tools.current.focus();
      }
      return;
    }
    if (!pending.entered) return;
    const active = document.activeElement;
    const bar = frame.current?.querySelector<HTMLElement>(BAR);
    if (
      active !== document.body &&
      active !== pending.trigger &&
      active !== tools.current &&
      !bar?.contains(active)
    ) {
      restore.current = null;
      return;
    }
    const buttons = [
      ...(bar?.querySelectorAll<HTMLElement>("button") ?? []),
    ].filter(isValidFocusTarget);
    const target =
      buttons.find(
        (button) =>
          pending.label !== "" &&
          (button.getAttribute("aria-label") ??
            button.getAttribute("title")) === pending.label,
      ) ??
      buttons[0] ??
      frame.current?.querySelector<HTMLElement>(
        ".track-headers .sys-track[data-selected] .sys-track-main",
      ) ??
      null;
    if (isValidFocusTarget(target)) target.focus();
    restore.current = null;
  });

  return {
    inTools,
    initialMoreRequest:
      inTools && openSheet === "tools" && initialMore?.key === key
        ? initialMore.request
        : null,
    onInitialMoreHandled,
  };
}
