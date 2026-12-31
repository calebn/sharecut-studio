import {
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
  useCallback,
} from "react";
import { createPortal } from "react-dom";
import { SystemIcon } from "../../system/SystemIcon";
import { CloseButton } from "../../ui";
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
