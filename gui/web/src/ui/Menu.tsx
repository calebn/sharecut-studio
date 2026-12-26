import {
  type ReactNode,
  type PointerEvent as ReactPointerEvent,
  type RefCallback,
  useCallback,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { placeAnchored, tokenPx, visualViewportBox } from "./anchoredPlacement";
import { unavailableReason } from "./disabledReason";
import { MenuCloseContext } from "./menuClose";
import { type TipSpec, tip } from "./tip";
import { popoverSupported, showInTopLayer } from "./topLayerFloor";
import { focusFirstMenuItem, useMenuKeyboard } from "./useMenuKeyboard";
import { useOutsidePointerDown } from "./useOutsidePointerDown";

const POINTER_CONTROL_SELECTOR =
  'button, input:not([type="hidden" i]), select, textarea, a[href], area[href], details > summary:first-of-type, iframe, object, embed, audio[controls], video[controls], [tabindex], [contenteditable=""], [contenteditable="true" i], [contenteditable="plaintext-only" i]';

function pressedOnScrollbar(panel: HTMLElement, event: MouseEvent): boolean {
  const box = panel.getBoundingClientRect();
  const x = event.clientX - box.left - panel.clientLeft;
  const y = event.clientY - box.top - panel.clientTop;
  return (
    (panel.clientWidth > 0 && x >= panel.clientWidth) ||
    (panel.clientHeight > 0 && y >= panel.clientHeight)
  );
}

/**
 * Where the panel is placed from: the trigger's box, or, when the trigger has
 * none a person can see (hidden, or visually hidden to 1 px), the box of the
 * nearest ancestor that has one, so a menu opened by another gesture still
 * opens beside what the person was using.
 */
function anchorBox(trigger: HTMLElement): DOMRect {
  const own = trigger.getBoundingClientRect();
  if (own.width > 2 && own.height > 2) return own;
  for (let el = trigger.parentElement; el; el = el.parentElement) {
    const box = el.getBoundingClientRect();
    if (box.width > 2 && box.height > 2) return box;
  }
  return own;
}

function layoutOpenMenuPanel(trigger: HTMLElement, panel: HTMLElement): void {
  if (panel.dataset.menuMode === "fallback") {
    const rowSize = getComputedStyle(trigger).getPropertyValue(
      "--menu-item-min-block-size",
    );
    if (rowSize) {
      panel.style.setProperty("--menu-item-min-block-size", rowSize.trim());
    }
  }
  const ownerDocument = trigger.ownerDocument;
  // A menu in a dialog that hosts the app toast stays above the card, which
  // draws over menus.
  const host = trigger.closest(".ui-dialog-root [data-hosts-toast]");
  const toast =
    host &&
    ownerDocument.querySelector(
      `[data-modal-action-origin="${host.id}"] > .ui-toast`,
    );
  const viewport = visualViewportBox(
    toast ?? ownerDocument.querySelector(".stage-frame-tabs"),
  );
  const natural = {
    width: panel.offsetWidth,
    height: panel.scrollHeight + panel.offsetHeight - panel.clientHeight,
  };
  const placed = placeAnchored(anchorBox(trigger), natural, viewport, {
    margin: tokenPx(panel, "--menu-edge-margin"),
    gap: tokenPx(panel, "--menu-anchor-gap"),
    align: "end",
  });
  const rootPx =
    Number.parseFloat(
      getComputedStyle(ownerDocument.documentElement).fontSize,
    ) || 16;
  const set = (name: string, value: string) => {
    if (panel.style.getPropertyValue(name) !== value) {
      panel.style.setProperty(name, value);
    }
  };
  if (natural.height > placed.maxHeight) panel.dataset.scrolls = "";
  else delete panel.dataset.scrolls;
  set("left", `${placed.left}px`);
  set("top", `${placed.top}px`);
  set("--menu-available-height", `${placed.maxHeight / rootPx}rem`);
  set("--menu-available-width", `${placed.maxWidth / rootPx}rem`);
}

/** Props a Menu hands its trigger; spread them onto the trigger button. */
export type MenuTriggerProps = {
  "aria-expanded": boolean;
  "aria-haspopup": "menu";
  "aria-controls": string;
  onClick: () => void;
  ref: RefCallback<HTMLButtonElement>;
};

type MenuProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Accessible name for the menu. */
  label: string;
  /** id of the menu panel (aria-controls on the trigger). */
  menuId?: string;
  trigger: (props: MenuTriggerProps) => ReactNode;
  children: ReactNode;
  className?: string;
};

