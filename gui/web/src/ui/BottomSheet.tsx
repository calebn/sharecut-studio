import {
  type ReactNode,
  type RefObject,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { useKeyboardInset } from "../hooks/useKeyboardInset";
import { useTriggerLayoutEffect } from "../hooks/useTriggerEffect";
import { useStableCallback } from "../utils/useStableCallback";
import { Button } from "./Button";
import { CloseButton } from "./CloseButton";
import { LARGE_TEXT_ROOT_PX, viewportRem } from "./crampedScreen";
import { revealBelowChrome } from "./focusAndReveal";
import { Icon } from "./Icon";
import { SheetHostPlacement } from "./sheetHost";
import { tip } from "./tip";
import { useDialogModal } from "./useDialogModal";
import {
  DETENT_MOTION_ATTR,
  DRAWER_MOTION_ATTR,
  measureDetentHeight,
  measureSlotFixed,
  OVER_HEADER_ATTR,
  useDrawerSwipe,
} from "./useDrawerSwipe";
import { useKeepFocusInView } from "./useKeepFocusInView";
import { useResizeObserver } from "./useResizeObserver";
import { useSheetHost } from "./useSheetHost";

/** `peek`: a content-height strip; `half` and `full`: fixed shares of the slot. */
export type DrawerDetent = "peek" | "half" | "full";
/**
 * A drawer detent, or `fit`: a confirmation as tall as its question and its
 * actions, for a short slot (a phone held sideways) where Cancel and the action
 * must both show. It has no height rule of its own: a sheet with none is
 * content-height, capped at the slot by `.bottom-sheet`'s max-height.
 */
export type BottomSheetSize = DrawerDetent | "fit";
export type BottomSheetBackgroundPolicy = "interactive" | "dismiss";
/**
 * `sheet`: portaled over the shell, with a scrim, detents and a slide-up.
 * `column`: a grid cell on the inline end of the shell (#1696), for a phone
 * held sideways. It has no scrim, drawer or resize buttons; the title, Close,
 * Escape and focus restore stay. Both portal into one host element that only
 * changes parent (`sheetHost`), so turning the phone keeps the tree mounted.
 */
export type SheetPlacement = "sheet" | "column";

const TOUCH_MIN_REM = 2.75;
/**
 * The compact short frame (`useShortFrame`) gives the sheet a taller slot, so
 * the slot alone no longer says the screen is small: at large text a screen
 * shorter than this gets no Half. A 390x844 phone at 200% text is 26.4rem.
 */
const COMPACT_HALF_MIN_SCREEN_REM = 27;

const RESIZE_CONTROLS = ".bottom-sheet-resize-action";

function portraitViewport(): boolean {
  return globalThis.matchMedia?.("(orientation: portrait)").matches ?? true;
}

const DETENT_RANK: Record<DrawerDetent, number> = { peek: 0, half: 1, full: 2 };

/** How each detent reads to a screen reader and on the buttons' names. */
const DETENT_TEXT: Record<DrawerDetent, string> = {
  peek: "Strip",
  half: "Half height",
  full: "Full height",
};

/**
 * A swipeable drawer (#1051 round 4b): the sheet's header drags it between
 * `detents`, lowest first, and a flick carries it on (`useDrawerSwipe`).
 * Expand and Collapse stay as icon buttons, and a native range input (visually
 * hidden, named `label`) gives keyboards and screen readers the same detents.
 */
export interface SheetDrawer {
  detents: readonly DrawerDetent[];
  detent: DrawerDetent;
  onDetentChange: (detent: DrawerDetent) => void;
  label: string;
}

type Props = {
  open: boolean;
  onClose: () => void;
  backgroundPolicy: BottomSheetBackgroundPolicy;
  title?: string;
  focusTitleOnOpen?: boolean;
  initialFocusRef?: RefObject<HTMLElement | null>;
  /** Size while not expanded. */
  size?: BottomSheetSize;
  /** Size while expanded. */
  expandedSize?: BottomSheetSize;
  children: ReactNode;
  /** When true, show `expandedSize` (user or parent). */
  expanded?: boolean;
  onExpandedChange?: (expanded: boolean) => void;
  /** Accessible names of the Expand and Collapse actions. */
  resizeLabels?: { expand: string; collapse: string };
  /** Detents the header swipes between; replaces the expand toggle. */
  drawer?: SheetDrawer;
  /**
   * Moved off screen and click-through, still mounted, while the user drags
   * what it describes; it slides back when they let go.
   */
  stowed?: boolean;
  /** A pushed step: Back leads the header, before the title. */
  back?: { label: string; icon: ReactNode; onBack: () => void };
  /** Extra class on the panel. Use `bottom-sheet--panel-scroll` for modifier or
   * range content that needs a single scroll area including the panel chrome. */
  className?: string;
  placement?: SheetPlacement;
  animateDetent?: boolean;
};

/**
 * Transient bottom sheet for phone/tablet inspector and quick actions.
 * Peek / non-modal: Escape + focus restore; no chrome inert / Tab trap.
 * NN/G: visible Close, no stacking (parent must not nest sheets). Sizes
 * change with Expand and Collapse icon buttons; a `drawer` also swipes.
 */
export function BottomSheet({
  open,
  onClose,
  backgroundPolicy,
  title,
  focusTitleOnOpen = false,
  initialFocusRef,
  size = "half",
  expandedSize = "full",
  children,
  expanded,
  onExpandedChange,
  resizeLabels,
  drawer: requestedDrawer,
  stowed = false,
  back,
  className,
  placement = "sheet",
  animateDetent = false,
}: Props) {
  const column = placement === "column";
  const requested = column ? undefined : requestedDrawer;
  // No resizable detents in this slot: drop the drawer chrome, keep the parent's detent.
  const [fixed, setFixed] = useState(false);
  const drawer = fixed ? undefined : requested;
  const titleId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const [skipHalf, setSkipHalf] = useState(false);
  const [tight, setTight] = useState(false);
  const tightRef = useRef(false);
  const skipHalfRef = useRef(false);
  const shown =
    drawer && skipHalf && drawer.detents.includes("full")
      ? {
          ...drawer,
          detents: drawer.detents.filter((detent) => detent !== "half"),
          detent: drawer.detent === "half" ? ("full" as const) : drawer.detent,
        }
      : drawer;
  const chromeRef = useRef<HTMLDivElement>(null);
  const pinsChrome = requested != null;
  const host = useSheetHost();
  // Measure only with the controls shown (they change the strip's height), else the answer can flip forever.
  const decidedSlot = useRef(0);
  const fixedRef = useRef(false);
  fixedRef.current = fixed;
  const [measures, setMeasures] = useState(0);
  const slotChanged = () => {
    const slot = panelRef.current?.parentElement?.offsetHeight ?? 0;
    if (Math.abs(slot - decidedSlot.current) < 1) return;
    if (fixedRef.current) setFixed(false);
    setMeasures((n) => n + 1);
  };
  const detentsKey = requested?.detents.join();
  const requestedRef = useRef(requested);
  requestedRef.current = requested;
  useResizeObserver(
    () => panelRef.current?.parentElement ?? null,
    slotChanged,
    open && requested != null,
  );
  useKeyboardInset(open);
  // Rotating or resizing the screen shrinks the body; a field that was in view stays in view.
  const keepFocusInView = useKeepFocusInView();
  // A focused control is scrolled clear of the pinned header, which WebKit
  // does not do for a field it counts as partly in view.
  useEffect(() => {
    const panel = panelRef.current;
    if (!open || !pinsChrome || !panel) return;
    const reveal = (event: FocusEvent) => {
      const chrome = chromeRef.current;
      if (chrome && event.target instanceof HTMLElement) {
        revealBelowChrome(panel, chrome, event.target);
      }
    };
    panel.addEventListener("focusin", reveal);
    return () => panel.removeEventListener("focusin", reveal);
  }, [open, pinsChrome, className]);
  // Dropping to the lowest detent, or opening there, shows the body's top. The
  // body keeps the scroll it had at a taller detent, which a short, large-text
  // screen would clamp to its end, leaving the first nudge out of view (#1762).
  // The detents shrinking under a sheet already at full (rotation, keyboard,
  // text zoom) is not a drop, so it keeps its scroll.
  const detent = drawer?.detent;
  const lowestRef = useRef(drawer?.detents[0]);
  lowestRef.current = drawer?.detents[0];
  const prevDetent = useRef<DrawerDetent | undefined>(undefined);
  useEffect(() => {
    const before = prevDetent.current;
    prevDetent.current = open ? detent : undefined;
    const body = panelRef.current?.querySelector(".bottom-sheet-body");
    const dropped =
      before === undefined ||
      (detent !== undefined && DETENT_RANK[detent] < DETENT_RANK[before]);
    if (open && body && dropped && detent === lowestRef.current)
      body.scrollTop = 0;
  }, [open, detent]);
  const isExpanded = expanded ?? size === expandedSize;
  const asked = drawer ? drawer.detent : isExpanded ? expandedSize : size;
  const current = skipHalf && asked === "half" ? "full" : asked;
  const watchSlot = open && requested != null;
  const canFull = requested?.detents.includes("full") ?? false;
  const handFocusToClose = (selector: string) => {
    const active = document.activeElement;
    if (
      active instanceof HTMLElement &&
      panelRef.current?.contains(active) &&
      active.matches(selector)
    ) {
      closeRef.current?.focus({ preventScroll: true });
    }
  };
  const settleSlot = (nextSkipHalf: boolean, nextTight: boolean) => {
    if (
      nextTight !== tightRef.current ||
      nextSkipHalf !== skipHalfRef.current
    ) {
      handFocusToClose(RESIZE_CONTROLS);
    }
    tightRef.current = nextTight;
    skipHalfRef.current = nextSkipHalf;
    setSkipHalf(nextSkipHalf);
    setTight(nextTight);
  };
  const measureSlot = useStableCallback(() => {
    const panel = panelRef.current;
    const slot = panel?.parentElement;
    if (!panel || !slot) {
      settleSlot(false, false);
      return;
    }
    if (
      panel.hasAttribute(DETENT_MOTION_ATTR) ||
      panel.hasAttribute(DRAWER_MOTION_ATTR)
    ) {
      return;
    }
    panel.removeAttribute(OVER_HEADER_ATTR);
    const root =
      Number.parseFloat(getComputedStyle(document.documentElement).fontSize) ||
      16;
    if (!watchSlot || slot.clientHeight === 0 || root < LARGE_TEXT_ROOT_PX) {
      settleSlot(false, false);
      return;
    }
    const half = measureDetentHeight(panel, "half");
    const full = measureDetentHeight(panel, "full");
    if (!half || !full) {
      settleSlot(false, false);
      return;
    }
    const touch = TOUCH_MIN_REM * root;
    const need = Math.max(chromeRef.current?.offsetHeight ?? 0, touch) + touch;
    const margin = tightRef.current ? touch : 0;
    const canSkipHalf = canFull && !fixedRef.current;
    // The Record room's Comments sheet follows its own slot alone, so it keeps
    // Half wherever Half is a usable height there.
    const smallScreen =
      "frameShort" in document.documentElement.dataset &&
      !panel.classList.contains("sys-room-comments") &&
      viewportRem() < COMPACT_HALF_MIN_SCREEN_REM;
    const short = smallScreen || half < need + margin;
    const over = full < need + margin;
    settleSlot(
      canSkipHalf && (short || half === full),
      (canSkipHalf && short && asked !== "peek") || over,
    );
    if (over && portraitViewport()) panel.setAttribute(OVER_HEADER_ATTR, "");
  });
  const swipe = useDrawerSwipe(panelRef, open ? shown : undefined, measureSlot);
  const motionFrom = useRef<DrawerDetent | undefined>(undefined);
  useLayoutEffect(() => {
    const panel = panelRef.current;
    const from = motionFrom.current;
    const rests = current === "half" || current === "full";
    motionFrom.current =
      open && panel && !column && rests ? current : undefined;
    if (!panel) return;
    if (
      !animateDetent ||
      column ||
      !rests ||
      !from ||
      from === current ||
      panel.hasAttribute(DRAWER_MOTION_ATTR)
    ) {
      panel.removeAttribute(DETENT_MOTION_ATTR);
      return;
    }
    panel.setAttribute(DETENT_MOTION_ATTR, "");
    let alive = true;
    const frame = requestAnimationFrame(() => {
      const running = (panel.getAnimations?.() ?? []).filter(
        (animation) =>
          "transitionProperty" in animation &&
          animation.transitionProperty === "height",
      );
      void Promise.allSettled(
        running.map((animation) => animation.finished),
      ).then(() => {
        if (!alive) return;
        panel.removeAttribute(DETENT_MOTION_ATTR);
        measureSlot();
      });
    });
    return () => {
      alive = false;
      cancelAnimationFrame(frame);
    };
  }, [open, current, animateDetent, column, measureSlot]);

  useLayoutEffect(measureSlot, [
    watchSlot,
    asked,
    host,
    canFull,
    fixed,
    measureSlot,
  ]);
  const resized = useRef(false);
  useLayoutEffect(() => {
    if (!resized.current) return;
    resized.current = false;
    const active = document.activeElement;
    if (!(active instanceof HTMLElement) || !panelRef.current?.contains(active))
      closeRef.current?.focus({ preventScroll: true });
  });
  useResizeObserver(
    () => {
      const slot = panelRef.current?.parentElement;
      const chrome = chromeRef.current;
      return slot && chrome ? [slot, chrome] : null;
    },
    measureSlot,
    watchSlot,
  );
  useTriggerLayoutEffect(() => {
    const panel = panelRef.current;
    const live = requestedRef.current;
    if (!open || !panel || !live) {
      setFixed(false);
      return;
    }
    const measured = measureSlotFixed(panel, live.detents);
    if (measured === null) return;
    decidedSlot.current = panel.parentElement?.offsetHeight ?? 0;
    if (measured) handFocusToClose(`${RESIZE_CONTROLS}, .bottom-sheet-detent`);
    setFixed(measured);
  }, [open, host, detentsKey, className, measures]);

  const dismiss = useCallback(() => {
    onClose();
  }, [onClose]);

  // GOVERNANCE: Escape via useDialogModal — allowlisted in governance.test.ts
  useDialogModal({
    open,
    onClose: dismiss,
    panelRef,
    initialFocusRef,
    fallbackFocusRef: focusTitleOnOpen && title ? headingRef : closeRef,
    mode: "sheet",
    stackKey: title ?? "bottom-sheet",
  });

  if (!open || !host) {
    return null;
  }

  const resizeLabel = isExpanded
    ? (resizeLabels?.collapse ?? "Collapse")
    : (resizeLabels?.expand ?? "Expand");
  const resize = (detent: DrawerDetent) => {
    resized.current = true;
    shown?.onDetentChange(detent);
  };
  const at = shown ? shown.detents.indexOf(shown.detent) : -1;
  const lowest = shown?.detents[0];
  const higher = shown?.detents[at + 1];
  const resizeButtons = shown ? (
    <>
      {at > 0 && lowest && !tight ? (
        <Button
          className="bottom-sheet-resize-action"
          variant="link"
          type="button"
          aria-label={`Collapse to ${DETENT_TEXT[lowest].toLowerCase()}`}
          tip={{
            text: `Collapse to ${DETENT_TEXT[lowest].toLowerCase()}`,
            drawnOnly: true,
          }}
          onClick={() => resize(lowest)}
        >
          <Icon name="restore" size={20} />
        </Button>
      ) : null}
      {higher ? (
        <Button
          className="bottom-sheet-resize-action"
          variant="link"
          type="button"
          aria-label={`Expand to ${DETENT_TEXT[higher].toLowerCase()}`}
          tip={{
            text: `Expand to ${DETENT_TEXT[higher].toLowerCase()}`,
            drawnOnly: true,
          }}
          onClick={() => resize(higher)}
        >
          <Icon name="maximize" size={20} />
        </Button>
      ) : null}
    </>
  ) : onExpandedChange && !column ? (
    <Button
      className="bottom-sheet-resize-action"
      variant="link"
      type="button"
      aria-label={resizeLabel}
      tip={{ text: resizeLabel, drawnOnly: true }}
      onClick={() => onExpandedChange(!isExpanded)}
    >
      <Icon name={isExpanded ? "restore" : "maximize"} size={20} />
    </Button>
  ) : null;

  const panel = (
    <div
      ref={panelRef}
      className={`bottom-sheet ${column ? "bottom-sheet--column" : `bottom-sheet--${current}`}${className ? ` ${className}` : ""}`}
      role="dialog"
      aria-modal="false"
      aria-labelledby={title ? titleId : undefined}
      data-tight={tight ? "" : undefined}
    >
      <div
        ref={chromeRef}
        className={`bottom-sheet-chrome${shown ? " bottom-sheet-chrome--drawer" : ""}`}
        {...(shown ? swipe : {})}
      >
        {shown ? (
          <label className="bottom-sheet-grabber">
            <span className="sr-only">{shown.label}</span>
            <input
              className="bottom-sheet-detent sr-only"
              type="range"
              min={0}
              max={shown.detents.length - 1}
              step={1}
              value={at}
              aria-valuetext={DETENT_TEXT[shown.detent]}
              onChange={(event) => {
                const next = shown.detents[Number(event.target.value)];
                if (next) shown.onDetentChange(next);
              }}
            />
          </label>
        ) : null}
        <div className="bottom-sheet-header">
          {back ? (
            <button
              type="button"
              className="ui-control dialog-close bottom-sheet-back"
              aria-label={back.label}
              onClick={back.onBack}
              {...tip({ text: back.label, drawnOnly: true })}
            >
              {back.icon}
            </button>
          ) : null}
          {title ? (
            <h2
              id={titleId}
              className="bottom-sheet-title"
              ref={headingRef}
              tabIndex={focusTitleOnOpen ? -1 : undefined}
            >
              {title}
            </h2>
          ) : (
            <span className="bottom-sheet-title-spacer" />
          )}
          <div className="bottom-sheet-header-actions">
            {resizeButtons}
            <CloseButton ref={closeRef} onClick={dismiss} />
          </div>
        </div>
      </div>
      <div className="bottom-sheet-body" ref={keepFocusInView}>
        {children}
      </div>
    </div>
  );

  return createPortal(
    <>
      <SheetHostPlacement host={host} column={column} stowed={stowed} />
      {column ? null : backgroundPolicy === "interactive" ? (
        <div
          className={`bottom-sheet-scrim bottom-sheet-scrim--interactive${current === "peek" ? " bottom-sheet-scrim--clear" : ""}`}
          aria-hidden="true"
        />
      ) : (
        <button
          type="button"
          className="bottom-sheet-scrim"
          aria-label="Dismiss"
          onClick={dismiss}
        />
      )}
      {panel}
    </>,
    host.container,
  );
}
