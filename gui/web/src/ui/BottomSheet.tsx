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
import { Button } from "./Button";
import { CloseButton } from "./CloseButton";
import { revealBelowChrome } from "./focusAndReveal";
import { Icon } from "./Icon";
import { SheetHostPlacement } from "./sheetHost";
import { useDialogModal } from "./useDialogModal";
import {
  DETENT_MOTION_ATTR,
  DRAWER_MOTION_ATTR,
  measureSlotFixed,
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
  /** Extra class on the panel. */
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
  // A slot where every detent measures the same height (a small phone, text at
  // 100%, under the room's header) has nothing to resize: the controls would
  // announce a change that does nothing, so the drawer is dropped from the
  // chrome. The parent's detent is untouched; it returns with a taller slot.
  const [fixed, setFixed] = useState(false);
  const drawer = fixed ? undefined : requested;
  const titleId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const swipe = useDrawerSwipe(panelRef, open ? drawer : undefined);
  const chromeRef = useRef<HTMLDivElement>(null);
  const pinsChrome = requested != null;
  const host = useSheetHost();
  // The slot's height when `fixed` was last decided, and a count that asks for
  // another decision. A drawer is measured only with its controls shown: the
  // strip is as tall as its content, header included, and the controls change
  // the header's height, so a measure taken without them could flip the answer
  // and the controls with it, on and on. A slot that resizes while they are
  // gone shows them again, measures, and then decides in the same commit.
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
  // biome-ignore lint/correctness/useExhaustiveDependencies: `measures` and the slot's inputs ask for a decision; the body reads the rest
  useLayoutEffect(() => {
    const panel = panelRef.current;
    const live = requestedRef.current;
    if (!open || !panel || !live) {
      setFixed(false);
      return;
    }
    const measured = measureSlotFixed(panel, live.detents, live.detent);
    if (measured === null) return;
    decidedSlot.current = panel.parentElement?.offsetHeight ?? 0;
    if (measured) {
      // Focus on a control about to leave goes to Close, not to the body.
      const active = document.activeElement;
      if (
        active instanceof HTMLElement &&
        panel.contains(active) &&
        active.matches(".bottom-sheet-resize-action, .bottom-sheet-detent")
      ) {
        closeRef.current?.focus({ preventScroll: true });
      }
    }
    setFixed(measured);
  }, [open, host, detentsKey, className, measures]);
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
  const current = drawer ? drawer.detent : isExpanded ? expandedSize : size;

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
        if (alive) panel.removeAttribute(DETENT_MOTION_ATTR);
      });
    });
    return () => {
      alive = false;
      cancelAnimationFrame(frame);
    };
  }, [open, current, animateDetent, column]);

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
  const at = drawer ? drawer.detents.indexOf(drawer.detent) : -1;
  const lowest = drawer?.detents[0];
  const higher = drawer?.detents[at + 1];
  const resizeButtons = drawer ? (
    <>
      {at > 0 && lowest ? (
        <Button
          className="bottom-sheet-resize-action"
          variant="link"
          type="button"
          aria-label={`Collapse to ${DETENT_TEXT[lowest].toLowerCase()}`}
          title={`Collapse to ${DETENT_TEXT[lowest].toLowerCase()}`}
          onClick={() => drawer.onDetentChange(lowest)}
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
          title={`Expand to ${DETENT_TEXT[higher].toLowerCase()}`}
          onClick={() => drawer.onDetentChange(higher)}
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
      title={resizeLabel}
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
    >
      <div
        ref={chromeRef}
        className={`bottom-sheet-chrome${drawer ? " bottom-sheet-chrome--drawer" : ""}`}
        {...(drawer ? swipe : {})}
      >
        {drawer ? (
          <label className="bottom-sheet-grabber">
            <span className="sr-only">{drawer.label}</span>
            <input
              className="bottom-sheet-detent sr-only"
              type="range"
              min={0}
              max={drawer.detents.length - 1}
              step={1}
              value={at}
              aria-valuetext={DETENT_TEXT[drawer.detent]}
              onChange={(event) => {
                const next = drawer.detents[Number(event.target.value)];
                if (next) drawer.onDetentChange(next);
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
              title={back.label}
              onClick={back.onBack}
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