/**
 * Popup menu: outside click closes it; `useMenuKeyboard` owns Escape, arrow
 * keys and focus restore.
 */
export function Menu({
  open,
  onOpenChange,
  label,
  menuId: menuIdProp,
  trigger,
  children,
  className,
}: MenuProps) {
  const autoId = useId();
  const menuId = menuIdProp ?? autoId;
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const modeRef = useRef<"native" | "fallback" | null>(null);
  const [triggerNode, setTriggerNode] = useState<HTMLButtonElement | null>(
    null,
  );
  const [panelNode, setPanelNode] = useState<HTMLDivElement | null>(null);
  const [portalTarget, setPortalTarget] = useState<HTMLElement | null>(null);
  const attachTrigger = useCallback((node: HTMLButtonElement | null) => {
    triggerRef.current = node;
    if (!modeRef.current) return;
    setTriggerNode(node);
    if (modeRef.current === "fallback") {
      setPortalTarget(node?.ownerDocument.body ?? null);
    }
  }, []);
  const mode = useMemo<"native" | "fallback" | null>(() => {
    if (!open) return null;
    return popoverSupported() ? "native" : "fallback";
  }, [open]);
  const attachPanel = useCallback(
    (panel: HTMLDivElement) => {
      if (!mode) return;
      setPanelNode(panel);
      const leave = mode === "native" ? showInTopLayer(panel) : null;
      return () => {
        leave?.();
        setPanelNode((current) => (current === panel ? null : current));
      };
    },
    [mode],
  );

  const close = useCallback(() => {
    onOpenChange(false);
  }, [onOpenChange]);

  useLayoutEffect(() => {
    modeRef.current = mode;
    const node = mode ? triggerRef.current : null;
    setTriggerNode(node);
    setPortalTarget(
      mode === "fallback" ? (node?.ownerDocument.body ?? document.body) : null,
    );
  }, [mode]);

  const placedRef = useRef(false);
  useLayoutEffect(() => {
    if (!open || mode !== "fallback") {
      placedRef.current = false;
    } else if (portalTarget) {
      placedRef.current = true;
    } else if (placedRef.current) {
      // A placed fallback panel whose trigger is gone after the commit (not
      // one re-registering in the same commit) closes instead of staying open.
      placedRef.current = false;
      close();
    }
  }, [open, mode, portalTarget, close]);

  useLayoutEffect(() => {
    if (!open || (mode === "fallback" && !portalTarget)) {
      return;
    }
    const layout = () => {
      const trigger = triggerNode;
      const panel = panelNode;
      if (!trigger || !panel) {
        return;
      }
      layoutOpenMenuPanel(trigger, panel);
    };
    // Re-measure every frame while open: a banner row, the phone nav or the
    // viewport can move the trigger without resizing it, so no resize event
    // fires and a one-shot cap goes stale and clips the last items.
    let raf = 0;
    const track = () => {
      layout();
      raf = requestAnimationFrame(track);
    };
    track();
    return () => {
      cancelAnimationFrame(raf);
    };
  }, [open, mode, portalTarget, triggerNode, panelNode]);

  useMenuKeyboard({
    open,
    panel: panelNode,
    close,
    fallbackTrigger: mode === "fallback" ? triggerNode : undefined,
  });

  useOutsidePointerDown({
    nodes: [panelNode, triggerNode],
    onOutside: close,
    enabled: open,
  });

  const panel =
    open && mode ? (
      <div
        ref={attachPanel}
        id={menuId}
        className="ui-menu-panel ui-menu-popup"
        data-menu-mode={mode}
        popover={mode === "native" ? "manual" : undefined}
        role="menu"
        aria-label={label}
        tabIndex={-1}
        onFocus={(event) => {
          if (event.target === event.currentTarget)
            focusFirstMenuItem(event.currentTarget);
        }}
        onPointerDown={(event) => {
          if (
            event.defaultPrevented ||
            (event.button !== 0 && event.button !== 2)
          )
            return;
          const panel = event.currentTarget;
          const view = panel.ownerDocument.defaultView;
          const target = event.target;
          if (!view || !(target instanceof view.Element)) return;
          const control = target.closest(POINTER_CONTROL_SELECTOR);
          if (
            !control ||
            !panel.contains(control) ||
            !control.matches(":disabled")
          )
            return;
          const active = panel.ownerDocument.activeElement;
          if (active === panel) return;
          event.preventDefault();
          if (active instanceof view.HTMLElement) active.blur();
        }}
        onMouseDown={(event) => {
          const panel = event.currentTarget;
          const view = panel.ownerDocument.defaultView;
          const target = event.target;
          if (!view || !(target instanceof view.Element)) return;
          if (event.button === 0) {
            const item =
              target.closest<HTMLElement>('[role^="menuitem"]') ??
              target
                .closest("label")
                ?.querySelector<HTMLElement>('[role^="menuitem"]');
            if (item && panel.contains(item)) {
              event.preventDefault();
              item.focus({ preventScroll: true });
              return;
            }
          }
          if (
            event.defaultPrevented ||
            (event.button !== 0 && event.button !== 2)
          )
            return;
          const control = target.closest(POINTER_CONTROL_SELECTOR);
          if (
            control &&
            control !== panel &&
            panel.contains(control) &&
            !control.matches(":disabled") &&
            !control.closest("[inert]")
          )
            return;
          if (target === panel && pressedOnScrollbar(panel, event.nativeEvent))
            return;
          const active = panel.ownerDocument.activeElement;
          if (active === panel) return;
          event.preventDefault();
          if (active instanceof view.HTMLElement) active.blur();
        }}
        onBlur={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget)) {
            close();
          }
        }}
      >
        <MenuCloseContext.Provider value={close}>
          {children}
        </MenuCloseContext.Provider>
      </div>
    ) : null;

  return (
    <div
      className={className ?? "ui-menu-root"}
      onPointerDown={(event) => {
        if (
          open &&
          event.target instanceof Node &&
          triggerNode?.contains(event.target)
        ) {
          event.preventDefault();
        }
      }}
    >
      {trigger({
        "aria-expanded": open,
        "aria-haspopup": "menu",
        "aria-controls": menuId,
        onClick: () => onOpenChange(!open),
        ref: attachTrigger,
      })}
      {mode === "fallback" && panel
        ? portalTarget
          ? createPortal(panel, portalTarget)
          : null
        : panel}
    </div>
  );
}

