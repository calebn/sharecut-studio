import {
  type FocusEvent,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
  useCallback,
  useLayoutEffect,
  useRef,
} from "react";
import { createPortal } from "react-dom";
import { SystemIcon } from "../../system/SystemIcon";
import { CloseButton } from "../../ui";
import { isValidFocusTarget } from "../../ui/focusTarget";
import { modalOpen as isModalOpen } from "../../ui/modalGate";
import { type DialogAnchor, useAnchoredPanel } from "../../ui/useAnchoredPanel";
import { useModalOpen } from "../../ui/useModalOpen";
import { useTopLayerPanel } from "../../ui/useTopLayerPanel";
import { isImeKey } from "../../utils/imeKey";

export function CommentPanel({
  label,
  anchor,
  away = false,
  className,
  panelRef,
  onClose,
  onEscape,
  children,
}: {
  label: string;
  anchor: DialogAnchor;
  away?: boolean;
  className?: string;
  panelRef: RefObject<HTMLDivElement | null>;
  onClose: () => void;
  onEscape: (event: KeyboardEvent<HTMLElement>) => void;
  children: ReactNode;
}) {
  const modalOpen = useModalOpen();
  const hidden = away || modalOpen;
  const lastFocusedInsideRef = useRef<HTMLElement | null>(null);
  const wasModalHiddenRef = useRef(false);
  const { ref: topLayerRef, popover } = useTopLayerPanel(!hidden);
  const attach = useCallback(
    (el: HTMLDivElement | null) => {
      panelRef.current = el;
      const detach = topLayerRef(el);
      return () => {
        panelRef.current = null;
        detach?.();
      };
    },
    [panelRef, topLayerRef],
  );
  useAnchoredPanel(panelRef, anchor, !hidden);
  useLayoutEffect(() => {
    if (modalOpen) {
      wasModalHiddenRef.current = true;
      return;
    }
    if (!wasModalHiddenRef.current) return;
    wasModalHiddenRef.current = false;
    if (away) return;
    const saved = lastFocusedInsideRef.current;
    const panel = panelRef.current;
    if (!saved || !panel) return;
    const active = document.activeElement;
    const claimedOutside =
      active instanceof HTMLElement &&
      active !== document.body &&
      !panel.contains(active) &&
      isValidFocusTarget(active) &&
      !active.closest('[role="dialog"]');
    if (claimedOutside) return;
    const target =
      saved.isConnected && panel.contains(saved) && isValidFocusTarget(saved)
        ? saved
        : (panel.querySelector<HTMLElement>("textarea") ??
          panel.querySelector<HTMLElement>(".dialog-close"));
    if (target && isValidFocusTarget(target)) {
      target.focus({ preventScroll: true });
    }
  }, [away, modalOpen, panelRef]);
  const onFocusCapture = (event: FocusEvent<HTMLElement>) => {
    const panel = panelRef.current;
    if (event.target instanceof HTMLElement && panel?.contains(event.target)) {
      lastFocusedInsideRef.current = event.target;
    }
  };
  const onBlurCapture = (event: FocusEvent<HTMLElement>) => {
    const panel = panelRef.current;
    const next = event.relatedTarget;
    if (next instanceof Node && panel?.contains(next)) return;
    if (!isModalOpen()) lastFocusedInsideRef.current = null;
  };
  const onKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (event.key !== "Escape" || event.defaultPrevented || isImeKey(event))
      return;
    event.stopPropagation();
    onEscape(event);
  };
  return createPortal(
    <section
      ref={attach}
      popover={popover}
      className={`sys-sheet sys-inspector sys-inspector--popover${className ? ` ${className}` : ""}`}
      role="dialog"
      aria-modal="false"
      aria-label={label}
      data-away={hidden || undefined}
      inert={hidden || undefined}
      onFocusCapture={onFocusCapture}
      onBlurCapture={onBlurCapture}
    >
      <div
        role="presentation"
        className="sys-inspector-keys"
        onKeyDown={onKeyDown}
      >
        <div
          tabIndex={-1}
          className="sys-inspector-anchor"
          data-inspector-anchor
        />
        <div className="sys-sheet-header sys-inspector-header">
          <SystemIcon name="message-square" size={16} />
          <h2 className="sys-sheet-title">{label}</h2>
          <CloseButton onClick={onClose} />
        </div>
        <div className="sys-inspector-scroll">{children}</div>
      </div>
    </section>,
    document.body,
  );
}