type MenuItemProps = {
  disabledReason?: string;
  children: ReactNode;
  onSelect?: () => void;
  className?: string;
  tip?: TipSpec;
  /** Display-only shortcut, right-aligned; hidden from the accessible name. */
  shortcut?: string;
  onPointerEnter?: () => void;
  onPointerLeave?: () => void;
  onFocus?: () => void;
  onBlur?: () => void;
  /** `aria-keyshortcuts` for the shortcut (the visible kbd is aria-hidden). */
  keyShortcuts?: string;
  /** A line under the label that says what the choice will act on. */
  description?: string;
  /** Extra description for assistive tech and the tooltip; draws nothing. */
  ariaDescription?: string;
  /** Trailing value, decorative: the label already carries it. */
  detail?: string;
  /**
   * One choice of several: the item becomes a `menuitemradio` and says whether
   * it is the chosen one. Leave it out for a plain action.
   */
  checked?: boolean;
  /**
   * With `checked`: an on/off setting of its own (`menuitemcheckbox`) rather
   * than one choice of several.
   */
  checkbox?: boolean;
  /** Marks the item a sliding finger is over (lift to pick it). */
  over?: boolean;
  onPointerDown?: (event: ReactPointerEvent<HTMLButtonElement>) => void;
  /** `data-*` hooks the caller's gesture router reads. */
  dataAttrs?: Readonly<Record<string, string>>;
};

/**
 * A menu choice. An item that cannot run stays focusable (`aria-disabled`),
 * says why under its label and does nothing on select, so the person who
 * reaches it by key or touch still learns what is missing.
 */
export function MenuItem({
  children,
  onSelect,
  className,
  tip: tipProp,
  disabledReason,
  onPointerEnter,
  onPointerLeave,
  onFocus,
  onBlur,
  shortcut,
  keyShortcuts,
  description,
  ariaDescription,
  detail,
  checked,
  checkbox = false,
  over,
  onPointerDown,
  dataAttrs,
}: MenuItemProps) {
  const reasonId = useId();
  const noteId = useId();
  const reason = unavailableReason(disabledReason);
  const caption = reason ?? description;
  const classes = [
    "ui-control",
    "ui-control--quiet",
    over ? "is-over" : null,
    className,
  ]
    .filter(Boolean)
    .join(" ");
  const label = <span className="ui-menu-item-label">{children}</span>;
  const body = caption ? (
    <span className="ui-menu-item-text">
      {label}
      <span id={reasonId} className="ui-menu-item-reason" aria-hidden="true">
        {caption}
      </span>
    </span>
  ) : shortcut || detail ? (
    label
  ) : (
    children
  );
  return (
    <>
      <button
        type="button"
        role={
          checked === undefined
            ? "menuitem"
            : checkbox
              ? "menuitemcheckbox"
              : "menuitemradio"
        }
        aria-checked={checked}
        tabIndex={-1}
        className={classes}
        aria-keyshortcuts={keyShortcuts}
        aria-disabled={reason ? true : undefined}
        {...tip(reason ?? tipProp ?? ariaDescription, {
          "aria-describedby": caption
            ? reasonId
            : ariaDescription
              ? noteId
              : undefined,
        })}
        {...dataAttrs}
        onPointerDown={onPointerDown}
        onPointerEnter={onPointerEnter}
        onPointerLeave={onPointerLeave}
        onFocus={onFocus}
        onBlur={onBlur}
        onClick={() => {
          if (!reason) {
            onSelect?.();
          }
        }}
      >
        {body}
        {shortcut ? (
          <kbd className="ui-menu-shortcut" aria-hidden="true">
            {shortcut}
          </kbd>
        ) : null}
        {detail ? (
          <span className="ui-menu-detail" aria-hidden="true">
            {detail}
          </span>
        ) : null}
      </button>
      {ariaDescription ? (
        <span id={noteId} className="sr-only" aria-hidden="true">
          {ariaDescription}
        </span>
      ) : null}
    </>
  );
}

type MenuSectionProps = {
  label: string;
  children: ReactNode;
};

/**
 * Labeled group for menuitems, checkable menuitems, and supporting notes.
 */
export function MenuSection({ label, children }: MenuSectionProps) {
  return (
    <div className="ui-menu-section" role="group" aria-label={label}>
      <div className="ui-menu-section-label" aria-hidden="true">
        {label}
      </div>
      {children}
    </div>
  );
}

/** Divides related item groups inside one `MenuSection`. */
export function MenuSeparator() {
  return <hr className="ui-menu-separator" />;
}
